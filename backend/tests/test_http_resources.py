import json
import os
import subprocess
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
import pytest

from facevault.db.database import get_session, init_db
from facevault.db.models import (
    AppConfig,
    Embedding,
    EventLog,
    Face,
    Person,
    Photo,
    StagingItem,
    Subcluster,
    SubclusterMember,
)
from facevault.engine.face_engine import FaceResult
from facevault.service.http_server import serve_http


TOKEN = "test-launch-token"
_NO_BODY = object()


def request(server, method, path, body=_NO_BODY):
    headers = {"X-FaceVault-Token": TOKEN}
    encoded = None
    if body is not _NO_BODY:
        encoded = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    connection = HTTPConnection(server.host, server.port, timeout=5)
    try:
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        raw = response.read().decode("utf-8")
        return response.status, json.loads(raw)
    finally:
        connection.close()


@pytest.fixture
def resource_server(tmp_path):
    init_db(tmp_path / "resources.db")
    server = serve_http(None, TOKEN, os.getpid())
    try:
        yield server
    finally:
        server.shutdown()
        server.wait_closed(timeout=2)


def test_dashboard_reports_current_counts_with_camel_case_fields(resource_server):
    session = get_session()
    session.add_all([
        Photo(file_path="active.jpg", file_hash="active", status="active"),
        Photo(file_path="corrupt.jpg", file_hash="corrupt", status="corrupt"),
        Person(display_name="Alice", status="active"),
        Person(display_name="Others", status="active"),
        Person(display_name="Deleted", status="deleted"),
        StagingItem(item_type="uncertain_face", payload_json="{}"),
        StagingItem(
            item_type="uncertain_face",
            payload_json="{}",
            resolution="dismiss",
            resolved_at=datetime.utcnow(),
        ),
        EventLog(
            event_type="person_created",
            actor="user",
            target_type="person",
            target_id=1,
            trigger_reason='{"reason":"test"}',
        ),
    ])
    session.commit()
    session.close()

    status, payload = request(resource_server, "GET", "/dashboard")

    assert status == 200
    assert set(payload) == {
        "totalPhotos",
        "activePersons",
        "stagingItemsCount",
        "corruptPhotos",
        "dbSizeBytes",
        "recentLogsSummary",
        "movedToday",
    }
    assert payload | {"dbSizeBytes": "", "recentLogsSummary": []} == {
        "totalPhotos": 2,
        "activePersons": 1,
        "stagingItemsCount": 1,
        "corruptPhotos": 1,
        "dbSizeBytes": "",
        "recentLogsSummary": [],
        "movedToday": 1,
    }
    assert isinstance(payload["dbSizeBytes"], str)
    assert payload["recentLogsSummary"]


def test_config_patch_returns_settings_and_rejects_invalid_fields(resource_server):
    status, payload = request(
        resource_server,
        "PATCH",
        "/config",
        {"settings": {"scan_depth": "3"}},
    )
    assert (status, payload) == (200, {"settings": {"scan_depth": "3"}})

    status, payload = request(resource_server, "GET", "/config")
    assert status == 200
    assert payload["settings"]["scan_depth"] == "3"

    status, payload = request(resource_server, "PATCH", "/config", {"settings": []})
    assert status == 400
    assert payload == {"code": "validation_error", "message": "settings must be an object"}

    status, payload = request(
        resource_server,
        "PATCH",
        "/config", {"settings": {"review_margin": "0.08"}},
    )
    assert status == 400
    assert payload == {"code": "validation_error", "message": "Unsupported setting: review_margin"}


def test_config_get_hides_removed_legacy_settings(resource_server):
    session = get_session()
    session.add_all([
        AppConfig(key=key, value="legacy")
        for key in ("max_history", "k_factor", "review_margin", "gpu_execution")
    ])
    session.commit()
    session.close()

    status, payload = request(resource_server, "GET", "/config")

    assert status == 200
    assert not ({"max_history", "k_factor", "review_margin", "gpu_execution"} & payload["settings"].keys())


