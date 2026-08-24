import hashlib
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.database import get_session, init_db
from facevault.db.models import AppConfig, Base, Face, Photo, PhotoIdentityAssignment, StagingItem, Subcluster
from facevault.core.staging_case_migration import normalize_unresolved_staging_cases
from facevault.core.staging_media_service import find_managed_hash


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    value = sessionmaker(bind=engine)()
    yield value
    value.close()
    engine.dispose()


def make_missing_photo_with_hash(session, candidate):
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_bytes(b"original image bytes")
    photo = Photo(
        file_path=str(candidate.with_name("missing.jpg")),
        file_hash=hashlib.sha256(candidate.read_bytes()).hexdigest(),
        status="active",
    )
    session.add(photo)
    session.flush()
    return photo


def test_normalize_relinks_and_tags_a_valid_case(session, tmp_path):
    photo = make_missing_photo_with_hash(session, tmp_path / "Unknown" / "a.jpg")
    face = Face(photo_id=photo.photo_id)
    session.add(face)
    session.flush()
    item = StagingItem(item_type="uncertain_face", payload_json=json.dumps({"face_id": face.face_id}))
    session.add(item)
    session.commit()

    normalize_unresolved_staging_cases(session, tmp_path, tmp_path / "previews")

    assert item.photo_id == photo.photo_id
    assert item.source_state == "relinked"
    assert "ambiguous_match" in json.loads(item.tags_json)
    assert photo.file_path == str(tmp_path / "Unknown" / "a.jpg")


def test_normalize_keeps_invalid_payload_open_as_data_error(session, tmp_path):
    item = StagingItem(item_type="uncertain_face", payload_json="{bad")
    session.add(item)
    session.commit()

    normalize_unresolved_staging_cases(session, tmp_path, tmp_path / "previews")

    assert item.resolution is None
    assert item.source_state == "data_error"


def test_normalize_maps_candidate_subcluster_id_for_uncertain_face(session, tmp_path):
    photo = make_missing_photo_with_hash(session, tmp_path / "Unknown" / "candidate.jpg")
    face = Face(photo_id=photo.photo_id)
    subcluster = Subcluster(status="unidentified")
    session.add_all([face, subcluster])
    session.flush()
    item = StagingItem(item_type="uncertain_face", payload_json=json.dumps({
        "face_id": face.face_id,
        "candidate_subcluster_id": subcluster.subcluster_id,
    }))
    session.add(item)
    session.commit()

    normalize_unresolved_staging_cases(session, tmp_path, tmp_path / "previews")

    assert item.subcluster_id == subcluster.subcluster_id


def test_find_managed_hash_never_operates_beneath_do_not_scan(tmp_path, monkeypatch):
    output = tmp_path / "library"
    forbidden = output / "DoNot_Scan"
    secret = forbidden / "nested" / "secret.jpg"
    secret.parent.mkdir(parents=True)
    secret.write_bytes(b"secret")
    forbidden_text = os.path.normcase(os.path.abspath(forbidden))

    def check(path, operation):
        if isinstance(path, (str, os.PathLike)):
            candidate = os.path.normcase(os.path.abspath(path))
            if candidate == forbidden_text or candidate.startswith(forbidden_text + os.sep):
                pytest.fail(f"{operation} touched DoNot_Scan: {candidate}")

    original_scandir, original_stat, original_open = os.scandir, Path.stat, Path.open

    def checked_scandir(path):
        check(path, "scandir")
        return original_scandir(path)

    def checked_stat(path, *args, **kwargs):
        check(path, "stat")
        return original_stat(path, *args, **kwargs)

    def checked_open(path, *args, **kwargs):
        check(path, "open")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", checked_scandir)
    monkeypatch.setattr(Path, "stat", checked_stat)
    monkeypatch.setattr(Path, "open", checked_open)

    assert find_managed_hash(output, tmp_path / "previews", hashlib.sha256(b"secret").hexdigest()) is None


def test_find_managed_hash_keeps_nested_directory_named_do_not_scan(tmp_path):
    candidate = tmp_path / "library" / "Archive" / "DoNot_Scan" / "photo.jpg"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"allowed nested candidate")

    assert find_managed_hash(
        tmp_path / "library",
        tmp_path / "previews",
        hashlib.sha256(candidate.read_bytes()).hexdigest(),
    ) == candidate


def test_startup_normalizes_unresolved_legacy_staging_items(tmp_path):
    db_path = tmp_path / "facevault.sqlite"
    output_dir = tmp_path / "managed-output"
    photo_path = output_dir / "Unknown" / "startup.jpg"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    setup = sessionmaker(bind=engine)()
    photo = make_missing_photo_with_hash(setup, photo_path)
    face = Face(photo_id=photo.photo_id)
    setup.add_all([
        face,
        AppConfig(key="output_dir", value=str(output_dir)),
        StagingItem(item_type="uncertain_face", payload_json=json.dumps({"face_id": 1})),
    ])
    setup.commit()
    photo_id = photo.photo_id
    setup.close()
    engine.dispose()

    init_db(db_path)

    session = get_session()
    try:
        item = session.query(StagingItem).one()
        assert item.photo_id == photo_id
        assert item.source_state == "relinked"
        assert "ambiguous_match" in json.loads(item.tags_json)
    finally:
        session.close()


def test_startup_keeps_stale_body_hint_open_without_rolling_back_other_cases(tmp_path):
    db_path = tmp_path / "facevault.sqlite"
    output_dir = tmp_path / "managed-output"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    setup = sessionmaker(bind=engine)()
    photo = make_missing_photo_with_hash(setup, output_dir / "Unknown" / "body-hint.jpg")
    setup.add_all([
        AppConfig(key="output_dir", value=str(output_dir)),
        StagingItem(item_type="uncertain_face", payload_json=json.dumps({"photo_id": photo.photo_id})),
        StagingItem(item_type="body_hint", payload_json=json.dumps({
            "photo_id": photo.photo_id,
            "person_id": 999,
            "body_id": 998,
            "face_id": 997,
        })),
    ])
    setup.commit()
    photo_id = photo.photo_id
    setup.close()
    engine.dispose()

    init_db(db_path)

    session = get_session()
    try:
        valid, stale_hint = session.query(StagingItem).order_by(StagingItem.staging_id).all()
        assert valid.source_state == "relinked"
        assert stale_hint.resolution is None
        assert stale_hint.photo_id == photo_id
        assert stale_hint.source_state == "data_error"
        assert json.loads(stale_hint.tags_json) == ["data_error"]
        assert session.query(PhotoIdentityAssignment).count() == 0
    finally:
        session.close()
