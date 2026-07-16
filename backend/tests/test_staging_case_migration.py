import hashlib
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import Base, Face, Photo, StagingItem
from facevault.core.staging_case_migration import normalize_unresolved_staging_cases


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