def test_folder_patch_validates_paths_and_round_trips_camel_case(resource_server, tmp_path):
    watched = tmp_path / "watched"
    excluded = tmp_path / "excluded"
    status, payload = request(
        resource_server,
        "PATCH",
        "/folders",
        {"watchedFolders": [str(watched)], "excludeFolders": [str(excluded)]},
    )
    assert (status, payload) == (200, {"success": True, "message": "Folders updated successfully."})

    status, payload = request(resource_server, "GET", "/folders")
    assert (status, payload) == (
        200,
        {
            "watchedFolders": [str(watched.resolve())],
            "excludeFolders": [str(excluded.resolve())],
        },
    )

    status, payload = request(
        resource_server,
        "PATCH",
        "/folders",
        {"watchedFolders": [str(watched)], "excludeFolders": [str(watched / "child")]},
    )
    assert status == 400
    assert payload["code"] == "validation_error"


def test_person_crud_threshold_merge_and_batch_undo(resource_server):
    session = get_session()
    source = Person(display_name="Old Name", status="active")
    target = Person(display_name="Person B", status="active")
    session.add_all([source, target])
    session.flush()
    subcluster = Subcluster(person_id=source.person_id, status="active", exemplar_face_ids="[]")
    session.add(subcluster)
    session.commit()
    source_id, target_id, subcluster_id = source.person_id, target.person_id, subcluster.subcluster_id
    session.close()

    status, payload = request(
        resource_server,
        "PATCH",
        f"/persons/{source_id}",
        {"name": "New Name", "customThreshold": 0.36},
    )
    assert status == 200 and payload["success"] is True

    status, payload = request(
        resource_server,
        "POST",
        "/persons/merge",
        {"sourcePersonId": source_id, "targetPersonId": target_id, "batchId": "merge-batch"},
    )
    assert status == 200 and payload["success"] is True

    session = get_session()
    assert session.get(Person, source_id).display_name == "New Name"
    assert session.get(Person, source_id).custom_threshold == pytest.approx(0.36)
    assert session.get(Person, source_id).status == "merged"
    assert session.get(Subcluster, subcluster_id).person_id == target_id
    session.close()

    status, payload = request(
        resource_server,
        "POST",
        "/events/undo-batch",
        {"batchId": "merge-batch"},
    )
    assert status == 200 and payload["success"] is True

    status, payload = request(
        resource_server,
        "POST",
        "/persons",
        {"name": "Created Person", "samplePath": ""},
    )
    assert status == 200 and payload["success"] is True
    session = get_session()
    created = session.query(Person).filter_by(display_name="Created Person").one()
    created_id = created.person_id
    assert session.get(Person, source_id).status == "active"
    assert session.get(Subcluster, subcluster_id).person_id == source_id
    session.close()

    status, payload = request(resource_server, "DELETE", f"/persons/{created_id}")
    assert status == 200 and payload["success"] is True
    session = get_session()
    assert session.get(Person, created_id).status == "deleted"
    session.close()


def test_person_dto_and_name_validation_preserve_visible_fields(resource_server):
    session = get_session()
    photo = Photo(file_path="C:/photos/alice.jpg", file_hash="alice", status="active")
    person = Person(display_name="A/B", status="active", average_similarity=0.75)
    session.add_all([photo, person])
    session.flush()
    face = Face(
        photo_id=photo.photo_id,
        bbox_x=0.1,
        bbox_y=0.2,
        bbox_w=0.3,
        bbox_h=0.4,
    )
    subcluster = Subcluster(person_id=person.person_id, status="active", exemplar_face_ids="[]", member_count=1)
    session.add_all([face, subcluster])
    session.flush()
    session.add(SubclusterMember(subcluster_id=subcluster.subcluster_id, face_id=face.face_id))
    person.primary_subcluster_id = subcluster.subcluster_id
    session.commit()
    person_id = person.person_id
    session.close()

    status, payload = request(resource_server, "GET", "/persons")
    assert status == 200
    item = next(value for value in payload["items"] if value["id"] == person_id)
    assert set(item) == {
        "id",
        "name",
        "sampleCount",
        "averageSimilarity",
        "customThreshold",
        "dynamicThreshold",
        "clusterThresholdsJson",
        "photoPaths",
        "faces",
    }
    assert item["sampleCount"] == 1
    assert item["photoPaths"] == ["C:/photos/alice.jpg"]
    assert item["faces"] == [{
        "faceId": face.face_id,
        "photoPath": "C:/photos/alice.jpg",
        "bboxX": 0.1,
        "bboxY": 0.2,
        "bboxW": 0.3,
        "bboxH": 0.4,
    }]

    status, payload = request(
        resource_server,
        "POST",
        "/persons",
        {"name": "A\\B", "samplePath": ""},
    )
    assert status == 400
    assert payload["code"] == "validation_error"

    status, payload = request(resource_server, "PATCH", "/persons/not-an-id", {"name": "x"})
    assert status == 400
    assert payload["code"] == "validation_error"


