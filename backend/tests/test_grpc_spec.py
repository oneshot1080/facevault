from facevault.service import photomgmt_pb2_grpc


def test_spec_rpc_surface_contains_composite_actions_and_progress():
    methods = photomgmt_pb2_grpc.PhotoManagementServicer.__dict__
    assert "AssignFaces" in methods
    assert "GetOperationProgress" in methods
    assert "PreviewCompositeAction" in methods
    assert "ApplyCompositeAction" in methods
    assert "UndoBatch" in methods
