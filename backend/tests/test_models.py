import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from facevault.db import models
from facevault.db.models import Base, Person, Photo

@pytest.fixture
def db_inspector():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    yield inspector
    engine.dispose()


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db_session = sessionmaker(bind=engine)()
    yield db_session
    db_session.close()
    engine.dispose()

def test_all_tables_exist(db_inspector):
    tables = db_inspector.get_table_names()
    expected_tables = {
        "photos", "faces", "embeddings", "bodies", 
        "subclusters", "subcluster_members", "persons", 
        "staging_items", "event_log", "model_versions"
    }
    for table in expected_tables:
        assert table in tables, f"Missing table: {table}"


def test_photo_has_one_canonical_and_multiple_person_locations(session, tmp_path):
    assert hasattr(models, "PhotoLocation")
    PhotoLocation = models.PhotoLocation
    session.add_all([Person(person_id=1), Person(person_id=2)])
    photo = Photo(file_path=str(tmp_path / "Nhung" / "a.jpg"), file_hash="hash-a", status="active")
    session.add(photo)
    session.flush()
    session.add_all([
        PhotoLocation(photo_id=photo.photo_id, path=photo.file_path, role="canonical", person_id=1, content_hash="hash-a"),
        PhotoLocation(photo_id=photo.photo_id, path=str(tmp_path / "Ha" / "a.jpg"), role="person_copy", person_id=2, content_hash="hash-a"),
    ])
    session.commit()

    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 2
