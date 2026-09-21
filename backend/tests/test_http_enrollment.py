import json
import os
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
import pytest

from facevault.db.database import get_session, init_db
from facevault.db.models import (
    Embedding,
    Face,
    ModelVersion,
    Person,
    Photo,
    StagingItem,
    Subcluster,
    SubclusterMember,
)
from facevault.engine.face_engine import FaceResult
from facevault.service.http_server import serve_http

TOKEN = "test-enrollment-token"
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
def enrollment_server(tmp_path):
    init_db(tmp_path / "enrollment.db")
    server = serve_http(None, TOKEN, os.getpid())
    try:
        yield server
    finally:
        server.shutdown()
        server.wait_closed(timeout=2)


def test_post_persons_enroll_new_person_with_face_ids(enrollment_server):
    session = get_session()
    photo = Photo(file_path="C:/photos/test.jpg", file_hash="hash_test", status="active")
    session.add(photo)
    session.flush()

    v1 = np.zeros(512, dtype=np.float32)
    v1[0] = 1.0
    emb = Embedding(vector=v1.tobytes(), dim=512)
    session.add(emb)
    session.flush()

    face = Face(
        photo_id=photo.photo_id,
        bbox_x=10,
        bbox_y=10,
        bbox_w=100,
        bbox_h=100,
        detection_confidence=0.95,
        quality_score=0.9,
        embedding_id=emb.embedding_id,
    )
    session.add(face)
    session.commit()
    face_id = face.face_id
    session.close()

    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/enroll",
        {
            "name": "Alice Enrollment",
            "faceIds": [face_id],
        },
    )

    assert status == 201
    assert payload["success"] is True
    assert payload["personId"] > 0
    assert payload["displayName"] == "Alice Enrollment"
    assert payload["samplesEnrolled"] == 1
    assert payload["primarySubclusterId"] > 0
    assert isinstance(payload["retroOperationId"], str)
    assert len(payload["retroOperationId"]) > 0

    # Verify background operation can be queried
    op_status, op_payload = request(
        enrollment_server,
        "GET",
        f"/operations/{payload['retroOperationId']}",
    )
    assert op_status == 200
    assert op_payload["kind"] == "retroactive_match"
    assert op_payload["personId"] == payload["personId"]


def test_post_persons_enroll_with_sample_paths(enrollment_server, tmp_path, monkeypatch):
    img = tmp_path / "sample.jpg"
    img.write_bytes(b"dummy image bytes")

    class DummyFaceEngine:
        def analyze_image(self, path):
            vec = np.zeros(512, dtype=np.float32)
            vec[1] = 1.0
            res = FaceResult(has_face=True, det_score=0.98, bbox=(10, 10, 80, 80))
            res.embedding = vec
            return res

    monkeypatch.setattr(
        enrollment_server.backend_api,
        "_get_engines",
        lambda *args: (DummyFaceEngine(), None),
    )

    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/enroll",
        {
            "name": "Bob Sample",
            "samplePaths": [str(img)],
        },
    )

    assert status == 201
    assert payload["success"] is True
    assert payload["personId"] > 0
    assert payload["displayName"] == "Bob Sample"
    assert payload["samplesEnrolled"] == 1
    assert payload["primarySubclusterId"] > 0
    assert "retroOperationId" in payload


def test_post_persons_id_enroll_appends_samples(enrollment_server):
    session = get_session()
    person = Person(display_name="Charlie Append", status="active")
    session.add(person)
    session.flush()

    photo = Photo(file_path="C:/photos/c1.jpg", file_hash="hash_c1", status="active")
    session.add(photo)
    session.flush()

    v1 = np.zeros(512, dtype=np.float32)
    v1[0] = 1.0
    emb1 = Embedding(vector=v1.tobytes(), dim=512)
    session.add(emb1)
    session.flush()

    f1 = Face(
        photo_id=photo.photo_id,
        bbox_x=0, bbox_y=0, bbox_w=50, bbox_h=50,
        detection_confidence=0.9,
        quality_score=0.9,
        embedding_id=emb1.embedding_id,
    )
    session.add(f1)
    session.flush()

    sub = Subcluster(
        person_id=person.person_id,
        exemplar_face_ids=json.dumps([f1.face_id]),
        centroid_vector=v1.tobytes(),
        member_count=1,
        status="active",
    )
    session.add(sub)
    session.flush()
    person.primary_subcluster_id = sub.subcluster_id

    # Face 2 to append
    v2 = np.zeros(512, dtype=np.float32)
    v2[2] = 1.0
    emb2 = Embedding(vector=v2.tobytes(), dim=512)
    session.add(emb2)
    session.flush()

    f2 = Face(
        photo_id=photo.photo_id,
        bbox_x=50, bbox_y=50, bbox_w=50, bbox_h=50,
        detection_confidence=0.92,
        quality_score=0.91,
        embedding_id=emb2.embedding_id,
    )
    session.add(f2)
    session.commit()

    pid = person.person_id
    f2_id = f2.face_id
    session.close()

    status, payload = request(
        enrollment_server,
        "POST",
        f"/persons/{pid}/enroll",
        {
            "faceIds": [f2_id],
        },
    )

    assert status == 200
    assert payload["success"] is True
    assert payload["personId"] == pid
    assert payload["samplesEnrolled"] == 1
    assert "retroOperationId" in payload

    session = get_session()
    updated_sub = session.get(Subcluster, person.primary_subcluster_id)
    assert updated_sub.member_count == 2
    assert f2_id in json.loads(updated_sub.exemplar_face_ids)
    session.close()


