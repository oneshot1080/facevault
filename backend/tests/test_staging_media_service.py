import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.config import Config
from facevault.core.staging_media_service import StagingMediaService, find_managed_hash
from facevault.db.models import AppConfig, Base, Face, Photo, StagingItem


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    value = sessionmaker(bind=engine)()
    yield value
    value.close()
    engine.dispose()


@pytest.fixture
def case(session, tmp_path):
    output = tmp_path / "managed-output"
    source = output / "Unknown" / "source.jpg"
    source.parent.mkdir(parents=True)
    Image.new("RGB", (48, 32), "red").save(source)
    photo = Photo(file_path=str(source), file_hash=hashlib.sha256(source.read_bytes()).hexdigest(), status="active")
    session.add(photo)
    session.flush()
    face = Face(photo_id=photo.photo_id, bbox_x=0.25, bbox_y=0.25, bbox_w=0.5, bbox_h=0.5)
    session.add(face)
    session.flush()
    item = StagingItem(item_type="uncertain_face", payload_json=json.dumps({}), photo_id=photo.photo_id, representative_face_id=face.face_id)
    item.photo = photo
    session.add_all([item, AppConfig(key="output_dir", value=str(output)), AppConfig(key="staging_preview_dir", value=str(tmp_path / "previews"))])
    session.commit()
    return item


@pytest.fixture
def replacement(tmp_path):
    path = tmp_path / "replacement.jpg"
    Image.new("RGB", (48, 32), "blue").save(path)
    return path


@pytest.fixture
def service(session):
    return StagingMediaService(session, Config(session))


def test_preview_survives_when_canonical_file_is_deleted(service, case):
    preview = service.ensure_preview(case)
    Path(case.photo.file_path).unlink()
    assert preview.is_file()
    assert service.resolve_source(case).state == "missing"


def test_replacement_review_band_requires_confirmation(service, case, replacement):
    service.embedding_distance = lambda *_: 0.35
    check = service.check_replacement(case, replacement)
    assert check.confirmation_required and not check.accepted


def test_exact_hash_source_is_relinked_only_within_managed_output(service, case):
    source = Path(case.photo.file_path)
    moved = source.with_name("moved.jpg")
    source.rename(moved)

    resolution = service.resolve_source(case)

    assert resolution.state == "relinked"
    assert resolution.path == moved.resolve()
    assert case.photo.file_path == str(moved.resolve())


def test_rejected_different_hash_replacement_preserves_photo_identity(service, case, replacement):
    original_path, original_hash = case.photo.file_path, case.photo.file_hash
    service.embedding_distance = lambda *_: 0.41

    resolution = service.attach_replacement(case, replacement, confirmed=True)

    assert resolution.state == "replacement_rejected"
    assert (case.photo.file_path, case.photo.file_hash) == (original_path, original_hash)


def test_preview_uses_first_video_frame(service, case):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    source = Path(case.photo.file_path).with_suffix(".avi")
    writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*"MJPG"), 1, (32, 24))
    writer.write(np.full((24, 32, 3), 255, dtype=np.uint8))
    writer.release()
    case.photo.file_path = str(source)

    preview = service.ensure_preview(case)

    assert preview is not None and preview.is_file()


def test_hash_relink_rejects_output_symlink_that_escapes_managed_directory(tmp_path):
    output = tmp_path / "managed-output"
    output.mkdir()
    external = tmp_path / "external.jpg"
    Image.new("RGB", (8, 8), "green").save(external)
    escaped = output / "escaped.jpg"
    try:
        escaped.symlink_to(external)
    except OSError:
        pytest.skip("Windows symlink creation is unavailable")

    found = find_managed_hash(output, tmp_path / "previews", hashlib.sha256(external.read_bytes()).hexdigest())

    assert found is None


def test_hash_relink_rehashes_a_file_replaced_at_the_same_path(tmp_path):
    output = tmp_path / "managed-output"
    output.mkdir()
    preview = tmp_path / "previews"
    candidate = output / "photo.bin"
    candidate.write_bytes(b"before")
    before_hash = hashlib.sha256(candidate.read_bytes()).hexdigest()

    assert find_managed_hash(output, preview, before_hash) == candidate.resolve()

    candidate.write_bytes(b"after")
    after_hash = hashlib.sha256(candidate.read_bytes()).hexdigest()

    assert find_managed_hash(output, preview, after_hash) == candidate.resolve()


def test_replacement_boundaries_and_confirmed_attachment(service, case, replacement):
    service.embedding_distance = lambda *_: 0.30
    assert service.check_replacement(case, replacement).accepted
    service.embedding_distance = lambda *_: 0.40
    assert service.check_replacement(case, replacement).confirmation_required

    attached = service.attach_replacement(case, replacement, confirmed=True)

    assert attached.state == "replacement_attached"
    assert json.loads(case.payload_json)["replacement_path"] == str(replacement.resolve())
