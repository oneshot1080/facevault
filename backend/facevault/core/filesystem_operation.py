"""Transactional filesystem operation tracking for allocation.

The database transaction and filesystem cannot share a transaction manager.  This
small journal keeps enough information to undo an allocation when the database
commit fails, while remaining deliberately independent of ORM models.
"""
from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import is_forbidden_path, to_extended_path


@dataclass
class FilesystemOperation:
    operation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    source: Path | None = None
    primary_destination: Path | None = None
    copied_destinations: list[Path] = field(default_factory=list)
    obsolete_locations: list[Path] = field(default_factory=list)
    desired_destinations: list[Path] = field(default_factory=list)
    content_hash: str | None = None
    completed: bool = False
    operation_type: str = "allocation"
    intermediate_path: Path | None = None


class FilesystemOperationJournal:
    """Track and undo a set of move/copy operations."""

    def __init__(self, journal_path: Path | None = None) -> None:
        self.operations: list[FilesystemOperation] = []
        self.journal_path = Path(journal_path) if journal_path else None

    def _persist(self) -> None:
        if self.journal_path is None:
            return
        if not self.operations:
            try:
                self.journal_path.unlink()
            except FileNotFoundError:
                pass
            return
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.journal_path.with_suffix(self.journal_path.suffix + ".tmp")
        temporary.write_text(self.export(), encoding="utf-8")
        temporary.replace(self.journal_path)

    def record(self, source: Path | None, primary_destination: Path | None,
               copied_destinations=(), *, obsolete_locations=(), desired_destinations=(),
               content_hash: str | None = None, operation_type: str = "allocation",
               intermediate_path: Path | None = None) -> FilesystemOperation:
        operation = FilesystemOperation(
            source=Path(source) if source is not None else None,
            primary_destination=Path(primary_destination) if primary_destination is not None else None,
            copied_destinations=[Path(path) for path in copied_destinations],
            obsolete_locations=[Path(path) for path in obsolete_locations],
            desired_destinations=[Path(path) for path in desired_destinations],
            content_hash=content_hash,
            operation_type=operation_type,
            intermediate_path=Path(intermediate_path) if intermediate_path is not None else None,
        )
        self.operations.append(operation)
        self._persist()
        return operation

    def prepare(self, source: Path, primary_destination: Path, copied_destinations=(), *,
                obsolete_locations=(), desired_destinations=(),
                content_hash: str | None = None) -> FilesystemOperation:
        """Durably record intended destinations before touching the filesystem."""
        return self.record(
            source,
            primary_destination,
            copied_destinations,
            obsolete_locations=obsolete_locations,
            desired_destinations=desired_destinations,
            content_hash=content_hash,
        )

    def update(self, operation_id: str, copied_destinations=(), primary_destination: Path | None = None,
               *, desired_destinations=None) -> None:
        for operation in self.operations:
            if operation.operation_id == operation_id:
                operation.copied_destinations = [Path(path) for path in copied_destinations]
                if primary_destination is not None:
                    operation.primary_destination = Path(primary_destination)
                if desired_destinations is not None:
                    operation.desired_destinations = [Path(path) for path in desired_destinations]
                self._persist()
                return

    def mark_complete(self, operation_ids=None) -> None:
        self.complete(operation_ids)

    def complete(self, operation_ids=None, *, persist: bool = True) -> None:
        """Remove committed obsolete copies, then retire completed intents."""
        wanted = set(operation_ids or (operation.operation_id for operation in self.operations))
        self.operations = [
            operation for operation in self.operations
            if operation.operation_id not in wanted or not self._remove_obsolete(operation)
        ]
        if persist:
            self._persist()

    def _remove_obsolete(self, operation: FilesystemOperation) -> bool:
        if not operation.obsolete_locations:
            return True
        output_dir = self.journal_path.parent if self.journal_path else None
        try:
            if output_dir is not None and any(
                is_forbidden_path(path, output_dir)
                for path in (*operation.desired_destinations, *operation.obsolete_locations)
            ):
                return False
            if not operation.content_hash or not operation.desired_destinations or not all(
                path.is_file() and sha256_file(path) == operation.content_hash
                for path in operation.desired_destinations
            ):
                return False
            desired = {str(path.absolute()).casefold() for path in operation.desired_destinations}
            for path in operation.obsolete_locations:
                if str(path.absolute()).casefold() in desired:
                    continue
                if path.is_file() and sha256_file(path) == operation.content_hash:
                    path.unlink()
            return True
        except OSError:
            return False


    def rollback(self, *, persist: bool = True) -> None:
        unresolved = []
        for operation in reversed(self.operations):
            if self._has_forbidden_path(operation):
                unresolved.append(operation)
                continue
            if getattr(operation, "operation_type", "allocation") == "directory_rename":
                old_dir = operation.source
                new_dir = operation.primary_destination
                inter = getattr(operation, "intermediate_path", None)
                failed_rename = False
                try:
                    if inter is not None and inter.exists():
                        if old_dir is not None and old_dir.exists():
                            failed_rename = True
                        elif old_dir is not None:
                            inter.rename(old_dir)
                    elif new_dir is not None and new_dir.exists():
                        if inter is not None:
                            new_dir.rename(inter)
                            inter.rename(old_dir)
                        elif old_dir is not None and not old_dir.exists():
                            new_dir.rename(old_dir)
                except OSError:
                    failed_rename = True
                if failed_rename:
                    unresolved.append(operation)
                continue
            failed_copy = False
            for copied in reversed(operation.copied_destinations):
                try:
                    if to_extended_path(copied).is_file():
                        if not operation.content_hash or sha256_file(copied) != operation.content_hash:
                            failed_copy = True
                        else:
                            to_extended_path(copied).unlink()
                except OSError:
                    failed_copy = True
            source = operation.source
            destination = operation.primary_destination
            if source is None or destination is None or to_extended_path(source).exists() or not to_extended_path(destination).exists():
                if failed_copy:
                    unresolved.append(operation)
                continue
            try:
                if operation.content_hash and sha256_file(destination) != operation.content_hash:
                    failed_copy = True
                else:
                    to_extended_path(source.parent).mkdir(parents=True, exist_ok=True)
                    shutil.move(str(to_extended_path(destination)), str(to_extended_path(source)))
            except OSError:
                # Leave the journal operation unresolved for a later repair.
                failed_copy = True
            if failed_copy:
                unresolved.append(operation)
        self.operations = list(reversed(unresolved))
        if persist:
            self._persist()

    def _has_forbidden_path(self, operation: FilesystemOperation) -> bool:
        if self.journal_path is None:
            return False
        extra = [operation.intermediate_path] if getattr(operation, "intermediate_path", None) else []
        return any(is_forbidden_path(path, self.journal_path.parent) for path in (
            *(path for path in (operation.source, operation.primary_destination, *extra) if path is not None),
            *operation.copied_destinations,
            *operation.obsolete_locations,
            *operation.desired_destinations,
        ))

    @classmethod
    def reconcile_file(cls, journal_path: Path, committed_ids=()) -> None:
        """Undo operations left by a crashed process, then remove the journal."""
        if not journal_path.is_file():
            return
        journal = cls(journal_path)
        try:
            entries = json.loads(journal_path.read_text(encoding="utf-8"))
            committed, pending = [], []
            committed_ids = set(committed_ids)
            for entry in entries if isinstance(entries, list) else []:
                if entry.get("completed"):
                    continue
                operation = FilesystemOperation(
                    operation_id=str(entry.get("operation_id") or uuid.uuid4().hex),
                    source=Path(entry["source"]) if entry.get("source") else None,
                    primary_destination=Path(entry["primary_destination"]) if entry.get("primary_destination") else None,
                    copied_destinations=[Path(value) for value in entry.get("copied_destinations", [])],
                    obsolete_locations=[Path(value) for value in entry.get("obsolete_locations", [])],
                    desired_destinations=[Path(value) for value in entry.get("desired_destinations", [])],
                    content_hash=entry.get("content_hash"),
                    completed=bool(entry.get("completed", False)),
                    operation_type=entry.get("operation_type", "allocation"),
                    intermediate_path=Path(entry["intermediate_path"]) if entry.get("intermediate_path") else None,
                )
                (committed if operation.operation_id in committed_ids else pending).append(operation)
            all_operations = committed + pending
            if any(journal._has_forbidden_path(operation) for operation in all_operations):
                return
            journal.operations = committed
            journal.complete(persist=False)
            committed_unresolved = journal.operations
            journal.operations = pending
            journal.rollback(persist=False)
            journal.operations = committed_unresolved + journal.operations
            journal._persist()
        except (OSError, ValueError, TypeError, KeyError):
            # Keep malformed journals for manual repair rather than deleting data.
            return

    def export(self) -> str:
        return json.dumps([
            {
                "operation_id": operation.operation_id,
                "source": str(operation.source) if operation.source else None,
                "primary_destination": str(operation.primary_destination) if operation.primary_destination else None,
                "copied_destinations": [str(path) for path in operation.copied_destinations],
                "obsolete_locations": [str(path) for path in operation.obsolete_locations],
                "desired_destinations": [str(path) for path in operation.desired_destinations],
                "content_hash": operation.content_hash,
                "completed": operation.completed,
                "operation_type": getattr(operation, "operation_type", "allocation"),
                "intermediate_path": str(operation.intermediate_path) if getattr(operation, "intermediate_path", None) else None,
            }
            for operation in self.operations
        ])
