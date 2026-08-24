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