def test_person_sample_failures_clean_copied_media(resource_server, tmp_path, monkeypatch):
    status, _payload = request(
        resource_server,
        "POST",
        "/persons",
        {"name": "Inference", "samplePath": ""},
    )
    assert status == 200
    session = get_session()
    person_id = session.query(Person).filter_by(display_name="Inference").one().person_id
    session.close()
    source = tmp_path / "source.jpg"
    source.write_bytes(b"image")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))

    class NoFaceEngine:
        def analyze_image(self, _path):
            return FaceResult(has_face=False, error="forced failure")

    monkeypatch.setattr(resource_server.backend_api, "_get_engines", lambda *_args: (NoFaceEngine(), None))
    status, payload = request(
        resource_server,
        "POST",
        f"/persons/{person_id}/samples",
        {"samplePath": str(source)},
    )
    assert status == 400
    assert payload["code"] == "validation_error"
    assert not (tmp_path / "home" / ".facevault" / "samples" / str(person_id)).exists()

    class BrokenEngine:
        def analyze_image(self, _path):
            raise RuntimeError("forced inference failure")

    monkeypatch.setattr(resource_server.backend_api, "_get_engines", lambda *_args: (BrokenEngine(), None))
    status, payload = request(
        resource_server,
        "POST",
        "/persons",
        {"name": "Cleanup", "samplePath": str(source)},
    )
    assert status == 500
    assert payload == {"code": "internal_error", "message": "Internal server error"}
    assert not (tmp_path / "home" / ".facevault" / "samples").exists()


def test_create_person_preserves_no_face_sample_behavior(resource_server, tmp_path, monkeypatch):
    source = tmp_path / "no-face.jpg"
    source.write_bytes(b"image")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))

    class NoFaceEngine:
        def analyze_image(self, _path):
            return FaceResult(has_face=False, error="no face")

    monkeypatch.setattr(resource_server.backend_api, "_get_engines", lambda *_args: (NoFaceEngine(), None))
    status, payload = request(
        resource_server,
        "POST",
        "/persons",
        {"name": "No Face", "samplePath": str(source)},
    )

    assert status == 200
    assert payload["success"] is True
    session = get_session()
    person = session.query(Person).filter_by(display_name="No Face").one()
    assert person.primary_subcluster_id is None
    session.close()
    assert (tmp_path / "home" / ".facevault" / "samples" / str(person.person_id) / source.name).is_file()


def test_staging_filters_tags_and_pages_with_total_before_limit(resource_server):
    session = get_session()
    photo = Photo(file_path="C:/tmp/staging.jpg", file_hash="staging", status="active")
    session.add(photo)
    session.flush()
    first = StagingItem(
        item_type="uncertain_face",
        payload_json="{}",
        photo_id=photo.photo_id,
        source_state="available",
        tags_json='["needs-review","family"]',
        review_state="open",
    )
    second = StagingItem(
        item_type="uncertain_face",
        payload_json="{}",
        photo_id=photo.photo_id,
        source_state="missing",
        tags_json='["family"]',
        review_state="open",
    )
    session.add_all([first, second])
    session.commit()
    first_id = first.staging_id
    session.close()

    query = urlencode([
        ("filterType", "uncertain_face"),
        ("tag", "family"),
        ("tagMode", "all"),
        ("limit", "1"),
        ("offset", "0"),
    ])
    status, payload = request(resource_server, "GET", f"/staging?{query}")
    assert status == 200
    assert payload["total"] == 2
    assert (payload["limit"], payload["offset"]) == (1, 0)
    assert [item["id"] for item in payload["items"]] == [first_id]
    item = payload["items"][0]
    assert set(item) == {
        "id",
        "itemType",
        "payloadJson",
        "createdAt",
        "photoId",
        "representativeFaceId",
        "previewPath",
        "sourceState",
        "tags",
        "reviewState",
    }
    display = json.loads(item["payloadJson"])
    assert item["previewPath"] == display["preview_path"]
    assert item["sourceState"] == display["source_state"]
    assert item["tags"] == display["tags"]

    status, payload = request(resource_server, "GET", "/staging?limit=invalid")
    assert status == 400
    assert payload == {"code": "validation_error", "message": "limit must be an integer"}


