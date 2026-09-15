import json
import logging
import os
import threading
import time
from http.client import HTTPConnection
from pathlib import Path

import cv2
import numpy as np
import pytest

from facevault.config import Config
from facevault.core.library_paths import is_forbidden_path, managed_scan_exclusions
from facevault.db.database import get_session, init_db
from facevault.db.models import Person, Photo, PhotoIdentityAssignment, PhotoLocation
from facevault.service.backend_api import (
    BackendApi,
    _iter_scan_files,
    _parse_scan_depth,
)
from facevault.service.http_server import serve_http

TOKEN = "test-launch-token"
_NO_BODY = object()

REQUIRED_OPERATION_FIELDS = {
    "id",
    "kind",
    "running",
    "finished",
    "cancelled",
    "total",
    "processed",
    "ingested",
    "skipped",
    "moved",
    "copied",
    "unknown",
    "no_face",
    "noFace",
    "errors",
    "currentFile",
    "statusMessage",
}
SCAN_OPERATION_FIELDS = REQUIRED_OPERATION_FIELDS | {"fileLogs"}


def request(server, method, path, body=_NO_BODY):
    headers = {"X-FaceVault-Token": TOKEN}
    encoded = None
    if body is not _NO_BODY:
        encoded = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    connection = HTTPConnection(server.host, server.port, timeout=10)
    try:
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        raw = response.read().decode("utf-8")
        return response.status, json.loads(raw)
    finally:
        connection.close()


def poll_operation(server, op_id, timeout=10.0, predicate=None):
    deadline = time.time() + timeout
    last_payload = None
    while time.time() < deadline:
        status, payload = request(server, "GET", f"/operations/{op_id}")
        assert status == 200
        last_payload = payload
        if predicate is not None and predicate(payload):
            return payload
        if predicate is None and payload.get("finished"):
            return payload
        time.sleep(0.05)
    raise TimeoutError(f"Operation {op_id} did not reach expected condition. Last: {last_payload}")


@pytest.fixture
def operation_server(tmp_path):
    init_db(tmp_path / "ops.db")
    session = get_session()
    try:
        cfg = Config(session)
        cfg.set("output_dir", str(tmp_path / "output"))
        cfg.set("gpu_backend", "cpu")
    finally:
        session.close()

    api = BackendApi()
    server = serve_http(api, TOKEN, os.getpid())
    try:
        yield server
    finally:
        server.shutdown()
        server.wait_closed(timeout=2)


def test_post_scan_returns_202_and_polls_to_completion(operation_server, tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(scan_dir / "sample.jpg"), img)

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)]},
    )

    assert status == 202
    assert set(payload.keys()) == SCAN_OPERATION_FIELDS
    assert payload["kind"] == "scan"
    assert payload["running"] is True
    assert payload["finished"] is False
    assert payload["cancelled"] is False
    assert isinstance(payload["id"], str) and len(payload["id"]) > 0

    final = poll_operation(operation_server, payload["id"])
    assert set(final.keys()) == SCAN_OPERATION_FIELDS
    assert final["running"] is False
    assert final["finished"] is True
    assert final["cancelled"] is False
    assert final["total"] == 1
    assert final["processed"] == 1
    assert final["ingested"] == 1
    assert final["errors"] == 0
    assert final["fileLogs"] == ["sample.jpg → No_Face"]
    assert "Scan completed" in final["statusMessage"]


def test_post_scan_propagates_force_reprocess(operation_server, tmp_path, monkeypatch):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(scan_dir / "force.jpg"), img)

    from facevault.core.ingestion_service import IngestionService

    seen = []
    original_ingest = IngestionService.ingest_file

    def wrapped(self, file_path, batch_id=None, force_reprocess=False):
        seen.append(force_reprocess)
        return original_ingest(self, file_path, batch_id=batch_id, force_reprocess=force_reprocess)

    monkeypatch.setattr(IngestionService, "ingest_file", wrapped)

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)], "forceReprocess": True},
    )

    assert status == 202
    poll_operation(operation_server, payload["id"])
    assert seen == [True]


