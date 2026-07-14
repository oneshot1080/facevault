import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.event_log_repo import EventLogRepository
from facevault.db.models import Base, EventLog


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    value = Session()
    yield value
    value.close()
    engine.dispose()


def test_event_log_requires_supported_type_actor_and_reason(session):
    repo = EventLogRepository(session)
    with pytest.raises(ValueError):
        repo.add_log("not_a_business_event", "system", "face", 1, {"x": 1})
    with pytest.raises(ValueError):
        repo.add_log("auto_assign_face", "robot", "face", 1, {"x": 1})
    with pytest.raises(ValueError):
        repo.add_log("auto_assign_face", "system", "face", 1, {})


def test_empty_before_and_after_states_are_preserved(session):
    repo = EventLogRepository(session)
    repo.add_log(
        "config_changed", "user", "photo", 0, {"key": "k"}, {}, {}
    )
    session.commit()
    event = session.query(EventLog).one()
    assert json.loads(event.before_state) == {}
    assert json.loads(event.after_state) == {}
