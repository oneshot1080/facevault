# facevault/core/event_log_repo.py
import json
from sqlalchemy.orm import Session
from facevault.db.models import EventLog
from facevault.core.event_types import validate_event_type

class EventLogRepository:
    def __init__(self, session: Session):
        self.session = session

    def add_log(self, event_type: str, actor: str, target_type: str, target_id: int, trigger_reason: dict, before_state: dict = None, after_state: dict = None, batch_id: str = None):
        validate_event_type(event_type)
        if actor not in {"system", "user"}:
            raise ValueError(f"Unsupported event actor: {actor}")
        if not isinstance(trigger_reason, dict) or not trigger_reason:
            raise ValueError("trigger_reason must be a non-empty JSON object")
        log_entry = EventLog(
            event_type=event_type,
            actor=actor,
            target_type=target_type,
            target_id=target_id,
            trigger_reason=json.dumps(trigger_reason),
            before_state=json.dumps(before_state) if before_state is not None else None,
            after_state=json.dumps(after_state) if after_state is not None else None,
            batch_id=batch_id
        )
        self.session.add(log_entry)
