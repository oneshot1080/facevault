"""Data-driven rollback service backed by event_log before_state snapshots."""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from facevault.db.models import AppConfig, EventLog, Person, Subcluster


@dataclass(frozen=True)
class UndoResult:
    event_id: int
    batch_id: str | None
    restored: bool
    status: str = "success"
    message: str = ""


class UndoService:
    def __init__(self, session: Session, event_log):
        self.session = session
        self.event_log = event_log

    def undo_event(self, event_id: int) -> UndoResult:
        event = self.session.get(EventLog, event_id)
        if event is None:
            return UndoResult(event_id, None, False, "not_found", f"Event log entry not found: {event_id}")
        already = self.session.query(EventLog).filter(
            EventLog.event_type == "person_merge_reverted",
            EventLog.trigger_reason.contains(f'"event_id": {event_id}'),
        ).first()
        if already:
            return UndoResult(event_id, event.batch_id, False, "already_reverted", f"Event {event_id} was already reverted")
        if event.before_state is None:
            raise ValueError(f"Event {event_id} has no before_state")

        before = json.loads(event.before_state)
        try:
            self._restore(event, before)
        except FileNotFoundError as exc:
            return UndoResult(event_id, event.batch_id, False, "filesystem_conflict", str(exc))
        self.event_log.add_log(
            event_type="person_merge_reverted",
            actor="user",
            target_type="event_log",
            target_id=event_id,
            before_state={"event_id": event_id, "status": "applied"},
            after_state={"event_id": event_id, "status": "rolled_back"},
            trigger_reason={"action": "undo", "event_id": event_id},
            batch_id=event.batch_id,
        )
        return UndoResult(event_id, event.batch_id, True, "success", f"Event {event_id} reverted")

    def undo_batch(self, batch_id: str) -> list[UndoResult]:
        events = (
            self.session.query(EventLog)
            .filter(EventLog.batch_id == batch_id, EventLog.before_state.is_not(None))
            .order_by(EventLog.event_id.desc())
            .all()
        )
        if not events:
            return [UndoResult(0, batch_id, False, "not_found", f"No reversible events found for batch: {batch_id}")]
        return [self.undo_event(event.event_id) for event in events]

    def _restore(self, event: EventLog, before: dict) -> None:
        if event.target_type == "person":
            person = self.session.get(Person, event.target_id)
            if person is None:
                raise ValueError(f"Person not found: {event.target_id}")
            for field in ("display_name", "status", "primary_subcluster_id", "custom_threshold", "dynamic_threshold"):
                if field in before:
                    setattr(person, field, before[field])
            for subcluster_id, person_id in before.get("subcluster_person_ids", {}).items():
                subcluster = self.session.get(Subcluster, int(subcluster_id))
                if subcluster is not None:
                    subcluster.person_id = person_id
        elif event.target_type == "subcluster":
            subcluster = self.session.get(Subcluster, event.target_id)
            if subcluster is None:
                raise ValueError(f"Subcluster not found: {event.target_id}")
            if "person_id" in before:
                subcluster.person_id = before["person_id"]
        elif event.target_type == "event_log":
            return
        elif event.target_type == "config":
            for key, value in before.items():
                setting = self.session.get(AppConfig, key)
                if setting is None:
                    self.session.add(AppConfig(key=key, value=str(value)))
                else:
                    setting.value = str(value)
        else:
            raise ValueError(f"Unsupported undo target: {event.target_type}")