def test_staging_get_handles_unidentified_group_without_name_error(resource_server):
    session = get_session()
    subcluster = Subcluster(status="unidentified", member_count=2)
    session.add(subcluster)
    session.flush()
    item = StagingItem(
        item_type="unidentified_group",
        subcluster_id=subcluster.subcluster_id,
        payload_json=json.dumps({"subcluster_id": subcluster.subcluster_id}),
        source_state="available",
        review_state="open",
    )
    session.add(item)
    session.commit()
    item_id = item.staging_id
    session.close()

    status, payload = request(resource_server, "GET", "/staging")
    assert status == 200
    assert any(it["id"] == item_id for it in payload["items"])



def test_staging_resolution_allocates_media_without_joining_a_cluster(resource_server, tmp_path):
    source = tmp_path / "source.jpg"
    source.write_bytes(b"image-data")
    destination = tmp_path / "organized"
    session = get_session()
    photo = Photo(file_path=str(source), file_hash="staging-assign", status="active")
    person = Person(display_name="Alice", status="active")
    session.add_all([photo, person, AppConfig(key="output_dir", value=str(destination))])
    session.flush()
    face = Face(photo_id=photo.photo_id, quality_score=0.12, detection_confidence=0.91)
    session.add(face)
    session.flush()
    item = StagingItem(
        item_type="uncertain_face",
        photo_id=photo.photo_id,
        representative_face_id=face.face_id,
        payload_json=json.dumps({"photo_id": photo.photo_id, "face_id": face.face_id, "quality_score": 0.12}),
    )
    session.add(item)
    session.commit()
    item_id, person_id, face_id = item.staging_id, person.person_id, face.face_id
    session.close()

    status, payload = request(resource_server, "GET", "/staging?filterType=uncertain_face")
    assert status == 200
    display = json.loads(payload["items"][0]["payloadJson"])
    assert display["preview_path"] == str(source)
    assert display["review_reason"] == "low_quality_face"

    status, payload = request(
        resource_server,
        "POST",
        "/staging/resolve",
        {"stagingIds": [item_id], "resolution": f"assign:{person_id}"},
    )
    assert status == 200 and payload["success"] is True
    assert (destination / "Alice" / source.name).read_bytes() == b"image-data"
    session = get_session()
    assert session.query(SubclusterMember).filter_by(face_id=face_id).count() == 0
    session.close()


def test_staging_resolution_commit_failure_restores_media(resource_server, tmp_path, monkeypatch):
    source = tmp_path / "source.jpg"
    source.write_bytes(b"image-data")
    destination = tmp_path / "organized"
    session = get_session()
    person = Person(display_name="Commit Failure", status="active")
    photo = Photo(file_path=str(source), file_hash="commit-failure", status="active")
    session.add_all([person, photo, AppConfig(key="output_dir", value=str(destination))])
    session.flush()
    face = Face(photo_id=photo.photo_id, quality_score=0.1)
    session.add(face)
    session.flush()
    item = StagingItem(
        item_type="uncertain_face",
        photo_id=photo.photo_id,
        representative_face_id=face.face_id,
        payload_json=json.dumps({"photo_id": photo.photo_id, "face_id": face.face_id}),
    )
    session.add(item)
    session.commit()
    item_id, person_id = item.staging_id, person.person_id

    def fail_commit():
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(session, "commit", fail_commit)
    monkeypatch.setattr(resource_server.backend_api, "_session_factory", lambda: session)
    status, payload = request(
        resource_server,
        "POST",
        "/staging/resolve",
        {"stagingIds": [item_id], "resolution": f"assign:{person_id}"},
    )
    assert status == 500
    assert payload == {"code": "internal_error", "message": "Internal server error"}
    assert source.is_file()
    check = get_session().get(StagingItem, item_id)
    assert check.resolved_at is None
    session.close()


