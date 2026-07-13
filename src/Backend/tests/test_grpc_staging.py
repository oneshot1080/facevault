import pytest
import grpc
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
from facevault.db.database import init_db
from facevault.db.models import Base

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
