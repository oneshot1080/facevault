import pytest
import grpc
import cv2
import numpy as np
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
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
    assert updates[-1].finished is True
