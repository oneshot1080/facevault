import hashlib
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.file_hash import sha256_file
from facevault.core.location_migration import backfill_photo_locations
from facevault.db.database import get_session, init_db
from facevault.db.models import AppConfig, Base, EventLog, Person, Photo, PhotoLocation


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    value = sessionmaker(bind=engine)()
    yield value
    value.close()
    engine.dispose()


def write_bytes(path: Path, content: bytes = b"same image bytes") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def add_people(session, *names: str):
    people = [Person(display_name=name, status="active") for name in names]
    session.add_all(people)
    session.flush()
    return people


def add_photo(session, path: Path, file_hash: str) -> Photo:
    photo = Photo(file_path=str(path), file_hash=file_hash, status="active")
    session.add(photo)
    session.flush()
    return photo


def test_backfill_groups_same_hash_paths_under_one_photo(session, tmp_path):
    output = tmp_path / "library"
    nhung = output / "Nhung" / "a.jpg"
    ha = output / "Ha" / "a.jpg"
    write_bytes(nhung)
    write_bytes(ha)
    people = add_people(session, "Nhung", "Ha")
    photo = add_photo(session, nhung, sha256_file(nhung))

    summary = backfill_photo_locations(session, output)

    locations = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all()
    assert {(Path(row.path).parent.name, row.role) for row in locations} == {
        ("Nhung", "canonical"),
        ("Ha", "person_copy"),
    }
    assert {row.person_id for row in locations} == {person.person_id for person in people}
    assert summary.created == 2


def test_backfill_never_operates_beneath_do_not_scan(session, tmp_path, monkeypatch):
    output = tmp_path / "library"
    forbidden = output / "DoNot_Scan"
    secret = forbidden / "nested" / "secret.jpg"
    write_bytes(secret, b"secret")
    session.add(Person(display_name="DoNot_Scan", status="active"))
    add_photo(session, secret, hashlib.sha256(b"secret").hexdigest())

    forbidden_text = os.path.normcase(os.path.abspath(forbidden))

    def check(path, operation):
        if isinstance(path, (str, os.PathLike)):
            candidate = os.path.normcase(os.path.abspath(path))
            if candidate == forbidden_text or candidate.startswith(forbidden_text + os.sep):
                pytest.fail(f"{operation} touched DoNot_Scan: {candidate}")

    original_iterdir, original_rglob = Path.iterdir, Path.rglob
    original_stat, original_open = Path.stat, Path.open
    original_scandir = os.scandir

    def checked_iterdir(path):
        check(path, "iterdir")
        return original_iterdir(path)

    def checked_rglob(path, pattern):
        check(path, "rglob")
        return original_rglob(path, pattern)

    def checked_stat(path, *args, **kwargs):
        check(path, "stat")
        return original_stat(path, *args, **kwargs)

    def checked_open(path, *args, **kwargs):
        check(path, "open")
        return original_open(path, *args, **kwargs)

    def checked_scandir(path):
        check(path, "scandir")
        return original_scandir(path)

    monkeypatch.setattr(Path, "iterdir", checked_iterdir)
    monkeypatch.setattr(Path, "rglob", checked_rglob)
    monkeypatch.setattr(Path, "stat", checked_stat)
    monkeypatch.setattr(Path, "open", checked_open)
    monkeypatch.setattr(os, "scandir", checked_scandir)

    summary = backfill_photo_locations(session, output)

    assert summary.created == 0
    assert session.query(PhotoLocation).count() == 0


def test_backfill_is_bounded_deterministic_and_idempotent(session, tmp_path):
    output = tmp_path / "library"
    higher = Person(person_id=20, display_name="Higher", status="active")
    lower = Person(person_id=10, display_name="Lower", status="active")
    session.add_all([higher, lower])
    content = b"candidate"
    lower_path = output / "Lower" / "z.jpg"
    higher_path = output / "Higher" / "a.jpg"
    nested = output / "Lower" / "nested" / "ignored.jpg"
    arbitrary = output / "Unmanaged" / "ignored.jpg"
    for path in (lower_path, higher_path, nested, arbitrary):
        write_bytes(path, content)
    photo = add_photo(session, output / "missing.jpg", hashlib.sha256(content).hexdigest())

    first = backfill_photo_locations(session, output)
    second = backfill_photo_locations(session, output)

    locations = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all()
    assert {Path(row.path) for row in locations} == {lower_path, higher_path}
    assert Path(photo.file_path) == lower_path
    assert next(row for row in locations if Path(row.path) == lower_path).role == "canonical"
    assert first == type(first)(created=2, skipped=0, missing=1, conflicts=0)
    assert second.created == 0
    assert session.query(EventLog).filter_by(event_type="data_error").count() == 1


def test_backfill_records_hash_conflicts_and_ambiguous_legacy_folders(session, tmp_path):
    output = tmp_path / "library"
    person = Person(person_id=7, display_name="Alice", status="active")
    session.add(person)
    legacy = output / "Person_7" / "legacy.jpg"
    write_bytes(legacy, b"legacy")
    photo = add_photo(session, legacy, hashlib.sha256(b"different").hexdigest())

    summary = backfill_photo_locations(session, output)

    events = session.query(EventLog).filter_by(event_type="data_error", target_id=photo.photo_id).all()
    cases = {json.loads(event.trigger_reason)["case"] for event in events}
    assert summary.conflicts == 1
    assert cases == {"ambiguous_person_directory", "hash_conflict"}
    assert session.query(PhotoLocation).count() == 0


def test_startup_backfills_after_schema_migration_before_staging_normalization(tmp_path, monkeypatch):
    db_path = tmp_path / "facevault.sqlite"
    output = tmp_path / "library"
    candidate = output / "Unknown" / "startup.jpg"
    write_bytes(candidate, b"startup")
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    PhotoLocation.__table__.drop(engine)
    setup = sessionmaker(bind=engine)()
    setup.add(AppConfig(key="output_dir", value=str(output)))
    photo = add_photo(setup, output / "missing.jpg", sha256_file(candidate))
    photo_id = photo.photo_id
    setup.commit()
    setup.close()
    engine.dispose()

    from facevault.core import staging_case_migration

    observed_location_counts = []
    original_normalize = staging_case_migration.normalize_unresolved_staging_cases

    def checked_normalize(session, output_dir, preview_root):
        observed_location_counts.append(session.query(PhotoLocation).count())
        return original_normalize(session, output_dir, preview_root)

    monkeypatch.setattr(staging_case_migration, "normalize_unresolved_staging_cases", checked_normalize)

    init_db(db_path)
    init_db(db_path)

    value = get_session()
    try:
        assert observed_location_counts == [1, 1]
        assert value.query(PhotoLocation).filter_by(photo_id=photo_id).count() == 1
        assert Path(value.get(Photo, photo_id).file_path) == candidate
    finally:
        value.close()
