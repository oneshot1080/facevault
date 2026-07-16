"""File-system operations: move files and undo operations."""
from __future__ import annotations

import json
import logging
import re
import shutil
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from facevault.db.models import EventLog, Face, Person, Photo, Subcluster, SubclusterMember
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


@dataclass(frozen=True)
class OrganizationResult:
    primary_destination: Optional[Path]
    copied_destinations: tuple[Path, ...]
    unknown: bool
    staged_faces: int
    error: Optional[str] = None
    operation_id: Optional[str] = None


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

    def organize_scanned_photo(
        self,
        session: Session,
        photo: Photo,
        batch_id: str | None = None,
        additional_person_ids: tuple[int, ...] = (),
        journal=None,
    ) -> OrganizationResult:
        """Move one scanned file to its canonical identity folder and copy it
        for any additional confirmed identities.

        A confirmed identity is an active person linked to an active
        subcluster containing a face from this photo.  Files without such an
        identity always go to ``Unknown``; unidentified faces remain in
        Staging through their assignment group.
        """
        face_ids = [face_id for (face_id,) in session.query(Face.face_id).filter_by(photo_id=photo.photo_id)]
        recognized_people = []
        staged_faces = 0
        if face_ids:
            recognized_people = (
                session.query(Person)
                .join(Subcluster, Subcluster.person_id == Person.person_id)
                .join(SubclusterMember, SubclusterMember.subcluster_id == Subcluster.subcluster_id)
                .filter(
                    SubclusterMember.face_id.in_(face_ids),
                    Person.status == "active",
                    Subcluster.status == "active",
                )
                .order_by(Person.person_id)
                .distinct()
                .all()
            )
            staged_faces = (
                session.query(Face.face_id)
                .join(SubclusterMember, SubclusterMember.face_id == Face.face_id)
                .join(Subcluster, Subcluster.subcluster_id == SubclusterMember.subcluster_id)
                .filter(Face.face_id.in_(face_ids), Subcluster.status == "unidentified")
                .distinct()
                .count()
            )

        # Review-only evidence (for example body-hint assignments) may add a
        # copy destination.  It never changes face recognition memberships.
        recognized_ids = {person.person_id for person in recognized_people}
        additional_people = (
            session.query(Person)
            .filter(Person.person_id.in_(additional_person_ids), Person.status == "active")
            .order_by(Person.person_id)
            .all()
            if additional_person_ids else []
        )
        recognized_people.extend(person for person in additional_people if person.person_id not in recognized_ids)

        destinations = (
            [self._person_directory(person) for person in recognized_people]
            if recognized_people
            else [self.output_dir / "Unknown"]
        )
        source = Path(photo.file_path)
        journal_operation = None
        if journal is not None:
            # Persist intent before the first move; a crash during the move is
            # therefore recoverable on the next startup.
            journal_operation = journal.prepare(source, destinations[0] / source.name)
        try:
            managed_primary = source.is_file() and bool(recognized_people) and any(
                source.parent.resolve() == destination.resolve() for destination in destinations
            )
        except OSError:
            managed_primary = False
        move_result = (
            MoveResult(True, source, source)
            if managed_primary
            else self.move_ingested_photo(session, photo, destinations[0], batch_id=batch_id)
        )
        if not move_result.moved or move_result.destination is None:
            return OrganizationResult(None, (), not recognized_people, staged_faces, move_result.error,
                                      journal_operation.operation_id if journal_operation else None)
        if journal_operation is not None:
            journal.update(journal_operation.operation_id, (), move_result.destination)

        copied_destinations: list[Path] = []
        copy_targets = zip(recognized_people, destinations)
        if not managed_primary:
            copy_targets = zip(recognized_people[1:], destinations[1:])
        for person, destination_dir in copy_targets:
            if destination_dir.resolve() == move_result.destination.parent.resolve():
                continue
            copied_path = self._copy_file(move_result.destination, destination_dir)
            if copied_path is None:
                operation_id = journal_operation.operation_id if journal_operation else None
                if journal_operation is not None:
                    journal.update(operation_id, copied_destinations, move_result.destination)
                return OrganizationResult(
                    move_result.destination,
                    tuple(copied_destinations),
                    False,
                    staged_faces,
                    self._last_move_error,
                    operation_id,
                )
            copied_destinations.append(copied_path)
            session.add(EventLog(
                event_type="photo_organized",
                actor="system",
                target_type="photo",
                target_id=photo.photo_id,
                after_state=json.dumps({
                    "file_path": str(copied_path),
                    "person_id": person.person_id,
                    "person_name": person.display_name,
                    "action": "copied",
                    "operation_id": journal_operation.operation_id if journal_operation else None,
                }),
                trigger_reason=json.dumps({"reason": "scan_organization"}),
                batch_id=batch_id,
            ))

        primary_person = recognized_people[0] if recognized_people else None
        session.add(EventLog(
            event_type="photo_organized",
            actor="system",
            target_type="photo",
            target_id=photo.photo_id,
            after_state=json.dumps({
                "file_path": str(move_result.destination),
                "person_id": primary_person.person_id if primary_person else None,
                "person_name": primary_person.display_name if primary_person else "Unknown",
                "action": "preserved" if managed_primary else "moved",
                "staged_faces": staged_faces,
                "operation_id": journal_operation.operation_id if journal_operation else None,
            }),
            trigger_reason=json.dumps({"reason": "scan_organization"}),
            batch_id=batch_id,
        ))
        operation_id = journal_operation.operation_id if journal_operation else None
        if journal_operation is not None:
            journal.update(operation_id, copied_destinations, move_result.destination)
        return OrganizationResult(
            move_result.destination,
            tuple(copied_destinations),
            not recognized_people,
            staged_faces,
            None,
            operation_id,
        )

    def _copy_file(self, source: Path, destination_dir: Path) -> Optional[Path]:
        """Copy *source* into *destination_dir*, resolving name collisions."""
        self._last_move_error = None
        try:
            destination_dir.mkdir(parents=True, exist_ok=True)
            destination = destination_dir / source.name
            counter = 1
            while destination.exists():
                destination = destination_dir / f"{source.stem}_{counter}{source.suffix}"
                counter += 1
            shutil.copy2(source, destination)
            return destination
        except Exception as exc:
            self._last_move_error = str(exc)
            logger.error("Failed to copy %s to %s: %s", source, destination_dir, exc)
            return None

    def _person_directory(self, person: Person) -> Path:
        stable = self.output_dir / f"Person_{person.person_id}"
        # Existing installations may already have display-name folders. Reuse
        # one only when the stable directory has not been created yet; never
        # move existing files as a side effect of a rename.
        if not stable.exists():
            name = re.sub(r'[<>:"/\\|?*]', "_", person.display_name or "").strip(" .")
            legacy = self.output_dir / name if name else None
            marker = legacy / ".facevault-person-id" if legacy is not None else None
            if (
                legacy is not None
                and legacy.exists()
                and legacy.is_dir()
                and marker is not None
                and marker.is_file()
            ):
                try:
                    if marker.read_text(encoding="utf-8").strip() == str(person.person_id):
                        return legacy
                except OSError:
                    pass
        self._ensure_person_marker(stable, person.person_id)
        return stable

    @staticmethod
    def _ensure_person_marker(directory: Path, person_id: int) -> None:
        """Create an ownership marker atomically for a stable allocation dir."""
        try:
            directory.mkdir(parents=True, exist_ok=True)
            marker = directory / ".facevault-person-id"
            if marker.exists():
                if marker.read_text(encoding="utf-8").strip() != str(person_id):
                    raise ValueError("person directory ownership marker mismatch")
                return
            temporary = directory / f".facevault-person-id.{os.getpid()}.tmp"
            temporary.write_text(str(person_id), encoding="utf-8")
            os.replace(temporary, marker)
        except ValueError:
            raise
        except OSError:
            logger.exception("Unable to establish ownership marker for %s", directory)
            raise RuntimeError(f"Unable to establish ownership marker for {directory}")

    def restore_organization(self, source: Path, result: OrganizationResult) -> None:
        """Best-effort filesystem rollback when the caller cannot commit."""
        for copied_path in result.copied_destinations:
            try:
                if copied_path.exists():
                    copied_path.unlink()
            except Exception:
                logger.exception("Failed to remove copied file after rollback: %s", copied_path)
        if result.primary_destination is not None and result.primary_destination.exists() and not source.exists():
            try:
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(result.primary_destination), str(source))
            except Exception:
                logger.exception("Failed to restore moved file after rollback: %s", source)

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