def test_staging_merge_suggestion_approve_dismiss_and_get(enrollment_server):
    session = get_session()
    person = Person(display_name="Diana Prince", status="active")
    session.add(person)
    session.flush()

    s1 = Subcluster(person_id=None, status="active", member_count=3)
    s2 = Subcluster(person_id=None, status="active", member_count=2)
    session.add_all([s1, s2])
    session.flush()

    stg1 = StagingItem(
        item_type="merge_suggestion",
        subcluster_id=s1.subcluster_id,
        review_state="pending",
        payload_json=json.dumps({
            "target_person_id": person.person_id,
            "target_person_name": person.display_name,
            "distance": 0.38,
            "similarity_percentage": 82.0,
            "member_count": 3,
        }),
    )
    stg2 = StagingItem(
        item_type="merge_suggestion",
        subcluster_id=s2.subcluster_id,
        review_state="pending",
        payload_json=json.dumps({
            "target_person_id": person.person_id,
            "target_person_name": person.display_name,
            "distance": 0.41,
            "similarity_percentage": 79.0,
            "member_count": 2,
        }),
    )
    session.add_all([stg1, stg2])
    session.commit()

    pid = person.person_id
    stg1_id, stg2_id = stg1.staging_id, stg2.staging_id
    s1_id, s2_id = s1.subcluster_id, s2.subcluster_id
    session.close()

    # 1. GET /staging?filterType=merge_suggestion
    status, payload = request(enrollment_server, "GET", "/staging?filterType=merge_suggestion")
    assert status == 200
    assert payload["total"] == 2
    returned_ids = [item["id"] for item in payload["items"]]
    assert stg1_id in returned_ids
    assert stg2_id in returned_ids

    # 2. POST /staging/{id}/approve
    status, payload = request(enrollment_server, "POST", f"/staging/{stg1_id}/approve")
    assert status == 200
    assert payload["success"] is True

    session = get_session()
    assert session.get(Subcluster, s1_id).person_id == pid
    assert session.get(StagingItem, stg1_id).review_state == "approved"
    session.close()

    # 3. POST /staging/{id}/dismiss
    status, payload = request(enrollment_server, "POST", f"/staging/{stg2_id}/dismiss")
    assert status == 200
    assert payload["success"] is True

    session = get_session()
    assert session.get(Subcluster, s2_id).person_id is None
    assert session.get(StagingItem, stg2_id).review_state == "dismissed"
    session.close()

    # 4. Verified resolved items are no longer pending in GET /staging?filterType=merge_suggestion
    status, payload = request(enrollment_server, "GET", "/staging?filterType=merge_suggestion")
    assert status == 200
    assert payload["total"] == 0


def test_staging_approve_all_merge_suggestions(enrollment_server):
    session = get_session()
    person = Person(display_name="Edward Kenway", status="active")
    session.add(person)
    session.flush()

    s1 = Subcluster(person_id=None, status="active", member_count=4)
    s2 = Subcluster(person_id=None, status="active", member_count=5)
    session.add_all([s1, s2])
    session.flush()

    stg1 = StagingItem(
        item_type="merge_suggestion",
        subcluster_id=s1.subcluster_id,
        review_state="pending",
        payload_json=json.dumps({"target_person_id": person.person_id}),
    )
    stg2 = StagingItem(
        item_type="merge_suggestion",
        subcluster_id=s2.subcluster_id,
        review_state="pending",
        payload_json=json.dumps({"target_person_id": person.person_id}),
    )
    session.add_all([stg1, stg2])
    session.commit()

    pid = person.person_id
    s1_id, s2_id = s1.subcluster_id, s2.subcluster_id
    stg1_id, stg2_id = stg1.staging_id, stg2.staging_id
    session.close()

    status, payload = request(enrollment_server, "POST", "/staging/approve-all")
    assert status == 200
    assert payload["success"] is True
    assert payload.get("approvedCount", payload.get("approved_count")) == 2

    session = get_session()
    assert session.get(Subcluster, s1_id).person_id == pid
    assert session.get(Subcluster, s2_id).person_id == pid
    assert session.get(StagingItem, stg1_id).review_state == "approved"
    assert session.get(StagingItem, stg2_id).review_state == "approved"
    session.close()


def test_input_validation_errors(enrollment_server):
    # 1. Missing name in /persons/enroll
    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/enroll",
        {"faceIds": [1]},
    )
    assert status == 400
    assert payload["code"] == "validation_error"

    # 2. Empty name in /persons/enroll
    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/enroll",
        {"name": "   ", "faceIds": [1]},
    )
    assert status == 400
    assert payload["code"] == "validation_error"

    # 3. Empty samples in /persons/enroll
    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/enroll",
        {"name": "Valid Name", "samplePaths": [], "faceIds": []},
    )
    assert status == 400
    assert payload["code"] == "validation_error"

    # 4. Invalid person ID format in /persons/{id}/enroll
    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/notaninteger/enroll",
        {"faceIds": [1]},
    )
    assert status == 400
    assert payload["code"] == "validation_error"

    # 5. Non-existent person ID in /persons/{id}/enroll
    status, payload = request(
        enrollment_server,
        "POST",
        "/persons/999999/enroll",
        {"faceIds": [1]},
    )
    assert status == 404
    assert payload["code"] == "not_found"

    # 6. Invalid staging ID in /staging/{id}/approve
    status, payload = request(
        enrollment_server,
        "POST",
        "/staging/invalid/approve",
    )
    assert status == 400
    assert payload["code"] == "validation_error"

    # 7. Non-existent staging ID in /staging/{id}/approve
    status, payload = request(
        enrollment_server,
        "POST",
        "/staging/999999/approve",
    )
    assert status == 404
    assert payload["code"] == "not_found"

    # 8. Non-existent staging ID in /staging/{id}/dismiss
    status, payload = request(
        enrollment_server,
        "POST",
        "/staging/999999/dismiss",
    )
    assert status == 404
    assert payload["code"] == "not_found"
