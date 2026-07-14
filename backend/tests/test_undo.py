import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.event_log_repo import EventLogRepository
from facevault.core.undo_service import UndoService
from facevault.db.models import AppConfig, Base, EventLog, Person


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
