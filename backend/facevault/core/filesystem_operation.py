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


@dataclass
class FilesystemOperation:
    operation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    source: Path | None = None
    primary_destination: Path | None = None
    copied_destinations: list[Path] = field(default_factory=list)
    completed: bool = False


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
               copied_destinations=()) -> FilesystemOperation:
        operation = FilesystemOperation(
            source=Path(source) if source is not None else None,
            primary_destination=Path(primary_destination) if primary_destination is not None else None,
            copied_destinations=[Path(path) for path in copied_destinations],
        )
        self.operations.append(operation)
        self._persist()
        return operation

    def prepare(self, source: Path, primary_destination: Path, copied_destinations=()) -> FilesystemOperation:
        """Durably record intended destinations before touching the filesystem."""
        return self.record(source, primary_destination, copied_destinations)

    def update(self, operation_id: str, copied_destinations=(), primary_destination: Path | None = None) -> None:
        for operation in self.operations:
            if operation.operation_id == operation_id:
                operation.copied_destinations = [Path(path) for path in copied_destinations]
                if primary_destination is not None:
                    operation.primary_destination = Path(primary_destination)
                self._persist()
                return

    def mark_complete(self, operation_ids=None) -> None:
        wanted = set(operation_ids or (operation.operation_id for operation in self.operations))
        for operation in self.operations:
            if operation.operation_id in wanted:
                operation.completed = True
        self.operations = [operation for operation in self.operations if not operation.completed]
        self._persist()

    def rollback(self) -> None:
        unresolved = []
        for operation in reversed(self.operations):
            failed_copy = False
            for copied in reversed(operation.copied_destinations):
                try:
                    if copied.is_file():
                        copied.unlink()
                except OSError:
                    failed_copy = True
            source = operation.source
            destination = operation.primary_destination
            if failed_copy:
                unresolved.append(operation)
            if source is None or destination is None or source.exists() or not destination.exists():
                continue
            try:
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(source))
            except OSError:
                # Leave the journal operation unresolved for a later repair.
                unresolved.append(operation)
        self.operations = list(reversed(unresolved))
        self._persist()

    @classmethod
    def reconcile_file(cls, journal_path: Path, committed_ids=()) -> None:
        """Undo operations left by a crashed process, then remove the journal."""
        if not journal_path.is_file():
            return
        journal = cls(journal_path)
        try:
            entries = json.loads(journal_path.read_text(encoding="utf-8"))
            for entry in entries if isinstance(entries, list) else []:
                if entry.get("completed") or entry.get("operation_id") in set(committed_ids):
                    continue
                journal.operations.append(FilesystemOperation(
                    operation_id=str(entry.get("operation_id") or uuid.uuid4().hex),
                    source=Path(entry["source"]) if entry.get("source") else None,
                    primary_destination=Path(entry["primary_destination"]) if entry.get("primary_destination") else None,
                    copied_destinations=[Path(value) for value in entry.get("copied_destinations", [])],
                ))
            journal.rollback()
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
                "completed": operation.completed,
            }
            for operation in self.operations
        ])
