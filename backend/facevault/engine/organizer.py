"""File-system operations: move files and undo operations."""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from facevault.db.models import OperationHistory, Photo

logger = logging.getLogger(__name__)


class FileOrganizer:
    """Moves photos to their destination directories and records history."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir

    # ------------------------------------------------------------------
    # Core move
    # ------------------------------------------------------------------

    def move_file(
        self,
        src: Path,
        dest_dir: Path,
    ) -> Optional[Path]:
        """Move *src* into *dest_dir*, handle filename collisions."""
        if not src.exists():
            logger.warning("move_file: source does not exist: %s", src)
            return None

        dest_dir.mkdir(parents=True, exist_ok=True)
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
            logger.error("Failed to move %s → %s: %s", src, dest, exc)
            return None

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
        """Move file, update Photo row, add OperationHistory."""
        original_path = photo.current_path or photo.original_path
        dest = self.move_file(Path(original_path), dest_dir)
        if dest is None:
            return None

        # Update photo row
        photo.current_path  = str(dest)
        photo.processed_at  = datetime.utcnow()

        # Record history
        details = json.dumps({
            "photo_id":       photo.id,
            "original_path":  original_path,
            "dest_path":      str(dest),
        })
        session.add(OperationHistory(
            op_type="move_photo",
            details=details,
        ))
        session.flush()

        # Prune old history
        self._prune_history(session, max_history)
        return dest

    # ------------------------------------------------------------------
    # Undo
    # ------------------------------------------------------------------

    def undo_operation(
        self,
        session: Session,
        operation_id: int,
    ) -> bool:
        """Attempt to reverse a recorded operation. Returns True on success."""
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
