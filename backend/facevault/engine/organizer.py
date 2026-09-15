"""File-system operations: move files and undo operations."""
from __future__ import annotations

import json
import logging
import shutil
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import is_forbidden_path, to_extended_path
from facevault.db.models import EventLog, Photo, PhotoLocation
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
        if not to_extended_path(src).exists():
            logger.warning("move_file: source does not exist: %s", src)
            self._last_move_error = "source_missing"
            return None

        try:
            to_extended_path(dest_dir).mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self._last_move_error = str(exc)
            logger.error("Failed to create destination %s: %s", dest_dir, exc)
            return None
        dest = dest_dir / src.name

        # Resolve collision
        if to_extended_path(dest).exists() and dest.resolve() != src.resolve():
            stem, suffix = src.stem, src.suffix
            counter = 1
            while to_extended_path(dest).exists():
                dest = dest_dir / f"{stem}_{counter}{suffix}"
                counter += 1

        try:
            shutil.move(str(to_extended_path(src)), str(to_extended_path(dest)))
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
            if destination is not None and to_extended_path(destination).exists() and not to_extended_path(source).exists():
                try:
                    to_extended_path(source.parent).mkdir(parents=True, exist_ok=True)
                    shutil.move(str(to_extended_path(destination)), str(to_extended_path(source)))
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
        desired_locations=(),
    ) -> OrganizationResult:
        """Execute explicit locations without deciding identity destinations."""
        locations = tuple(desired_locations)
        if not locations:
            return OrganizationResult(None, (), False, 0, "desired_locations_required")
        if journal is None:
            return OrganizationResult(None, (), False, 0, "journal_required")
        source = Path(photo.file_path)
        existing_rows = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all()
        if any(is_forbidden_path(path, self.output_dir) for path in (
            source,
            *(location.directory for location in locations),
            *(Path(row.path) for row in existing_rows),
        )):
            return OrganizationResult(None, (), False, 0, "forbidden_path")
        if not to_extended_path(source).is_file():
            return OrganizationResult(None, (), False, 0, "source_missing")
        try:
            physical_hash = sha256_file(source)
        except OSError as exc:
            return OrganizationResult(None, (), False, 0, str(exc))

        canonical_location = next((location for location in locations if location.role == "canonical"), locations[0])
        for location in locations:
            row = next((row for row in existing_rows if row.person_id == location.person_id), None)
            candidate = Path(row.path) if row is not None else source
            if self._path_parent_is(candidate, location.directory) and self._same_hash(candidate, physical_hash):
                canonical_location = location
                break

        ordered_locations = (canonical_location, *(location for location in locations if location is not canonical_location))
        planned: list[tuple[object, Path]] = []
        try:
            for location in ordered_locations:
                row = next((row for row in existing_rows if row.person_id == location.person_id), None)
                existing = Path(row.path) if row is not None else None
                planned.append((location, self._destination_path(
                    source.name, location.directory, physical_hash, existing
                )))
        except ValueError as exc:
            return OrganizationResult(None, (), False, 0, str(exc))
        desired_paths = [path for _location, path in planned]
        desired_keys = {self._path_key(path) for path in desired_paths}
        obsolete = [Path(row.path) for row in existing_rows if self._path_key(row.path) not in desired_keys]
        if self._path_key(source) not in desired_keys and self._same_hash(desired_paths[0], physical_hash):
            obsolete.append(source)
        journal_operation = journal.prepare(
            source,
            desired_paths[0],
            (),
            obsolete_locations=obsolete,
            desired_destinations=desired_paths,
            content_hash=physical_hash,
        ) if journal is not None else None
        operation_id = journal_operation.operation_id if journal_operation else None

        if self._same_hash(desired_paths[0], physical_hash):
            primary = desired_paths[0]
            photo.file_path = str(primary)
        else:
            move_result = self.move_ingested_photo(session, photo, canonical_location.directory, batch_id=batch_id)
            if not move_result.moved or move_result.destination is None:
                return OrganizationResult(None, (), False, 0, move_result.error, operation_id)
            primary = move_result.destination
            desired_paths[0] = primary
            if journal_operation is not None:
                journal.update(operation_id, (), primary, desired_destinations=desired_paths)

        copied_destinations: list[Path] = []
        created_copies: list[Path] = []
        for index, (location, planned_path) in enumerate(planned[1:], start=1):
            if self._same_hash(planned_path, physical_hash):
                copied_path = planned_path
            else:
                try:
                    copy_destination = self._destination_path(
                        primary.name, location.directory, physical_hash
                    )
                except ValueError as exc:
                    return OrganizationResult(primary, tuple(copied_destinations), False, 0,
                                              str(exc), operation_id)
                if self._same_hash(copy_destination, physical_hash):
                    copied_path = copy_destination
                    desired_paths[index] = copied_path
                    copied_destinations.append(copied_path)
                    continue
                desired_paths[index] = copy_destination
                if journal_operation is not None:
                    journal.update(
                        operation_id,
                        (*created_copies, copy_destination),
                        primary,
                        desired_destinations=desired_paths,
                    )
                copied_path = self._copy_file(primary, location.directory, copy_destination)
                if copied_path is None:
                    return OrganizationResult(primary, tuple(copied_destinations), False, 0,
                                              self._last_move_error, operation_id)
                created_copies.append(copied_path)
            desired_paths[index] = copied_path
            copied_destinations.append(copied_path)

        self._reconcile_location_rows(
            session,
            photo,
            tuple((location, desired_paths[index]) for index, (location, _path) in enumerate(planned)),
            primary,
            operation_id,
            batch_id,
        )
        session.add(EventLog(
            event_type="photo_organized",
            actor="system",
            target_type="photo",
            target_id=photo.photo_id,
            after_state=json.dumps({
                "file_path": str(primary),
                "person_id": canonical_location.person_id,
                "action": "allocated",
                "operation_id": operation_id,
            }),
            trigger_reason=json.dumps({"reason": "scan_organization"}),
            batch_id=batch_id,
        ))
        if journal_operation is not None:
            journal.update(
                operation_id, created_copies, primary, desired_destinations=desired_paths
            )
        return OrganizationResult(
            primary,
            tuple(copied_destinations),
            canonical_location.person_id is None,
            0,
            None,
            operation_id,
        )

    def _copy_file(self, source: Path, destination_dir: Path,
                   exact_destination: Path | None = None) -> Optional[Path]:
        """Copy *source* into *destination_dir*, resolving name collisions."""
        self._last_move_error = None
        try:
            self._ensure_allowed(source)
            self._ensure_allowed(destination_dir)
            to_extended_path(destination_dir).mkdir(parents=True, exist_ok=True)
            destination = exact_destination or destination_dir / source.name
            self._ensure_allowed(destination)
            if exact_destination is not None:
                if to_extended_path(destination).exists():
                    self._last_move_error = "destination_exists"
                    return None
                shutil.copy2(str(to_extended_path(source)), str(to_extended_path(destination)))
                return destination
            counter = 1
            while to_extended_path(destination).exists():
                if self._same_hash(destination, sha256_file(source)):
                    return destination
                destination = destination_dir / f"{source.stem}_{counter}{source.suffix}"
                self._ensure_allowed(destination)
                counter += 1
            shutil.copy2(str(to_extended_path(source)), str(to_extended_path(destination)))
            return destination
        except Exception as exc:
            self._last_move_error = str(exc)
            logger.error("Failed to copy %s to %s: %s", source, destination_dir, exc)
            return None

    @staticmethod
    def _path_key(path: str | Path) -> str:
        return os.path.normcase(os.path.abspath(path))

    @classmethod
    def _path_parent_is(cls, path: Path, directory: Path) -> bool:
        return cls._path_key(path.parent) == cls._path_key(directory)

    def _same_hash(self, path: Path, content_hash: str) -> bool:
        self._ensure_allowed(path)
        try:
            return to_extended_path(path).is_file() and sha256_file(path) == content_hash
        except OSError:
            return False

    def _ensure_allowed(self, path: Path) -> None:
        if is_forbidden_path(path, self.output_dir):
            raise ValueError("forbidden_path")

    def _destination_path(self, filename: str, directory: Path, content_hash: str,
                          existing: Path | None = None) -> Path:
        self._ensure_allowed(directory)
        if existing is not None and self._path_parent_is(existing, directory) and self._same_hash(existing, content_hash):
            return existing
        source_name = Path(filename)
        destination = directory / source_name.name
        counter = 1
        self._ensure_allowed(destination)
        while to_extended_path(destination).exists() and not self._same_hash(destination, content_hash):
            destination = directory / f"{source_name.stem}_{counter}{source_name.suffix}"
            self._ensure_allowed(destination)
            counter += 1
        return destination

    def _reconcile_location_rows(self, session: Session, photo: Photo, planned, primary: Path,
                                 operation_id: str | None, batch_id: str | None) -> None:
        rows = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all()
        used = set()
        for location, path in planned:
            role = "canonical" if self._path_key(path) == self._path_key(primary) else "person_copy"
            row = next((row for row in rows if self._path_key(row.path) == self._path_key(path)), None)
            if row is None and location.person_id is not None:
                row = next((row for row in rows if row.person_id == location.person_id and id(row) not in used), None)
            old = (
                (Path(row.path), row.role, row.person_id, row.content_hash)
                if row is not None else None
            )
            if row is None:
                row = PhotoLocation(photo_id=photo.photo_id)
                session.add(row)
                rows.append(row)
            changed = old is None or (
                self._path_key(old[0]) != self._path_key(path)
                or old[1:] != (role, location.person_id, photo.file_hash)
            )
            if changed:
                if old is not None:
                    self._add_location_event(
                        session, "photo_location_removed", photo, old[0], old[1], old[2],
                        operation_id, batch_id, before=True, content_hash=old[3]
                    )
                self._add_location_event(session, "photo_location_created", photo, path, role,
                                         location.person_id, operation_id, batch_id)
            row.path, row.role, row.person_id, row.content_hash = str(path), role, location.person_id, photo.file_hash
            used.add(id(row))
        for row in rows:
            if id(row) in used:
                continue
            self._add_location_event(session, "photo_location_removed", photo, Path(row.path),
                                     row.role, row.person_id, operation_id, batch_id, before=True,
                                     content_hash=row.content_hash)
            session.delete(row)
        photo.file_path = str(primary)

    @staticmethod
    def _add_location_event(session: Session, event_type: str, photo: Photo, path: Path,
                            role: str, person_id: int | None, operation_id: str | None,
                            batch_id: str | None, before: bool = False,
                            content_hash: str | None = None) -> None:
        payload = json.dumps({
            "photo_id": photo.photo_id,
            "path": str(path),
            "role": role,
            "person_id": person_id,
            "content_hash": photo.file_hash if content_hash is None else content_hash,
            "operation_id": operation_id,
            "batch_id": batch_id,
        })
        session.add(EventLog(
            event_type=event_type,
            actor="system",
            target_type="photo",
            target_id=photo.photo_id,
            before_state=payload if before else None,
            after_state=None if before else payload,
            trigger_reason=json.dumps({"reason": "location_reconciliation"}),
            batch_id=batch_id,
        ))

    def restore_organization(self, source: Path, result: OrganizationResult) -> None:
        """Best-effort filesystem rollback when the caller cannot commit."""
        for copied_path in result.copied_destinations:
            try:
                if to_extended_path(copied_path).exists():
                    to_extended_path(copied_path).unlink()
            except Exception:
                logger.exception("Failed to remove copied file after rollback: %s", copied_path)
        if result.primary_destination is not None and to_extended_path(result.primary_destination).exists() and not to_extended_path(source).exists():
            try:
                to_extended_path(source.parent).mkdir(parents=True, exist_ok=True)
                shutil.move(str(to_extended_path(result.primary_destination)), str(to_extended_path(source)))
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
                if not to_extended_path(dest_path).exists():
                    logger.error("undo: file no longer at %s", dest_path)
                    return False
                to_extended_path(original_path.parent).mkdir(parents=True, exist_ok=True)
                shutil.move(str(to_extended_path(dest_path)), str(to_extended_path(original_path)))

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
