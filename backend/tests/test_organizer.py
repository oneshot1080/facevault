import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import Base, EventLog, Photo
from facevault.engine.organizer import FileOrganizer, MoveResult
from facevault.core.file_hash import sha256_file
from facevault.db.models import Person


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    value = sessionmaker(bind=engine)()
    yield value
    value.close()
    engine.dispose()


def _photo(session, path: Path, file_hash: str = "hash") -> Photo:
    photo = Photo(file_path=str(path), file_hash=file_hash, status="active")
    session.add(photo)
    session.flush()
    return photo


def test_move_ingested_photo_updates_file_path_and_logs_event(session, tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"image")
    photo = _photo(session, source)

    result = FileOrganizer(tmp_path).move_ingested_photo(
        session, photo, tmp_path / "organized", "batch-1"
    )
    session.commit()

    assert isinstance(result, MoveResult)
    assert result.moved is True
    assert result.destination is not None and result.destination.is_file()
    assert not source.exists()
    assert photo.file_path == str(result.destination)
    event = session.query(EventLog).filter_by(event_type="photo_moved").one()
    assert event.target_id == photo.photo_id
    assert event.batch_id == "batch-1"
    assert json.loads(event.before_state)["file_path"] == str(source)
    assert json.loads(event.after_state)["file_path"] == str(result.destination)


def test_move_ingested_photo_resolves_name_collision(session, tmp_path):
    source_one = tmp_path / "one" / "photo.jpg"
    source_two = tmp_path / "two" / "photo.jpg"
    source_one.parent.mkdir()
    source_two.parent.mkdir()
    source_one.write_bytes(b"one")
    source_two.write_bytes(b"two")
    first = _photo(session, source_one, "hash-one")
    second = _photo(session, source_two, "hash-two")
    organizer = FileOrganizer(tmp_path)
    destination = tmp_path / "organized"

    first_result = organizer.move_ingested_photo(session, first, destination)
    second_result = organizer.move_ingested_photo(session, second, destination)

    assert first_result.destination.name == "photo.jpg"
    assert second_result.destination.name == "photo_1.jpg"


def test_move_failure_preserves_source_and_database_path(session, tmp_path, monkeypatch):
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"image")
    photo = _photo(session, source)
    monkeypatch.setattr(
        "facevault.engine.organizer.shutil.move",
        lambda *_: (_ for _ in ()).throw(OSError("denied")),
    )

    result = FileOrganizer(tmp_path).move_ingested_photo(
        session, photo, tmp_path / "organized"
    )

    assert result.moved is False
    assert source.is_file()
    assert photo.file_path == str(source)
    assert result.error == "denied"
    assert session.query(EventLog).count() == 0


def test_content_hash_same_bytes_different_names(tmp_path):
    first = tmp_path / "first.jpg"
    second = tmp_path / "renamed.jpg"
    first.write_bytes(b"same-content")
    second.write_bytes(b"same-content")
    assert sha256_file(first) == sha256_file(second)


def test_person_directory_is_stable_and_legacy_requires_owner_marker(tmp_path):
    organizer = FileOrganizer(tmp_path)
    person = Person(person_id=42, display_name="Alice", status="active")
    legacy = tmp_path / "Alice"
    legacy.mkdir()
    stable = organizer._person_directory(person)
    assert stable == tmp_path / "Person_42"
    assert (stable / ".facevault-person-id").read_text(encoding="utf-8") == "42"
    (stable / ".facevault-person-id").unlink()
    stable.rmdir()
    (legacy / ".facevault-person-id").write_text("42", encoding="utf-8")
    assert organizer._person_directory(person) == legacy


def test_person_directory_does_not_reuse_legacy_folder_owned_by_other_person(tmp_path):
    organizer = FileOrganizer(tmp_path)
    legacy = tmp_path / "Alice"
    legacy.mkdir()
    (legacy / ".facevault-person-id").write_text("7", encoding="utf-8")
    person = Person(person_id=42, display_name="Alice", status="active")
    assert organizer._person_directory(person) == tmp_path / "Person_42"
