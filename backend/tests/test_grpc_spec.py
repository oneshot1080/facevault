from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
from facevault.service import grpc_server
from threading import Event
import json


def test_spec_rpc_surface_contains_composite_actions_and_progress():
    methods = photomgmt_pb2_grpc.PhotoManagementServicer.__dict__
    assert "AssignFaces" in methods
    assert "GetOperationProgress" in methods
    assert "PreviewCompositeAction" in methods
    assert "ApplyCompositeAction" in methods
    assert "UndoBatch" in methods
    assert "Shutdown" in methods
    assert "batch_id" in photomgmt_pb2.MergeRequest.DESCRIPTOR.fields_by_name


def test_shutdown_rpc_schedules_graceful_stop_callback():
    stopped = Event()
    response = PhotoManagementServicer(shutdown_callback=stopped.set).Shutdown(
        photomgmt_pb2.Empty(), None
    )
    assert response.success is True
    assert stopped.wait(1)


def test_merge_preview_lists_each_affected_item_before_and_after(monkeypatch):
    class FakePerson:
        def __init__(self, person_id, name, status="active"):
            self.person_id = person_id
            self.display_name = name
            self.status = status

    class FakeSubcluster:
        def __init__(self, subcluster_id):
            self.subcluster_id = subcluster_id

    source = FakePerson(3, "Source")
    target = FakePerson(4, "Target")

    class Query:
        def filter_by(self, **kwargs):
            assert kwargs == {"person_id": 3}
            return self

        def order_by(self, *_args):
            return self

        def all(self):
            return [FakeSubcluster(11), FakeSubcluster(12)]

    class Session:
        def get(self, model, object_id):
            return {3: source, 4: target}.get(object_id)

        def query(self, _model):
            return Query()

        def close(self):
            pass

    monkeypatch.setattr(grpc_server, "get_session", lambda: Session())
    response = PhotoManagementServicer().PreviewCompositeAction(
        photomgmt_pb2.CompositeActionRequest(
            action_type="merge_persons", source_person_id=3, target_person_id=4
        ),
        None,
    )

    preview = json.loads(response.preview_json)
    assert response.allowed is True
    assert [item["target_id"] for item in preview["items"]] == [3, 11, 12]
    assert preview["items"][0]["before_state"]["status"] == "active"
    assert preview["items"][0]["after_state"]["status"] == "merged"
    assert preview["items"][1]["after_state"] == {"person_id": 4}
