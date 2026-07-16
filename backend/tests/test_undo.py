import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.event_log_repo import EventLogRepository
from facevault.core.undo_service import UndoService
from facevault.db.models import AppConfig, Base, EventLog, Person, Photo, Subcluster


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    value = Session()
    yield value
    value.close()
    engine.dispose()


def test_undo_restores_person_snapshot(session):
    person = Person(display_name="New", status="deleted")
    session.add(person)
    session.flush()
    event = EventLog(
        event_type="face_deleted",
        actor="user",
        target_type="person",
        target_id=person.person_id,
        before_state=json.dumps({"display_name": "Old", "status": "active"}),
        after_state=json.dumps({"display_name": "New", "status": "deleted"}),
        trigger_reason=json.dumps({"action": "delete"}),
    )
    session.add(event)
    session.commit()

    result = UndoService(session, EventLogRepository(session)).undo_event(event.event_id)
    session.commit()

    assert result.restored is True
    restored = session.get(Person, person.person_id)
    assert restored.display_name == "Old"
    assert restored.status == "active"
    assert session.query(EventLog).filter_by(event_type="person_merge_reverted").count() == 1


def test_undo_requires_before_state(session):
    event = EventLog(
        event_type="photo_ingested",
        actor="system",
        target_type="photo",
        target_id=1,
        trigger_reason=json.dumps({"action": "ingest"}),
    )
    session.add(event)
    session.commit()
    with pytest.raises(ValueError, match="no before_state"):
        UndoService(session, EventLogRepository(session)).undo_event(event.event_id)


def test_undo_restores_config_snapshot(session):
    session.add(AppConfig(key="review_margin", value="0.12"))
    event = EventLog(
        event_type="config_changed",
        actor="user",
        target_type="config",
        target_id=0,
        before_state=json.dumps({"review_margin": "0.08"}),
        after_state=json.dumps({"review_margin": "0.12"}),
        trigger_reason=json.dumps({"action": "config_update"}),
    )
    session.add(event)
    session.commit()
    UndoService(session, EventLogRepository(session)).undo_event(event.event_id)
    session.commit()
    assert session.get(AppConfig, "review_margin").value == "0.08"


def test_undo_restores_subcluster_person_assignment(session):
    person_a = Person(display_name="A", status="active")
    person_b = Person(display_name="B", status="active")
    session.add_all([person_a, person_b])
    session.flush()
    subcluster = Subcluster(person_id=person_b.person_id, status="active", exemplar_face_ids="[]")
    session.add(subcluster)
    session.flush()
    event = EventLog(
        event_type="person_merge_confirmed",
        actor="user",
        target_type="subcluster",
        target_id=subcluster.subcluster_id,
        before_state=json.dumps({"person_id": person_a.person_id}),
        after_state=json.dumps({"person_id": person_b.person_id}),
        trigger_reason=json.dumps({"action": "person_merge_subcluster"}),
        batch_id="batch-1",
    )
    session.add(event)
    session.commit()

    UndoService(session, EventLogRepository(session)).undo_event(event.event_id)
    session.commit()
    assert session.get(Subcluster, subcluster.subcluster_id).person_id == person_a.person_id


def test_undo_photo_detects_external_change(session, tmp_path):
    current = tmp_path / "organized.jpg"; original = tmp_path / "source.jpg"
    current.write_bytes(b"managed")
    photo = Photo(file_path=str(current), file_hash="h", status="active")
    session.add(photo); session.flush()
    event = EventLog(event_type="photo_moved", actor="system", target_type="photo", target_id=photo.photo_id,
                     before_state=json.dumps({"file_path": str(original)}),
                     after_state=json.dumps({"file_path": str(current)}), trigger_reason=json.dumps({"action":"move"}))
    session.add(event); session.commit()
    current.rename(tmp_path / "external.jpg")
    result = UndoService(session, EventLogRepository(session)).undo_event(event.event_id)
    assert result.status == "filesystem_conflict"


def test_undo_statuses_not_found_and_already_reverted(session):
    service = UndoService(session, EventLogRepository(session))
    assert service.undo_event(999).status == "not_found"
    person = Person(display_name="N", status="deleted"); session.add(person); session.flush()
    event = EventLog(event_type="face_deleted", actor="user", target_type="person", target_id=person.person_id,
                     before_state=json.dumps({"status":"active"}), trigger_reason=json.dumps({"action":"delete"}))
    session.add(event); session.commit()
    assert service.undo_event(event.event_id).status == "success"
    assert service.undo_event(event.event_id).status == "already_reverted"
