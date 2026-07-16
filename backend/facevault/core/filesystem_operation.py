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

    def __init__(self) -> None:
        self.operations: list[FilesystemOperation] = []

    def record(self, source: Path | None, primary_destination: Path | None,
               copied_destinations=()) -> FilesystemOperation:
        operation = FilesystemOperation(
            source=Path(source) if source is not None else None,
            primary_destination=Path(primary_destination) if primary_destination is not None else None,
            copied_destinations=[Path(path) for path in copied_destinations],
        )
        self.operations.append(operation)
        return operation

    def mark_complete(self) -> None:
        for operation in self.operations:
            operation.completed = True

    def rollback(self) -> None:
        for operation in reversed(self.operations):
            for copied in reversed(operation.copied_destinations):
                try:
                    if copied.is_file():
                        copied.unlink()
                except OSError:
                    pass
            source = operation.source
            destination = operation.primary_destination
            if source is None or destination is None or source.exists() or not destination.exists():
                continue
            try:
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(source))
            except OSError:
                # Leave the journal operation unresolved for a later repair.
                continue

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

