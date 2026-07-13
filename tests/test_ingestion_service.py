import pytest
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Photo
from facevault.core.uow import UnitOfWork
from facevault.core.ingestion_service import IngestionService

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_ingest_duplicate_file_is_skipped(session_factory, tmp_path):
    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow)
    
    test_file = tmp_path / "test.jpg"
    test_file.write_bytes(b"fake_image_data")
    
    # Ingest first time
    photo1 = svc.ingest_file(str(test_file))
    assert photo1 is not None
    
    # Ingest second time (same file content)
    photo2 = svc.ingest_file(str(test_file))
    assert photo2 is None # Skipped due to deduplication
