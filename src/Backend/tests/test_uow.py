# tests/test_uow.py
import pytest
import json
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, EventLog
from facevault.core.uow import UnitOfWork
from facevault.core.event_log_repo import EventLogRepository

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_uow_commits_and_logs(session_factory):
    uow = UnitOfWork(session_factory)
    
    with uow:
        uow.event_log.add_log(
            event_type="test_event",
            actor="system",
            target_type="face",
            target_id=1,
            trigger_reason={"reason": "test"}
        )
        uow.commit()
    
    # Verify commit
    session = session_factory()
    logs = session.query(EventLog).all()
    assert len(logs) == 1
    assert logs[0].event_type == "test_event"
    assert json.loads(logs[0].trigger_reason) == {"reason": "test"}
    session.close()
