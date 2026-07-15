"""File-system operations: move files and undo operations."""
from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from facevault.db.models import EventLog, Photo
try:  # Legacy undo support; current schema has no OperationHistory table.
    from facevault.db.models import OperationHistory
except ImportError:  # pragma: no cover - retained only for old databases
    OperationHistory = None

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MoveResult:
    moved: bool
    source: Path
    destination: Optional[Path]
    error: Optional[str] = None


class FileOrganizer:
    """Moves photos to their destination directories and records history."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self._last_move_error: Optional[str] = None

    # ------------------------------------------------------------------
    # Core move
    # ------------------------------------------------------------------

    def move_file(
        self,
        src: Path,
        dest_dir: Path,
    ) -> Optional[Path]:
        """Move *src* into *dest_dir*, handle filename collisions."""
        self._last_move_error = None
        if not src.exists():
            logger.warning("move_file: source does not exist: %s", src)
            self._last_move_error = "source_missing"
            return None

        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self._last_move_error = str(exc)
            logger.error("Failed to create destination %s: %s", dest_dir, exc)
            return None
        dest = dest_dir / src.name

        # Resolve collision
        if dest.exists() and dest.resolve() != src.resolve():
            stem, suffix = src.stem, src.suffix
            counter = 1
            while dest.exists():
                dest = dest_dir / f"{stem}_{counter}{suffix}"
                counter += 1

        try:
            shutil.move(str(src), str(dest))
            logger.debug("Moved %s → %s", src, dest)
            return dest
        except Exception as exc:
            self._last_move_error = str(exc)
            logger.error("Failed to move %s → %s: %s", src, dest, exc)
            return None

    def move_ingested_photo(
        self,
        session: Session,
        photo: Photo,
        destination_dir: Path,
        batch_id: str | None = None,
    ) -> MoveResult:
        """Move an ingested photo, update its path, and append an audit event.

        The caller owns the transaction boundary; this method intentionally does
        not commit.  Any filesystem or database preparation failure leaves the
        source path and ``Photo.file_path`` untouched.
        """
        source = Path(photo.file_path)
        destination: Optional[Path] = None
        try:
            destination = self.move_file(source, destination_dir)
            if destination is None:
                return MoveResult(False, source, None, self._last_move_error)

            old_path = photo.file_path
            photo.file_path = str(destination)
            session.add(EventLog(
                event_type="photo_moved",
                actor="system",
                target_type="photo",
                target_id=photo.photo_id,
                before_state=json.dumps({"file_path": old_path}),
                after_state=json.dumps({"file_path": str(destination)}),
                trigger_reason=json.dumps({"reason": "scan_move"}),
                batch_id=batch_id,
            ))
            return MoveResult(True, source, destination)
        except Exception as exc:
            # Best-effort rollback of a move if preparing the DB change failed.
            if destination is not None and destination.exists() and not source.exists():
                try:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(destination), str(source))
                except Exception:
                    logger.exception("Failed to restore source after move error")
            photo.file_path = str(source)
            session.rollback()
            return MoveResult(False, source, None, str(exc))

    # ------------------------------------------------------------------
    # DB-aware move with history
    # ------------------------------------------------------------------

    def record_move(
        self,
        session: Session,
        photo: Photo,
        dest_dir: Path,
        max_history: int = 50,
    ) -> Optional[Path]:
        """Backward-compatible wrapper around :meth:`move_ingested_photo`."""
        result = self.move_ingested_photo(session, photo, dest_dir)
        return result.destination if result.moved else None

    # ------------------------------------------------------------------
    # Undo
    # ------------------------------------------------------------------

    def undo_operation(
        self,
        session: Session,
        operation_id: int,
    ) -> bool:
        """Attempt to reverse a recorded operation. Returns True on success."""
        if OperationHistory is None:
            logger.warning("undo is unavailable in the current schema")
            return False
        op = session.get(OperationHistory, operation_id)
        if op is None:
            logger.warning("undo: operation %d not found", operation_id)
            return False
        if op.reverted:
            logger.warning("undo: operation %d already reverted", operation_id)
            return False

        try:
            details = json.loads(op.details)

            if op.op_type == "move_photo":
                dest_path     = Path(details["dest_path"])
                original_path = Path(details["original_path"])
                if not dest_path.exists():
                    logger.error("undo: file no longer at %s", dest_path)
                    return False
                original_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dest_path), str(original_path))

                # Update Photo row
                photo = session.get(Photo, details.get("photo_id"))
                if photo:
                    photo.current_path = str(original_path)
                    photo.status       = "reverted"

            elif op.op_type == "rename_person":
                from facevault.db.models import Person
                person = session.get(Person, details.get("person_id"))
                if person:
                    # Rename folder back
                    old_dir = self.output_dir / details["new_name"]
                    new_dir = self.output_dir / details["old_name"]
                    if old_dir.exists():
                        old_dir.rename(new_dir)
                    person.name = details["old_name"]

            op.reverted = True
            session.commit()
            return True

        except Exception as exc:
            logger.error("undo error for op %d: %s", operation_id, exc)
            session.rollback()
            return False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _prune_history(session: Session, max_history: int) -> None:
        """Delete oldest unrevert history rows beyond limit."""
        from sqlalchemy import select, func

        total = session.execute(
            select(func.count()).select_from(OperationHistory)
        ).scalar_one()

        if total > max_history:
            excess = total - max_history
            oldest = (
                session.execute(
                    select(OperationHistory)
                    .where(OperationHistory.reverted == False)  # noqa: E712
                    .order_by(OperationHistory.created_at)
                    .limit(excess)
                )
                .scalars()
                .all()
            )
            for row in oldest:
                session.delete(row)