def test_concurrent_scan_rejection(operation_server, tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(scan_dir / "test.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    gate = threading.Event()
    release = threading.Event()

    from facevault.core.ingestion_service import IngestionService

    original_ingest = IngestionService.ingest_file

    def slow_ingest(self, *args, **kwargs):
        gate.set()
        release.wait(timeout=5)
        return original_ingest(self, *args, **kwargs)

    IngestionService.ingest_file = slow_ingest
    try:
        status1, payload1 = request(
            operation_server,
            "POST",
            "/operations/scan",
            {"paths": [str(scan_dir)]},
        )
        assert status1 == 202
        assert gate.wait(timeout=15)

        status2, payload2 = request(
            operation_server,
            "POST",
            "/operations/scan",
            {"paths": [str(scan_dir)]},
        )
        assert status2 == 400
        assert payload2 == {
            "code": "validation_error",
            "message": "A scan is already running.",
        }
    finally:
        release.set()
        IngestionService.ingest_file = original_ingest
        poll_operation(operation_server, payload1["id"])


def test_cancel_running_scan(operation_server, tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        cv2.imwrite(str(scan_dir / f"test_{i}.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    gate = threading.Event()
    release = threading.Event()

    from facevault.core.ingestion_service import IngestionService

    original_ingest = IngestionService.ingest_file

    def paused_ingest(self, *args, **kwargs):
        gate.set()
        release.wait(timeout=5)
        return original_ingest(self, *args, **kwargs)

    IngestionService.ingest_file = paused_ingest
    try:
        status, payload = request(
            operation_server,
            "POST",
            "/operations/scan",
            {"paths": [str(scan_dir)]},
        )
        assert status == 202
        op_id = payload["id"]
        assert gate.wait(timeout=15)

        status_cancel, cancel_res = request(
            operation_server,
            "POST",
            f"/operations/{op_id}/cancel",
        )
        assert status_cancel == 200
        assert cancel_res["success"] is True

        # Polling immediately or after release should reflect cancelled state
        release.set()
        final = poll_operation(operation_server, op_id)
        assert final["finished"] is True
        assert final["running"] is False
        assert final["cancelled"] is True
        assert "cancelled" in final["statusMessage"].lower()
    finally:
        release.set()
        IngestionService.ingest_file = original_ingest


def test_unknown_operation_id_returns_404(operation_server):
    status_get, payload_get = request(
        operation_server,
        "GET",
        "/operations/nonexistent-uuid",
    )
    assert status_get == 404
    assert payload_get == {"code": "not_found", "message": "Operation not found"}

    status_cancel, payload_cancel = request(
        operation_server,
        "POST",
        "/operations/nonexistent-uuid/cancel",
    )
    assert status_cancel == 404
    assert payload_cancel == {"code": "not_found", "message": "Operation not found"}


def test_cancel_already_finished_operation(operation_server, tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(scan_dir / "finished.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)]},
    )
    assert status == 202
    op_id = payload["id"]
    poll_operation(operation_server, op_id)

    status_cancel, payload_cancel = request(
        operation_server,
        "POST",
        f"/operations/{op_id}/cancel",
    )
    assert status_cancel == 200
    assert payload_cancel["success"] is False


def test_post_refinement_returns_202_and_polls_to_completion(operation_server):
    status, payload = request(
        operation_server,
        "POST",
        "/operations/refinement",
        {"maxCandidates": 100, "requestId": "req-test-1", "sinceUnix": 0},
    )

    assert status == 202
    assert set(payload.keys()) == REQUIRED_OPERATION_FIELDS
    assert payload["kind"] == "refinement"
    assert payload["running"] is True
    assert payload["finished"] is False
    assert payload["cancelled"] is False

    final = poll_operation(operation_server, payload["id"])
    assert set(final.keys()) == REQUIRED_OPERATION_FIELDS
    assert final["running"] is False
    assert final["finished"] is True
    assert final["cancelled"] is False
    assert "No refinement candidates found." in final["statusMessage"]


def test_scan_failure_does_not_disclose_media_path(operation_server, tmp_path, monkeypatch, caplog):
    scan_dir = tmp_path / "secret_media"
    scan_dir.mkdir(parents=True, exist_ok=True)
    private_file = scan_dir / "private_identity.jpg"
    private_file.write_bytes(b"image")

    from facevault.core.ingestion_service import IngestionService

    def failing_ingest(*_args, **_kwargs):
        raise RuntimeError(str(private_file))

    monkeypatch.setattr(IngestionService, "ingest_file", failing_ingest)
    caplog.set_level(logging.ERROR)

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)]},
    )
    assert status == 202
    op_id = payload["id"]

    final = poll_operation(operation_server, op_id)
    assert final["finished"] is True
    assert final["running"] is False
    assert final["errors"] > 0
    assert str(private_file) not in final["statusMessage"]
    assert str(private_file) not in caplog.text


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", 0), ("2", 2), ("all", None), ("ALL", None), ("invalid", 0), (None, None)],
)
def test_parse_scan_depth_preserves_legacy_contract(value, expected):
    assert _parse_scan_depth(value) == expected


def test_iter_scan_files_honors_maximum_subdirectory_depth_and_exclusions(tmp_path):
    root = tmp_path / "root"
    direct = root / "direct.jpg"
    child = root / "child" / "child.jpg"
    grandchild = root / "child" / "grandchild" / "grandchild.jpg"
    excluded = root / "skip" / "skip.jpg"
    for image_path in (direct, child, grandchild, excluded):
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image_path.write_bytes(b"image")

    discovered = list(_iter_scan_files([root], [excluded.parent], 1, None))
    assert discovered == [direct, child]


def test_iter_scan_files_includes_supported_videos(tmp_path):
    root = tmp_path / "root"
    movie = root / "clip.mp4"
    nested_movie = root / "nested" / "clip.mov"
    unsupported = root / "notes.txt"
    for path in (movie, nested_movie, unsupported):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"media")

    discovered = list(_iter_scan_files([root], [], None, None))
    assert discovered == [movie, nested_movie]


