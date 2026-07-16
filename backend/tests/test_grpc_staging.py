import pytest
import grpc
import json
from datetime import datetime
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
from facevault.db.database import init_db, get_session
from facevault.db.models import AppConfig, Embedding, Face, Person, Photo, StagingItem, Subcluster, SubclusterMember
import numpy as np

@pytest.fixture
def grpc_server(tmp_path):
    init_db(tmp_path / "test.db") # Uses a temporary clean test DB path
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(PhotoManagementServicer(), server)
    port = server.add_insecure_port("[::]:0")
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    client = photomgmt_pb2_grpc.PhotoManagementStub(channel)
    yield client
    server.stop(0)

def test_grpc_dashboard_and_staging(grpc_server):
    # Verify GetDashboard returns successfully
    dash = grpc_server.GetDashboard(photomgmt_pb2.Empty())
    assert hasattr(dash, "total_photos")
    
    # Verify GetStagingItems stream doesn't crash
    items = list(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(limit=10, offset=0, filter_type="all")))
    assert isinstance(items, list)


def test_resolve_rpc_commit_failure_keeps_staging_and_restores_file(tmp_path, monkeypatch):
    """The RPC transaction boundary must undo filesystem work on commit failure."""
    from facevault.service import grpc_server as grpc_module
    source = tmp_path / "rpc-source.jpg"; source.write_bytes(b"image")
    init_db(tmp_path / "commit-failure.db")
    session = get_session()
    person = Person(display_name="RPC Person", status="active")
    photo = Photo(file_path=str(source), file_hash="rpc-commit-failure", status="active")
    session.add_all([person, photo]); session.flush()
    face = Face(photo_id=photo.photo_id, quality_score=0.1)
    session.add(face); session.flush()
    item = StagingItem(item_type="uncertain_face", photo_id=photo.photo_id,
                       representative_face_id=face.face_id,
                       payload_json=json.dumps({"photo_id": photo.photo_id, "face_id": face.face_id}))
    session.add(item); session.commit()
    item_id = item.staging_id
    real_session = session
    original_commit = real_session.commit
    def fail_commit():
        raise RuntimeError("simulated commit failure")
    monkeypatch.setattr(real_session, "commit", fail_commit)
    monkeypatch.setattr(grpc_module, "get_session", lambda: real_session)
    response = grpc_module.PhotoManagementServicer().ResolveStagingItems(
        photomgmt_pb2.ResolveRequest(staging_ids=[item.staging_id], resolution=f"assign:{person.person_id}"), None)
    assert not response.success
    assert source.is_file()
    check = get_session().get(StagingItem, item_id)
    assert check.resolved_at is None
    monkeypatch.setattr(real_session, "commit", original_commit)
    real_session.close()


def test_uncertain_face_assignment_copies_photo_without_joining_cluster(grpc_server, tmp_path):
    source = tmp_path / "source.jpg"
    source.write_bytes(b"image-data")
    destination = tmp_path / "organized"
    session = get_session()
    photo = Photo(file_path=str(source), file_hash="preview-hash", status="active")
    session.add(photo)
    session.flush()
    face = Face(photo_id=photo.photo_id, quality_score=0.12, detection_confidence=0.91)
    person = Person(display_name="Alice", status="active")
    session.add_all([face, person, AppConfig(key="output_dir", value=str(destination))])
    session.flush()
    staging = StagingItem(
        item_type="uncertain_face",
        payload_json=json.dumps({
            "face_id": face.face_id,
            "photo_id": photo.photo_id,
            "quality_score": 0.12,
            "bbox": [1, 2, 10, 12],
        }),
    )
    session.add(staging)
    session.commit()

    item = next(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(filter_type="uncertain_face")))
    payload = json.loads(item.payload_json)
    assert payload["preview_path"] == str(source)
    assert payload["review_reason"] == "low_quality_face"

    response = grpc_server.ResolveStagingItems(photomgmt_pb2.ResolveRequest(
        staging_ids=[staging.staging_id], resolution=f"assign:{person.person_id}"))
    assert response.success
    assert (destination / "Alice" / source.name).read_bytes() == b"image-data"
    assert session.query(SubclusterMember).filter_by(face_id=face.face_id).count() == 0
    session.close()


def test_staging_preview_uses_current_photo_path_and_reports_availability(grpc_server, tmp_path):
    moved = tmp_path / "organized" / "moved.jpg"
    moved.parent.mkdir()
    moved.write_bytes(b"image-data")
    session = get_session()
    available_photo = Photo(file_path=str(moved), file_hash="moved-preview", status="active")
    missing_photo = Photo(file_path=str(tmp_path / "missing.jpg"), file_hash="missing-preview", status="active")
    session.add_all([available_photo, missing_photo])
    session.flush()
    session.add_all([
        StagingItem(item_type="uncertain_face", payload_json=json.dumps({
            "photo_id": available_photo.photo_id,
            "preview_path": "obsolete/path.jpg",
        })),
        StagingItem(item_type="uncertain_face", payload_json=json.dumps({
            "photo_id": missing_photo.photo_id,
            "preview_path": "also/obsolete.jpg",
        })),
    ])
    session.commit()

    items = list(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(filter_type="uncertain_face")))
    payloads = [json.loads(item.payload_json) for item in items]
    available_payload = next(payload for payload in payloads if payload["photo_id"] == available_photo.photo_id)
    missing_payload = next(payload for payload in payloads if payload["photo_id"] == missing_photo.photo_id)
    assert available_payload["preview_path"] == str(moved)
    assert available_payload["preview_unavailable"] is False
    assert missing_payload["preview_unavailable"] is True
    session.close()


