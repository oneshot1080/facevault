import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import Base, EventLog, Photo
from facevault.engine.organizer import FileOrganizer, MoveResult
from facevault.core.file_hash import sha256_file
from facevault.core.filesystem_operation import FilesystemOperationJournal
from facevault.core.staging_allocation_service import DesiredLocation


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


def test_organizer_executes_explicit_location_without_identity_policy(session, tmp_path):
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"explicit")
    photo = _photo(session, source, sha256_file(source))
    output = tmp_path / "library"
    organizer = FileOrganizer(output)

    result = organizer.organize_scanned_photo(
        session,
        photo,
        journal=FilesystemOperationJournal(output / ".journal.json"),
        desired_locations=(DesiredLocation("canonical", output / "Alice", 42),),
    )

    assert result.primary_destination == output / "Alice" / "incoming.jpg"
    assert result.primary_destination.read_bytes() == b"explicit"
    assert not (output / "Person_42").exists()


def test_organizer_refuses_to_choose_fallback_or_touch_forbidden_location(session, tmp_path):
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"explicit")
    photo = _photo(session, source, sha256_file(source))
    output = tmp_path / "library"
    organizer = FileOrganizer(output)

    missing = organizer.organize_scanned_photo(session, photo)
    forbidden = organizer.organize_scanned_photo(
        session,
        photo,
        journal=FilesystemOperationJournal(output / ".journal.json"),
        desired_locations=(DesiredLocation("canonical", output / "DoNot_Scan", None),),
    )

    assert missing.error == "desired_locations_required"
    assert forbidden.error == "forbidden_path"
    assert source.is_file()
    assert not output.exists()


def test_organizer_uses_actual_bytes_for_collision_safety_with_legacy_logical_hash(session, tmp_path):
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"legacy bytes")
    photo = _photo(session, source, "legacy-placeholder")
    output = tmp_path / "library"

    result = FileOrganizer(output).organize_scanned_photo(
        session,
        photo,
        journal=FilesystemOperationJournal(output / ".journal.json"),
        desired_locations=(DesiredLocation("canonical", output / "Alice", 42),),
    )

    assert result.error is None
    assert result.primary_destination.read_bytes() == b"legacy bytes"


def test_organizer_rejects_unjournaled_explicit_mutation(session, tmp_path):
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"journal required")
    photo = _photo(session, source, sha256_file(source))
    output = tmp_path / "library"

    result = FileOrganizer(output).organize_scanned_photo(
        session,
        photo,
        desired_locations=(DesiredLocation("canonical", output / "Alice", 42),),
    )

    assert result.error == "journal_required"
    assert source.is_file()
    assert not output.exists()


def test_organizer_rejects_filename_symlink_into_do_not_scan_before_access(session, tmp_path):
    source = tmp_path / "incoming.jpg"
    source.write_bytes(b"protected bytes")
    photo = _photo(session, source, sha256_file(source))
    output = tmp_path / "library"
    protected = output / "DoNot_Scan" / "incoming.jpg"
    protected.parent.mkdir(parents=True)
    protected.write_bytes(b"protected bytes")
    candidate = output / "Alice" / "incoming.jpg"
    candidate.parent.mkdir(parents=True)
    try:
        candidate.symlink_to(protected)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    result = FileOrganizer(output).organize_scanned_photo(
        session,
        photo,
        journal=FilesystemOperationJournal(output / ".journal.json"),
        desired_locations=(DesiredLocation("canonical", output / "Alice", 42),),
    )

    assert result.error == "forbidden_path"
    assert source.read_bytes() == b"protected bytes"
    assert protected.read_bytes() == b"protected bytes"
    assert session.query(EventLog).count() == 0