def test_server_shutdown_cancels_running_operations(tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(scan_dir / "test.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    init_db(tmp_path / "shutdown_ops.db")
    session = get_session()
    try:
        cfg = Config(session)
        cfg.set("output_dir", str(tmp_path / "output"))
        cfg.set("gpu_backend", "cpu")
    finally:
        session.close()

    api = BackendApi()
    server = serve_http(api, TOKEN, os.getpid())

    gate = threading.Event()
    from facevault.core.ingestion_service import IngestionService

    original_ingest = IngestionService.ingest_file

    def slow_ingest(self, *args, **kwargs):
        gate.set()
        time.sleep(1.0)
        return original_ingest(self, *args, **kwargs)

    IngestionService.ingest_file = slow_ingest
    try:
        status, payload = request(server, "POST", "/operations/scan", {"paths": [str(scan_dir)]})
        assert status == 202
        op_id = payload["id"]
        assert gate.wait(timeout=15)

        server.shutdown()
        server.wait_closed(timeout=5)

        op = api.get_operation(op_id)
        assert op["cancelled"] is True
    finally:
        IngestionService.ingest_file = original_ingest


def test_normal_scan_excludes_managed_directories_at_all_depths(tmp_path):
    init_db(tmp_path / "test.db")
    session = get_session()
    try:
        person = Person(display_name="Nhung", status="active")
        session.add(person)
        session.commit()

        library = tmp_path / "library"
        (library / "Nhung").mkdir(parents=True)
        (library / "Nhung" / "nhung.jpg").write_bytes(b"nhung")
        (library / "Unknown").mkdir(parents=True)
        (library / "Unknown" / "unknown.jpg").write_bytes(b"unknown")
        (library / "No_Face").mkdir(parents=True)
        (library / "No_Face" / "noface.jpg").write_bytes(b"noface")
        (library / "DoNot_Scan").mkdir(parents=True)
        (library / "DoNot_Scan" / "secret.jpg").write_bytes(b"secret")
        (library / "root.jpg").write_bytes(b"root")

        exclusions = managed_scan_exclusions(session, library)
        files = list(_iter_scan_files([library], exclusions, None, None))
        assert [p.name for p in files] == ["root.jpg"]
    finally:
        session.close()


def test_normal_scan_never_opens_do_not_scan(tmp_path):
    library = tmp_path / "library"
    forbidden_file = library / "DoNot_Scan" / "secret.jpg"
    forbidden_file.parent.mkdir(parents=True, exist_ok=True)
    forbidden_file.write_bytes(b"secret")

    files = list(_iter_scan_files([library], [library / "DoNot_Scan"], None, None))
    assert files == []


def test_start_scan_rejects_forbidden_path(operation_server, tmp_path):
    output_dir = tmp_path / "output"
    forbidden_dir = output_dir / "DoNot_Scan"
    forbidden_dir.mkdir(parents=True, exist_ok=True)
    (forbidden_dir / "secret.jpg").write_bytes(b"secret")

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(forbidden_dir)]},
    )
    assert status == 400
    assert payload["code"] == "validation_error"
    assert "forbidden" in payload["message"].lower() or "donot_scan" in payload["message"].lower()