def test_staging_replacement_check_and_attach_use_resource_fields(resource_server, tmp_path, monkeypatch):
    replacement = tmp_path / "replacement.jpg"
    replacement.write_bytes(b"replacement")
    session = get_session()
    photo = Photo(file_path=str(tmp_path / "missing.jpg"), file_hash="replacement", status="active")
    session.add(photo)
    session.flush()
    item = StagingItem(item_type="uncertain_face", photo_id=photo.photo_id, payload_json="{}")
    session.add(item)
    session.commit()
    item_id = item.staging_id
    session.close()

    from facevault.core.staging_media_service import StagingMediaService

    monkeypatch.setattr(
        StagingMediaService,
        "_default_embedding_distance",
        staticmethod(lambda _item, _path: 0.2),
    )
    status, payload = request(
        resource_server,
        "POST",
        f"/staging/{item_id}/replacement/check",
        {"replacementPath": str(replacement)},
    )
    assert (status, payload) == (200, {
        "accepted": True,
        "confirmationRequired": False,
        "distance": 0.2,
        "message": "",
    })

    status, payload = request(
        resource_server,
        "POST",
        f"/staging/{item_id}/replacement",
        {"replacementPath": str(replacement), "confirmed": False},
    )
    assert status == 200 and payload["success"] is True
    session = get_session()
    attached = session.get(StagingItem, item_id)
    assert json.loads(attached.payload_json)["replacement_path"] == str(replacement.resolve())
    assert attached.review_state == "replacement_pending"
    session.close()


def test_split_resolution_can_target_existing_and_new_people(resource_server):
    session = get_session()
    source_person = Person(display_name="Legacy", status="active")
    known_person = Person(display_name="Known", status="active")
    session.add_all([source_person, known_person])
    session.flush()
    source_subcluster = Subcluster(person_id=source_person.person_id, status="active")
    session.add(source_subcluster)
    session.flush()
    face_ids = []
    for index in range(4):
        photo = Photo(file_path=f"C:/tmp/{index}.jpg", file_hash=f"split-{index}", status="active")
        embedding = Embedding(vector=np.array([1.0, float(index)], dtype=np.float32).tobytes(), dim=2)
        session.add_all([photo, embedding])
        session.flush()
        face = Face(photo_id=photo.photo_id, embedding_id=embedding.embedding_id, quality_score=0.9)
        session.add(face)
        session.flush()
        face_ids.append(face.face_id)
        session.add(SubclusterMember(subcluster_id=source_subcluster.subcluster_id, face_id=face.face_id))
    staging = StagingItem(item_type="suggested_split", payload_json=json.dumps({
        "person_id": source_person.person_id,
        "source_subcluster_id": source_subcluster.subcluster_id,
        "proposed_clusters": [face_ids[:2], face_ids[2:]],
    }))
    session.add(staging)
    session.commit()
    staging_id = staging.staging_id
    source_subcluster_id = source_subcluster.subcluster_id
    known_person_id = known_person.person_id
    session.close()

    resolution = "split:" + json.dumps({"destinations": [
        {"type": "existing", "person_id": known_person_id},
        {"type": "new", "name": "New person"},
    ]})
    status, payload = request(
        resource_server,
        "POST",
        "/staging/resolve",
        {"stagingIds": [staging_id], "resolution": resolution},
    )
    assert status == 200 and payload["success"] is True
    session = get_session()
    new_person = session.query(Person).filter_by(display_name="New person", status="active").one()
    memberships = session.query(SubclusterMember).filter(SubclusterMember.face_id.in_(face_ids)).all()
    assert {session.get(Subcluster, member.subcluster_id).person_id for member in memberships} == {
        known_person_id,
        new_person.person_id,
    }
    assert session.get(Subcluster, source_subcluster_id).status == "inactive"
    session.close()