def test_staging_invalid_payload_has_no_preview(grpc_server):
    session = get_session()
    session.add(StagingItem(item_type="uncertain_face", payload_json="{invalid json"))
    session.commit()

    item = next(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(filter_type="uncertain_face")))
    payload = json.loads(item.payload_json)
    assert payload["review_reason"] == "invalid_payload"
    assert payload["preview_path"] == ""
    assert payload["preview_unavailable"] is True
    session.close()


def test_get_staging_items_exposes_typed_fields_filters_tags_and_pages_deterministically(grpc_server):
    session = get_session()
    photo = Photo(file_path="C:/tmp/staging.jpg", file_hash="staging-hash", status="active")
    session.add(photo)
    session.flush()
    first = StagingItem(
        item_type="uncertain_face", payload_json="{}", photo_id=photo.photo_id,
        preview_path="C:/cache/first.jpg", source_state="available",
        tags_json=json.dumps(["needs-review", "family"]), review_state="open",
    )
    second = StagingItem(
        item_type="uncertain_face", payload_json="{}", photo_id=photo.photo_id,
        preview_path="C:/cache/second.jpg", source_state="missing",
        tags_json=json.dumps(["family"]), review_state="open",
    )
    session.add_all([first, second])
    session.commit()

    request = photomgmt_pb2.GetStagingRequest(
        limit=1, offset=1, filter_type="uncertain_face", tags=["family"],
        tag_mode="all", source_state="available",
    )
    items = list(grpc_server.GetStagingItems(request))

    assert [item.id for item in items] == []
    first_page = list(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(
        limit=1, offset=0, filter_type="uncertain_face", tags=["family"], tag_mode="all")))
    assert [item.id for item in first_page] == [first.staging_id]
    item = first_page[0]
    assert item.photo_id == photo.photo_id
    assert item.preview_path == json.loads(item.payload_json)["preview_path"]
    assert item.source_state == "available"
    assert list(item.tags) == ["needs-review", "family"]
    assert item.review_state == "open"
    session.close()


def test_staging_typed_display_fields_match_the_display_payload(grpc_server):
    session = get_session()
    photo = Photo(file_path="C:/tmp/effective-preview.jpg", file_hash="effective-preview", status="active")
    session.add(photo)
    session.flush()
    session.add(StagingItem(
        item_type="uncertain_face", payload_json="{}", photo_id=photo.photo_id,
        preview_path="C:/stale-cache.jpg", source_state="available",
        tags_json=json.dumps(["needs-review"]), review_state="open",
    ))
    session.commit()

    item = next(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(filter_type="uncertain_face")))
    display = json.loads(item.payload_json)

    assert item.preview_path == display["preview_path"]
    assert item.source_state == display["source_state"]
    assert list(item.tags) == display["tags"]
    session.close()


def test_attach_replacement_rejects_a_resolved_staging_case(grpc_server, tmp_path):
    replacement = tmp_path / "replacement.jpg"
    replacement.write_bytes(b"replacement")
    session = get_session()
    item = StagingItem(item_type="uncertain_face", payload_json="{}", resolution="dismiss", resolved_at=datetime.utcnow())
    session.add(item)
    session.commit()

    response = grpc_server.AttachStagingReplacement(photomgmt_pb2.AttachStagingReplacementRequest(
        staging_id=item.staging_id, replacement_path=str(replacement), confirmed=True))

    assert not response.success
    assert "resolved" in response.message.lower()
    session.close()


def test_split_can_target_an_existing_person_and_a_new_person(grpc_server):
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
        session.add(photo)
        session.flush()
        embedding = Embedding(vector=np.array([1.0, float(index)], dtype=np.float32).tobytes(), dim=2)
        session.add(embedding)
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

    response = grpc_server.ResolveStagingItems(photomgmt_pb2.ResolveRequest(
        staging_ids=[staging.staging_id], resolution="split:" + json.dumps({"destinations": [
            {"type": "existing", "person_id": known_person.person_id},
            {"type": "new", "name": "New person"},
        ]})))
    assert response.success
    new_person = session.query(Person).filter_by(display_name="New person", status="active").one()
    target_memberships = session.query(SubclusterMember).filter(
        SubclusterMember.face_id.in_(face_ids)
    ).all()
    target_persons = {session.get(Subcluster, member.subcluster_id).person_id for member in target_memberships}
    assert target_persons == {known_person.person_id, new_person.person_id}
    session.expire_all()
    assert session.get(Subcluster, source_subcluster.subcluster_id).status == "inactive"
    session.close()
