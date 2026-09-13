"""Inventory legacy managed files as logical photo locations."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path

from sqlalchemy.orm import Session

from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import is_forbidden_path, validate_person_directory_name
from facevault.db.models import EventLog, Person, Photo, PhotoLocation


@dataclass(frozen=True)
class LocationMigrationSummary:
    created: int = 0
    skipped: int = 0
    missing: int = 0
    conflicts: int = 0


def backfill_photo_locations(session: Session, output_dir: Path) -> LocationMigrationSummary:
    """Inventory only known managed directories; never move media."""
    output_dir = Path(os.path.abspath(output_dir))
    photos = session.query(Photo).order_by(Photo.photo_id).all()
    people = session.query(Person).filter(Person.status == "active").order_by(Person.person_id).all()
    by_hash = {photo.file_hash: photo for photo in photos}
    directories: dict[str, tuple[Path, int | None, str, bool]] = {}

    def add_directory(path: Path, person_id: int | None, category: str, ambiguous: bool = False) -> None:
        if path.name.casefold() == "donot_scan" or is_forbidden_path(path, output_dir):
            return
        key = _path_key(path)
        previous = directories.get(key)
        if previous is not None:
            ambiguous = True
            if previous[1] is not None and (person_id is None or previous[1] <= person_id):
                path, person_id, category = previous[:3]
        directories[key] = (path, person_id, category, ambiguous or bool(previous and previous[3]))

    for person in people:
        try:
            name = validate_person_directory_name(person.display_name)
        except ValueError:
            name = None
        if name:
            add_directory(output_dir / name, person.person_id, "person")
        add_directory(output_dir / f"Person_{person.person_id}", person.person_id, "person", True)
    add_directory(output_dir / "Unknown", None, "unknown")
    add_directory(output_dir / "No_Face", None, "no_face")

    counts = {"created": 0, "skipped": 0, "missing": 0, "conflicts": 0}
    candidates: dict[int, dict[str, tuple[Path, int | None, str]]] = {photo.photo_id: {} for photo in photos}
    original_keys: dict[int, str] = {}
    blocked: set[str] = set()
    hash_cache: dict[str, str] = {}

    for photo in photos:
        path = Path(os.path.abspath(photo.file_path))
        key = _path_key(path)
        if is_forbidden_path(path, output_dir):
            counts["skipped"] += 1
            continue
        if not path.is_file():
            counts["missing"] += 1
            _data_error(session, photo.photo_id, "missing", path=str(path))
            continue
        try:
            actual_hash = sha256_file(path)
            hash_cache[key] = actual_hash
        except OSError as exc:
            counts["missing"] += 1
            _data_error(session, photo.photo_id, "missing", path=str(path), error=str(exc))
            continue
        metadata = directories.get(_path_key(path.parent))
        if metadata and metadata[3]:
            _data_error(session, photo.photo_id, "ambiguous_person_directory", path=str(path))
        if actual_hash != photo.file_hash:
            blocked.add(key)
            counts["conflicts"] += 1
            _data_error(
                session,
                photo.photo_id,
                "hash_conflict",
                path=str(path),
                expected_hash=photo.file_hash,
                actual_hash=actual_hash,
            )
            continue
        person_id, category = (metadata[1], metadata[2]) if metadata else (None, "other")
        candidates[photo.photo_id][key] = (path, person_id, category)
        original_keys[photo.photo_id] = key

    for directory, person_id, category, ambiguous in sorted(directories.values(), key=lambda item: _path_key(item[0])):
        if not directory.is_dir():
            continue
        try:
            immediate = sorted(directory.iterdir(), key=_path_key)
        except OSError:
            continue
        for path in immediate:
            if is_forbidden_path(path, output_dir) or not path.is_file():
                continue
            key = _path_key(path)
            if key in blocked:
                continue
            actual_hash = hash_cache.get(key)
            if actual_hash is None:
                try:
                    actual_hash = sha256_file(path)
                    hash_cache[key] = actual_hash
                except OSError:
                    continue
            photo = by_hash.get(actual_hash)
            if photo is None:
                counts["skipped"] += 1
                continue
            candidates[photo.photo_id][key] = (Path(os.path.abspath(path)), person_id, category)
            if ambiguous:
                _data_error(session, photo.photo_id, "ambiguous_person_directory", path=str(path))

    existing_by_path = {_path_key(row.path): row for row in session.query(PhotoLocation)}
    existing_by_photo: dict[int, list[tuple[str, PhotoLocation]]] = {}
    for key, row in existing_by_path.items():
        existing_by_photo.setdefault(row.photo_id, []).append((key, row))
    existing_people = {
        (row.photo_id, row.person_id): row
        for row in existing_by_path.values()
        if row.person_id is not None
    }
    for photo in photos:
        entries = []
        for key, candidate in candidates[photo.photo_id].items():
            path, person_id, _category = candidate
            existing = existing_by_path.get(key)
            if existing is not None and existing.photo_id != photo.photo_id:
                counts["conflicts"] += 1
                _data_error(session, photo.photo_id, "path_conflict", path=str(path))
                continue
            person_row = existing_people.get((photo.photo_id, person_id)) if person_id is not None else None
            if person_row is not None and _path_key(person_row.path) != key:
                counts["skipped"] += 1
                continue
            entries.append((key, candidate))
        if not entries:
            continue
        entries.sort(key=lambda item: _priority(item, original_keys.get(photo.photo_id)))
        unique_entries = []
        new_people = set()
        for entry in entries:
            person_id = entry[1][1]
            if person_id is not None and person_id in new_people:
                counts["skipped"] += 1
                continue
            if person_id is not None:
                new_people.add(person_id)
            unique_entries.append(entry)
        entries = unique_entries
        canonical_key, canonical = entries[0]
        photo.file_path = str(canonical[0])
        for key, row in existing_by_photo.get(photo.photo_id, []):
            row.role = "canonical" if key == canonical_key else "person_copy"
        for key, (path, person_id, _category) in entries:
            existing = existing_by_path.get(key)
            if existing is not None:
                counts["skipped"] += 1
                continue
            row = PhotoLocation(
                photo_id=photo.photo_id,
                path=str(path),
                role="canonical" if key == canonical_key else "person_copy",
                person_id=person_id,
                content_hash=photo.file_hash,
            )
            session.add(row)
            existing_by_path[key] = row
            existing_by_photo.setdefault(photo.photo_id, []).append((key, row))
            if person_id is not None:
                existing_people[(photo.photo_id, person_id)] = row
            counts["created"] += 1
    session.flush()
    return LocationMigrationSummary(**counts)


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _priority(item, original_key: str | None):
    key, (_path, person_id, category) = item
    if key == original_key:
        return 0, 0, key
    if person_id is not None:
        return 1, person_id, key
    return {"unknown": 2, "no_face": 3}.get(category, 4), 0, key


def _data_error(session: Session, photo_id: int, case: str, **details) -> None:
    reason = json.dumps({"case": case, **details}, sort_keys=True)
    exists = session.query(EventLog).filter_by(
        event_type="data_error",
        target_type="photo",
        target_id=photo_id,
        trigger_reason=reason,
    ).first()
    if exists is None:
        session.add(EventLog(
            event_type="data_error",
            actor="system",
            target_type="photo",
            target_id=photo_id,
            trigger_reason=reason,
        ))