def test_scan_moves_no_face_media_to_no_face(operation_server, tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(scan_dir / "plain.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)]},
    )
    assert status == 202
    final = poll_operation(operation_server, payload["id"])
    assert final["finished"] is True
    assert final["errors"] == 0
    assert final["ingested"] == 1
    assert final["moved"] >= 1

    output_dir = tmp_path / "output"
    no_face_dest = output_dir / "No_Face" / "plain.jpg"
    assert no_face_dest.is_file()


def test_scan_excludes_managed_directories_end_to_end(operation_server, tmp_path):
    output_dir = tmp_path / "output"
    unknown_dir = output_dir / "Unknown"
    unknown_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(unknown_dir / "managed_photo.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    scan_dir = tmp_path / "incoming"
    scan_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(scan_dir / "incoming.jpg"), np.zeros((100, 100, 3), dtype=np.uint8))

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(tmp_path)]},
    )
    assert status == 202
    final = poll_operation(operation_server, payload["id"])
    assert final["finished"] is True
    assert final["total"] == 1
    assert final["ingested"] == 1


def test_force_rescan_same_hash_copies_run_once(operation_server, tmp_path, monkeypatch):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    first = scan_dir / "first.jpg"
    second = scan_dir / "second.jpg"
    cv2.imwrite(str(first), img)
    cv2.imwrite(str(second), img)

    from facevault.core.ingestion_service import IngestionService
    ingested_hashes = []
    original_ingest = IngestionService.ingest_file

    def spy_ingest(self, file_path, batch_id=None, force_reprocess=False):
        from facevault.core.file_hash import sha256_file
        ingested_hashes.append(sha256_file(file_path))
        return original_ingest(self, file_path, batch_id=batch_id, force_reprocess=force_reprocess)

    monkeypatch.setattr(IngestionService, "ingest_file", spy_ingest)

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)], "forceReprocess": True},
    )
    assert status == 202
    final = poll_operation(operation_server, payload["id"])
    assert final["finished"] is True
    assert final["errors"] == 0
    assert len(ingested_hashes) == 1
    assert final["total"] == 1


def test_force_rescan_preserves_manual_assignment_and_reorganizes(operation_server, tmp_path):
    output_dir = tmp_path / "output"
    photo_file = output_dir / "Unknown" / "manual.jpg"
    photo_file.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(photo_file), np.zeros((100, 100, 3), dtype=np.uint8))
    from facevault.core.file_hash import sha256_file
    fhash = sha256_file(photo_file)

    session = get_session()
    try:
        person = Person(display_name="Nhung", status="active")
        session.add(person)
        session.flush()
        photo = Photo(file_path=str(photo_file), file_hash=fhash, status="active")
        session.add(photo)
        session.flush()
        assignment = PhotoIdentityAssignment(
            photo_id=photo.photo_id, person_id=person.person_id, evidence_type="manual",
            assignment_method="user_confirmed", authority="manual",
        )
        location = PhotoLocation(
            photo_id=photo.photo_id, path=str(photo_file), role="canonical",
            content_hash=fhash,
        )
        session.add_all([assignment, location])
        session.commit()
    finally:
        session.close()

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(photo_file)], "forceReprocess": True},
    )
    assert status == 202
    final = poll_operation(operation_server, payload["id"])
    assert final["finished"] is True
    assert final["errors"] == 0

    dest = output_dir / "Nhung" / "manual.jpg"
    assert dest.is_file()