def test_event_paging_and_single_undo_preserve_event_dto(resource_server):
    session = get_session()
    person = Person(display_name="Current", status="merged")
    session.add(person)
    session.flush()
    events = [
        EventLog(
            event_type="user_correction",
            actor="user",
            target_type="person",
            target_id=person.person_id,
            before_state='{"display_name":"Original","status":"active"}',
            after_state='{"display_name":"Current","status":"merged"}',
            trigger_reason='{"reason":"test"}',
        ),
        EventLog(
            event_type="config_changed",
            actor="system",
            target_type="config",
            target_id=0,
            before_state="{}",
            after_state="{}",
            trigger_reason='{"reason":"test"}',
        ),
        EventLog(
            event_type="user_correction",
            actor="user",
            target_type="person",
            target_id=person.person_id,
            before_state='{"display_name":"Older"}',
            after_state='{"display_name":"Original"}',
            trigger_reason='{"reason":"test"}',
        ),
    ]
    session.add_all(events)
    session.commit()
    event_id = events[0].event_id
    session.close()

    status, payload = request(resource_server, "GET", "/events?filterActor=user&limit=1&offset=0")
    assert status == 200
    assert (payload["limit"], payload["offset"], payload["total"]) == (1, 0, 2)
    assert len(payload["items"]) == 1
    assert set(payload["items"][0]) == {
        "eventId",
        "timestamp",
        "eventType",
        "actor",
        "targetType",
        "targetId",
        "beforeState",
        "afterState",
        "triggerReason",
        "batchId",
    }

    status, payload = request(resource_server, "POST", f"/events/{event_id}/undo")
    assert status == 200 and payload["success"] is True
    session = get_session()
    assert session.get(Person, person.person_id).display_name == "Original"
    assert session.get(Person, person.person_id).status == "active"
    session.close()


def test_composite_preview_apply_and_face_assignment(resource_server):
    session = get_session()
    source = Person(display_name="Source", status="active")
    target = Person(display_name="Target", status="active")
    photo = Photo(file_path="C:/tmp/face.jpg", file_hash="face-assign", status="active")
    session.add_all([source, target, photo])
    session.flush()
    source_subcluster = Subcluster(person_id=source.person_id, status="active")
    target_subcluster = Subcluster(person_id=target.person_id, status="active", member_count=0)
    face = Face(photo_id=photo.photo_id)
    session.add_all([source_subcluster, target_subcluster, face])
    session.commit()
    source_id, target_id = source.person_id, target.person_id
    source_subcluster_id, target_subcluster_id, face_id = (
        source_subcluster.subcluster_id,
        target_subcluster.subcluster_id,
        face.face_id,
    )
    session.close()

    composite = {
        "actionType": "merge_persons",
        "sourcePersonId": source_id,
        "targetPersonId": target_id,
        "targetIds": [],
        "requestId": "composite-batch",
    }
    status, payload = request(resource_server, "POST", "/operations/composite/preview", composite)
    assert status == 200
    assert set(payload) == {"allowed", "previewJson", "message"}
    preview = json.loads(payload["previewJson"])
    assert payload["allowed"] is True
    assert [item["target_id"] for item in preview["items"]] == [source_id, source_subcluster_id]

    status, payload = request(resource_server, "POST", "/operations/composite/apply", composite)
    assert status == 200 and payload["success"] is True

    status, payload = request(
        resource_server,
        "POST",
        "/operations/faces/assign",
        {
            "faceIds": [face_id],
            "personId": target_id,
            "subclusterId": target_subcluster_id,
            "requestId": "assign-request",
        },
    )
    assert status == 200 and payload == {"success": True, "message": "Assigned 1 face(s)"}
    session = get_session()
    assert session.get(SubclusterMember, (target_subcluster_id, face_id)) is not None
    session.close()


def test_gpu_benchmark_uses_camel_case_fields(resource_server, monkeypatch):
    status, _payload = request(resource_server, "GET", "/dashboard")
    assert status == 200

    class Detection:
        class Session:
            @staticmethod
            def get_providers():
                return ["TestProvider"]

        session = Session()

    class App:
        models = {"detection": Detection()}

        @staticmethod
        def get(_image):
            return []

    class Engine:
        _active_backend = "cpu"
        _app = App()

        def detect_faces(self, _image):
            return self._app.get(_image)

    monkeypatch.setattr(resource_server.backend_api, "_get_engines", lambda *_args: (Engine(), None))
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "Test GPU\n", ""))
    status, payload = request(resource_server, "POST", "/operations/gpu-benchmark")
    assert status == 200
    assert set(payload) == {"deviceName", "iterationsPerSecond", "backendUsed"}
    assert payload["deviceName"] == "Test GPU (TestProvider)"
    assert payload["iterationsPerSecond"] > 0
    assert payload["backendUsed"] == "cpu"


