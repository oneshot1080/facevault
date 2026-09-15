"""Data-driven rollback service backed by event_log before_state snapshots."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from dataclasses import dataclass

from sqlalchemy.orm import Session

from facevault.db.models import AppConfig, EventLog, Person, Photo, Subcluster
from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import to_extended_path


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
        elif event.target_type == "photo":
            photo = self.session.get(Photo, event.target_id)
            if photo is None:
                raise FileNotFoundError(f"Photo not found: {event.target_id}")
            after = json.loads(event.after_state or "{}")
            current = Path(photo.file_path)
            expected = Path(after.get("file_path", ""))
            original = Path(before.get("file_path", ""))
            if not expected or not original or current != expected or not to_extended_path(expected).is_file():
                raise FileNotFoundError(f"Filesystem changed for photo {event.target_id}; expected {expected}")
            if photo.file_hash and sha256_file(expected) != photo.file_hash:
                raise FileNotFoundError(f"Filesystem content changed for photo {event.target_id}")
            if to_extended_path(original).exists():
                raise FileNotFoundError(f"Undo destination already exists: {original}")
            to_extended_path(original.parent).mkdir(parents=True, exist_ok=True)
            shutil.move(str(to_extended_path(expected)), str(to_extended_path(original)))
            photo.file_path = str(original)
        elif event.target_type == "config":
            for key, value in before.items():
                setting = self.session.get(AppConfig, key)
                if setting is None:
                    self.session.add(AppConfig(key=key, value=str(value)))
                else:
                    setting.value = str(value)
        else:
            raise ValueError(f"Unsupported undo target: {event.target_type}")