def test_rename_person_moves_folder_and_updates_all_locations(operation_server, tmp_path):
    output_dir = tmp_path / "output"
    person_dir = output_dir / "Nhung"
    person_dir.mkdir(parents=True, exist_ok=True)
    photo_file = person_dir / "photo.jpg"
    cv2.imwrite(str(photo_file), np.zeros((100, 100, 3), dtype=np.uint8))
    from facevault.core.file_hash import sha256_file
    fhash = sha256_file(photo_file)

    session = get_session()
    try:
        person = Person(display_name="Nhung", status="active")
        session.add(person)
        session.flush()
        person_id = person.person_id
        photo = Photo(file_path=str(photo_file), file_hash=fhash, status="active")
        session.add(photo)
        session.flush()
        location = PhotoLocation(
            photo_id=photo.photo_id, person_id=person.person_id, path=str(photo_file),
            role="canonical", content_hash=fhash,
        )
        session.add(location)
        session.commit()
    finally:
        session.close()

    status, payload = request(
        operation_server,
        "PATCH",
        f"/persons/{person_id}",
        {"name": "Cẩm Nhung"},
    )
    assert status == 200
    assert payload["success"] is True

    assert not (output_dir / "Nhung").exists()
    assert (output_dir / "Cẩm Nhung").is_dir()
    assert (output_dir / "Cẩm Nhung" / "photo.jpg").is_file()

    session = get_session()
    try:
        updated_person = session.get(Person, person_id)
        assert updated_person.display_name == "Cẩm Nhung"
        locs = session.query(PhotoLocation).filter_by(person_id=person_id).all()
        assert len(locs) == 1
        assert "Cẩm Nhung" in locs[0].path
        assert not (output_dir / "Nhung" / "photo.jpg").exists()
        photo_row = session.get(Photo, photo.photo_id)
        assert "Cẩm Nhung" in photo_row.file_path
    finally:
        session.close()


def test_rename_collision_rejects_without_partial_change(operation_server, tmp_path):
    output_dir = tmp_path / "output"
    nhung_dir = output_dir / "Nhung"
    nhung_dir.mkdir(parents=True, exist_ok=True)
    ha_dir = output_dir / "Ha"
    ha_dir.mkdir(parents=True, exist_ok=True)

    session = get_session()
    try:
        nhung = Person(display_name="Nhung", status="active")
        session.add(nhung)
        session.commit()
        nhung_id = nhung.person_id
    finally:
        session.close()

    status, payload = request(
        operation_server,
        "PATCH",
        f"/persons/{nhung_id}",
        {"name": "HA"},
    )
    assert status == 400
    assert nhung_dir.is_dir()

    session = get_session()
    try:
        assert session.get(Person, nhung_id).display_name == "Nhung"
    finally:
        session.close()


def test_rename_reserved_or_invalid_names_rejected(operation_server, tmp_path):
    session = get_session()
    try:
        person = Person(display_name="ValidPerson", status="active")
        session.add(person)
        session.commit()
        pid = person.person_id
    finally:
        session.close()

    for bad_name in ["CON", "AUX", "Unknown", "No_Face", "DoNot_Scan", "Bad*Name", "Bad/Name", ""]:
        status, _ = request(
            operation_server,
            "PATCH",
            f"/persons/{pid}",
            {"name": bad_name},
        )
        assert status == 400


def test_case_only_rename_on_windows(operation_server, tmp_path):
    output_dir = tmp_path / "output"
    person_dir = output_dir / "nhung"
    person_dir.mkdir(parents=True, exist_ok=True)
    photo_file = person_dir / "photo.jpg"
    cv2.imwrite(str(photo_file), np.zeros((100, 100, 3), dtype=np.uint8))
    from facevault.core.file_hash import sha256_file
    fhash = sha256_file(photo_file)

    session = get_session()
    try:
        person = Person(display_name="nhung", status="active")
        session.add(person)
        session.flush()
        pid = person.person_id
        photo = Photo(file_path=str(photo_file), file_hash=fhash, status="active")
        session.add(photo)
        session.flush()
        loc = PhotoLocation(
            photo_id=photo.photo_id, person_id=person.person_id, path=str(photo_file),
            role="canonical", content_hash=fhash,
        )
        session.add(loc)
        session.commit()
    finally:
        session.close()

    status, payload = request(
        operation_server,
        "PATCH",
        f"/persons/{pid}",
        {"name": "Nhung"},
    )
    assert status == 200
    assert payload["success"] is True

    session = get_session()
    try:
        assert session.get(Person, pid).display_name == "Nhung"
        loc = session.query(PhotoLocation).filter_by(person_id=pid).first()
        assert "Nhung" in loc.path
    finally:
        session.close()


def test_scan_progress_tracks_distinct_placement_counters(operation_server, tmp_path):
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir(parents=True, exist_ok=True)
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(scan_dir / "scenery.jpg"), img)

    status, payload = request(
        operation_server,
        "POST",
        "/operations/scan",
        {"paths": [str(scan_dir)]},
    )
    assert status == 202
    final = poll_operation(operation_server, payload["id"])
    assert final["finished"] is True
    assert final["errors"] == 0
    assert final["moved"] == 1
    assert final["no_face"] == 1
    assert final["noFace"] == 1
    assert final["copied"] == 0
    assert final["unknown"] == 0