def test_boundary_and_internal_failures_use_standard_error_objects(resource_server):
    session = get_session()
    person = Person(display_name="Finite", status="active")
    session.add(person)
    session.commit()
    person_id = person.person_id
    session.close()

    status, payload = request(
        resource_server,
        "PATCH",
        f"/persons/{person_id}",
        {"customThreshold": float("nan")},
    )
    assert status == 400
    assert payload == {"code": "validation_error", "message": "Invalid JSON body"}

    status, payload = request(resource_server, "GET", "/events?offset=-1")
    assert status == 400
    assert payload == {"code": "validation_error", "message": "offset must be non-negative"}

    status, payload = request(resource_server, "DELETE", "/persons/999999")
    assert status == 404
    assert set(payload) == {"code", "message"}
    assert payload["code"] == "not_found"

    class BrokenApi:
        @staticmethod
        def get_dashboard():
            raise RuntimeError("C:/private/photo.jpg")

    broken = serve_http(BrokenApi(), TOKEN, os.getpid())
    try:
        status, payload = request(broken, "GET", "/dashboard")
        assert status == 500
        assert payload == {"code": "internal_error", "message": "Internal server error"}
        assert "private" not in json.dumps(payload)
    finally:
        broken.shutdown()
        broken.wait_closed(timeout=2)


def test_delete_person_and_merge_persons_lifecycle(resource_server):
    session = get_session()
    p1 = Person(display_name="PersonToDelete", status="active")
    p2 = Person(display_name="PersonMergeSource", status="active")
    p3 = Person(display_name="PersonMergeTarget", status="active")
    session.add_all([p1, p2, p3])
    session.commit()
    p1_id, p2_id, p3_id = p1.person_id, p2.person_id, p3.person_id

    sub1 = Subcluster(person_id=p1_id, status="active", exemplar_face_ids="[]")
    sub2 = Subcluster(person_id=p2_id, status="active", exemplar_face_ids="[]")
    session.add_all([sub1, sub2])
    session.commit()
    sub1_id, sub2_id = sub1.subcluster_id, sub2.subcluster_id
    session.close()

    # 1. Test DELETE /persons/{id}
    status, payload = request(resource_server, "DELETE", f"/persons/{p1_id}")
    assert status == 200
    assert payload == {"success": True, "message": "Deleted person successfully"}

    session = get_session()
    deleted_person = session.get(Person, p1_id)
    assert deleted_person.status == "deleted"
    unlinked_sub = session.get(Subcluster, sub1_id)
    assert unlinked_sub.person_id is None
    delete_event = session.query(EventLog).filter_by(event_type="face_deleted", target_id=p1_id).first()
    assert delete_event is not None
    session.close()

    # Verify GET /persons no longer lists p1
    status, payload = request(resource_server, "GET", "/persons")
    assert status == 200
    listed_ids = [item["id"] for item in payload["items"]]
    assert p1_id not in listed_ids
    assert p2_id in listed_ids
    assert p3_id in listed_ids

    # 2. Test POST /persons/merge
    status, payload = request(
        resource_server,
        "POST",
        "/persons/merge",
        {"sourcePersonId": p2_id, "targetPersonId": p3_id, "batchId": "test-merge"},
    )
    assert status == 200
    assert payload == {"success": True, "message": "Merged persons successfully"}

    session = get_session()
    merged_source = session.get(Person, p2_id)
    assert merged_source.status == "merged"
    surviving_target = session.get(Person, p3_id)
    assert surviving_target.status == "active"
    moved_sub = session.get(Subcluster, sub2_id)
    assert moved_sub.person_id == p3_id
    session.close()

    # Verify GET /persons no longer lists merged source p2, but lists target p3
    status, payload = request(resource_server, "GET", "/persons")
    assert status == 200
    listed_ids = [item["id"] for item in payload["items"]]
    assert p2_id not in listed_ids
    assert p3_id in listed_ids


def test_shutdown_resource_returns_before_graceful_stop(resource_server):
    status, payload = request(resource_server, "POST", "/backend/shutdown")
    assert (status, payload) == (200, {"success": True, "message": "Shutdown scheduled"})
    assert resource_server.wait_closed(timeout=2)
