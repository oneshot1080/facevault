# tests/test_grpc_persons.py
import pytest
import grpc
import json
from pathlib import Path
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer, _cleanup_copied_sample
from facevault.engine.face_engine import FaceResult
from facevault.db.database import init_db
from facevault.db.models import Base, Person, Subcluster, EventLog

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

def test_person_management_grpc(grpc_client):
    from facevault.db.database import get_session
    
    # 1. Setup Person and Subcluster
    session = get_session()
    p1 = Person(person_id=1, display_name="Old Name", status="active")
    p2 = Person(person_id=2, display_name="Person B", status="active")
    sub1 = Subcluster(subcluster_id=10, person_id=1, status="active", exemplar_face_ids="[]")
    session.add_all([p1, p2, sub1])
    session.commit()
    session.close()

    threshold = grpc_client.UpdatePersonThreshold(photomgmt_pb2.UpdateThresholdRequest(person_id=1, threshold=0.36))
    assert threshold.success is True

    # Rename Person
    resp = grpc_client.RenamePerson(photomgmt_pb2.RenameRequest(person_id=1, new_name="New Name"))
    assert resp.success is True

    # Check database rename
    session = get_session()
    assert session.get(Person, 1).display_name == "New Name"
    session.close()

    # Merge Person 1 into Person 2
    resp_merge = grpc_client.MergePersons(photomgmt_pb2.MergeRequest(source_person_id=1, target_person_id=2, batch_id="merge-batch"))
    assert resp_merge.success is True

    # Check subcluster transferred and source person status updated
    session = get_session()
    assert session.get(Subcluster, 10).person_id == 2
    assert session.get(Person, 1).status == "merged"
    session.close()

    # Query event logs stream
    logs = list(grpc_client.GetEventLog(photomgmt_pb2.GetLogRequest(limit=10, offset=0, filter_actor="all")))
    assert len(logs) >= 2 # Rename + Merge events
    assert any(log.event_type == "user_correction" and "threshold" in log.trigger_reason for log in logs)
    assert any(log.event_type == "person_merge_confirmed" and log.batch_id == "merge-batch" for log in logs)
    assert any(log.target_type == "subcluster" and log.batch_id == "merge-batch" for log in logs)

    undone = grpc_client.UndoBatch(photomgmt_pb2.UndoBatchRequest(batch_id="merge-batch"))
    assert undone.success is True
    session = get_session()
    assert session.get(Subcluster, 10).person_id == 1
    assert session.get(Person, 1).status == "active"
    session.close()


def test_config_update_is_event_logged(grpc_client):
    response = grpc_client.UpdateConfig(photomgmt_pb2.ConfigUpdateRequest(
        settings={"review_margin": "0.08"}
    ))
    assert response.settings["review_margin"] == "0.08"
    logs = list(grpc_client.GetEventLog(photomgmt_pb2.GetLogRequest(limit=20, offset=0, filter_actor="all")))
    assert any(log.event_type == "config_changed" for log in logs)


def test_refinement_rpc_streams_completion_when_empty(grpc_client):
    updates = list(grpc_client.TriggerRefinement(photomgmt_pb2.RefineRequest(max_candidates=10)))
    assert updates
    assert updates[-1].finished is True


def test_person_name_validation_rejects_empty_and_sanitized_collision(grpc_client):
    from facevault.db.database import get_session
    session = get_session()
    session.add(Person(person_id=11, display_name="A/B", status="active"))
    session.commit()
    session.close()

    empty = grpc_client.CreatePerson(photomgmt_pb2.CreatePersonRequest(name="   "))
    assert not empty.success
    collision = grpc_client.CreatePerson(photomgmt_pb2.CreatePersonRequest(name="A\\B"))
    assert not collision.success


def test_create_person_rejects_missing_sample_path(grpc_client):
    response = grpc_client.CreatePerson(photomgmt_pb2.CreatePersonRequest(
        name="Missing Sample", sample_path="C:\\does-not-exist\\photo.jpg"
    ))
    assert not response.success
    assert "does not exist" in response.message


def test_failed_sample_cleanup_removes_copy_and_empty_directory(tmp_path):
    copied = tmp_path / "samples" / "9" / "sample.jpg"
    copied.parent.mkdir(parents=True)
    copied.write_bytes(b"sample")
    # Both inference and transaction failure paths use the same cleanup hook.
    _cleanup_copied_sample(copied)
    assert not copied.exists()
    assert not copied.parent.exists()


def test_add_sample_inference_failure_cleans_copied_file(grpc_client, tmp_path, monkeypatch):
    from facevault.db.database import get_session
    session = get_session(); session.add(Person(person_id=77, display_name="Inference", status="active")); session.commit(); session.close()
    source = tmp_path / "source.jpg"; source.write_bytes(b"image")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    class Engine:
        def analyze_image(self, path): return FaceResult(has_face=False, error="forced failure")
    monkeypatch.setattr(PhotoManagementServicer, "_get_engines", lambda self, *args: (Engine(), None))
    response = grpc_client.AddSample(photomgmt_pb2.AddSampleRequest(person_id=77, sample_path=str(source)))
    assert not response.success
    assert not (tmp_path / "home" / ".facevault" / "samples" / "77").exists()


def test_create_person_inference_exception_cleans_copied_file(grpc_client, tmp_path, monkeypatch):
    source = tmp_path / "source.jpg"; source.write_bytes(b"image")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    class Engine:
        def analyze_image(self, path): raise RuntimeError("forced inference failure")
    monkeypatch.setattr(PhotoManagementServicer, "_get_engines", lambda self, *args: (Engine(), None))
    response = grpc_client.CreatePerson(photomgmt_pb2.CreatePersonRequest(name="Cleanup", sample_path=str(source)))
    assert not response.success
    assert not (tmp_path / "home" / ".facevault" / "samples").exists()
