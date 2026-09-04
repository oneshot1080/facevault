import pytest
import grpc
import cv2
import logging
import numpy as np
import threading
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import (
    PhotoManagementServicer,
    _iter_scan_files,
    _parse_scan_depth,
)
from facevault.db.database import init_db

@pytest.fixture
def grpc_client(tmp_path):
    init_db(tmp_path / "test.db")
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(PhotoManagementServicer(), server)
    port = server.add_insecure_port("[::]:0")
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    client = photomgmt_pb2_grpc.PhotoManagementStub(channel)
    yield client
    server.stop(0)

def test_grpc_ingestion_stream(grpc_client, tmp_path):
    # Setup test image file
    test_file = tmp_path / "test.jpg"
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(test_file), img)
    
    # Trigger ingest
    req = photomgmt_pb2.IngestRequest(paths=[str(tmp_path)], exclude_paths=[])
    updates = list(grpc_client.IngestPhotos(req))
    
    assert len(updates) > 0
    assert updates[0].status_message == "Discovering files..."
    assert updates[-1].finished is True


def test_grpc_ingestion_propagates_force_reprocess(grpc_client, tmp_path, monkeypatch):
    test_file = tmp_path / "force.jpg"
    cv2.imwrite(str(test_file), np.zeros((100, 100, 3), dtype=np.uint8))
    from facevault.core.ingestion_service import IngestionService
    original = IngestionService.ingest_file
    seen = []

    def wrapped(self, file_path, batch_id=None, force_reprocess=False):
        seen.append(force_reprocess)
        return original(self, file_path, batch_id=batch_id, force_reprocess=force_reprocess)

    monkeypatch.setattr(IngestionService, "ingest_file", wrapped)
    updates = list(grpc_client.IngestPhotos(
        photomgmt_pb2.IngestRequest(paths=[str(tmp_path)], force_reprocess=True)
    ))
    assert updates[-1].finished is True
    assert seen == [True]


def test_scan_failure_log_does_not_disclose_media_path(tmp_path, monkeypatch, caplog):
    from facevault.core.ingestion_service import IngestionService

    init_db(tmp_path / "log.db")
    media_path = tmp_path / "private.jpg"
    media_path.write_bytes(b"image")
    servicer = PhotoManagementServicer()
    monkeypatch.setattr(servicer, "_get_engines", lambda *_args: (object(), object()))
    monkeypatch.setattr(
        IngestionService,
        "ingest_file",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError(str(media_path))),
    )
    caplog.set_level(logging.ERROR, logger="facevault.service.grpc_server")

    updates = list(servicer.IngestPhotos(
        photomgmt_pb2.IngestRequest(paths=[str(media_path)]),
        None,
    ))

    assert updates[-1].finished is True
    assert str(media_path) not in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", 0), ("2", 2), ("all", None), ("ALL", None), ("invalid", 0)],
)
def test_parse_scan_depth_uses_zero_for_invalid_values(value, expected):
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


def test_stop_scan_signals_the_active_scan():
    servicer = PhotoManagementServicer()
    active_scan = threading.Event()
    servicer._scan_cancel_event = active_scan

    response = servicer.StopScan(photomgmt_pb2.Empty(), None)

    assert response.success is True
    assert active_scan.is_set()


def test_progress_update_exposes_ingested_and_skipped():
    update = photomgmt_pb2.ProgressUpdate(ingested=2, skipped=3)
    assert update.ingested == 2
    assert update.skipped == 3


def test_scan_progress_returns_last_scan_snapshot():
    servicer = PhotoManagementServicer()
    servicer._update_scan_state(running=False, total=3, processed=3, moved=2, current_file="last.jpg")
    progress = servicer.GetScanProgress(photomgmt_pb2.Empty(), None)
    assert progress.running is False
    assert progress.total == 3
    assert progress.processed == 3
    assert progress.moved == 2
    assert progress.current_file == "last.jpg"


def test_refinement_rpc_streams_completion_when_empty(grpc_client):
    updates = list(grpc_client.TriggerRefinement(photomgmt_pb2.RefineRequest(max_candidates=10)))
    assert updates
    assert updates[-1].finished is True
