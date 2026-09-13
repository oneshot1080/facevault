"""Shared policy for managed library paths."""
from __future__ import annotations

import os
import re
from os import PathLike
from pathlib import Path

from sqlalchemy.orm import Session

from facevault.config import normalized_path
from facevault.db.models import Person


SYSTEM_DIRECTORIES = frozenset({"Unknown", "No_Face", "DoNot_Scan"})
WINDOWS_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def validate_person_directory_name(name: str | None, existing_names=()) -> str:
    """Return a safe, unique Windows directory name for a person."""
    value = (name or "").strip()
    if not value or re.search(r'[<>:"/\\|?*\x00-\x1f]', value) or value.endswith((".", " ")):
        raise ValueError("invalid Windows person folder name")
    if value.split(".", 1)[0].upper() in WINDOWS_RESERVED or value.casefold() in {
        directory.casefold() for directory in SYSTEM_DIRECTORIES
    }:
        raise ValueError("reserved person folder name")
    if value.casefold() in {str(existing).casefold() for existing in existing_names}:
        raise ValueError("person folder already exists")
    return value


def is_forbidden_path(path: str | PathLike[str], output_dir: str | PathLike[str]) -> bool:
    """Whether *path* is inside the hard DoNot_Scan boundary."""
    forbidden = Path(os.path.abspath(output_dir)) / "DoNot_Scan"
    candidate = Path(os.path.abspath(path))
    if candidate.is_relative_to(forbidden):
        return True
    current = Path(candidate.anchor)
    pending = list(candidate.parts[1:])
    seen = set()
    while pending:
        current /= pending.pop(0)
        if current.is_relative_to(forbidden):
            return True
        try:
            target = current.readlink()
        except OSError:
            continue
        key = os.path.normcase(os.path.abspath(current))
        if key in seen:
            return True
        seen.add(key)
        target_text = os.fspath(target)
        if target_text.startswith("\\\\?\\UNC\\"):
            target = Path("\\\\" + target_text[8:])
        elif target_text.startswith("\\\\?\\"):
            target = Path(target_text[4:])
        target = Path(os.path.abspath(target if target.is_absolute() else current.parent / target))
        current = Path(target.anchor)
        pending = list(target.parts[1:]) + pending
    return False


def managed_scan_exclusions(session: Session, output_dir: str | PathLike[str]) -> set[Path]:
    """Return every directory normal scans must exclude."""
    root = normalized_path(output_dir)
    person_names = session.query(Person.display_name).filter(Person.status == "active")
    return {root / name for name in (*SYSTEM_DIRECTORIES, *(name for name, in person_names))}


def rename_person_directory(
    session: Session,
    person: Person,
    new_name: str,
    output_dir: str | PathLike[str],
    journal=None,
) -> Path:
    """Rename a person's directory, updating PhotoLocation and Photo rows atomically."""
    import uuid
    from facevault.core.event_log_repo import EventLogRepository
    from facevault.core.filesystem_operation import FilesystemOperationJournal
    from facevault.db.models import Photo, PhotoLocation

    root = normalized_path(output_dir)
    old_name = (person.display_name or "").strip()

    # Check existing names among active persons in database
    db_persons = session.query(Person.display_name).filter(
        Person.person_id != person.person_id,
        Person.status != "merged",
    ).all()
    existing_names = [name for name, in db_persons if name]

    # Check existing directories in output_dir
    disk_names = []
    if root.is_dir():
        for entry in root.iterdir():
            if entry.is_dir() and entry.name.casefold() != old_name.casefold():
                disk_names.append(entry.name)

    all_existing = set(existing_names) | set(disk_names)
    valid_new_name = validate_person_directory_name(new_name, existing_names=all_existing)

    old_dir = root / old_name if old_name else None
    new_dir = root / valid_new_name

    # Check if old directory exists on disk
    locations_under_old = []
    if old_dir is not None:
        locations_under_old = [
            loc for loc in session.query(PhotoLocation).filter_by(person_id=person.person_id).all()
            if Path(loc.path).is_relative_to(old_dir)
        ]

    if not old_dir or not old_dir.exists():
        if locations_under_old:
            raise FileNotFoundError(f"Person directory '{old_dir}' does not exist but has photo locations")
        before = {"display_name": person.display_name}
        person.display_name = valid_new_name
        EventLogRepository(session).add_log(
            "person_directory_renamed",
            "user",
            "person",
            person.person_id,
            {"reason": "rename_person_directory", "old": str(old_dir) if old_dir else None, "new": str(new_dir)},
            before_state=before,
            after_state={"display_name": valid_new_name, "directory": str(new_dir)},
        )
        session.commit()
        return new_dir

    if old_name == valid_new_name:
        return old_dir

    is_case_only = (old_name.casefold() == valid_new_name.casefold())
    inter_dir = root / f".rename_tmp_{uuid.uuid4().hex}" if is_case_only else None

    if journal is None:
        journal = FilesystemOperationJournal(root / ".fs_journal.json")

    op = journal.record(
        old_dir,
        new_dir,
        operation_type="directory_rename",
        intermediate_path=inter_dir,
    )

    try:
        if is_case_only:
            old_dir.rename(inter_dir)
            inter_dir.rename(new_dir)
        else:
            old_dir.rename(new_dir)
    except Exception:
        if inter_dir and inter_dir.exists():
            try:
                inter_dir.rename(old_dir)
            except Exception:
                pass
        journal.rollback()
        raise

    try:
        # Update descendant PhotoLocation.path
        for loc in session.query(PhotoLocation).all():
            try:
                loc_path = Path(loc.path)
                if loc_path.is_relative_to(old_dir):
                    rel = loc_path.relative_to(old_dir)
                    loc.path = str(new_dir / rel)
            except (ValueError, TypeError):
                continue

        # Update Photo.file_path for affected canonicals
        for photo in session.query(Photo).all():
            if photo.file_path:
                try:
                    p_path = Path(photo.file_path)
                    if p_path.is_relative_to(old_dir):
                        rel = p_path.relative_to(old_dir)
                        photo.file_path = str(new_dir / rel)
                except (ValueError, TypeError):
                    continue

        before = {"display_name": person.display_name}
        person.display_name = valid_new_name
        EventLogRepository(session).add_log(
            "person_directory_renamed",
            "user",
            "person",
            person.person_id,
            {"reason": "rename_person_directory", "old": str(old_dir), "new": str(new_dir)},
            before_state=before,
            after_state={"display_name": valid_new_name, "directory": str(new_dir)},
        )
        session.commit()
        journal.complete([op.operation_id])
        return new_dir
    except Exception:
        session.rollback()
        journal.rollback()
        raise
