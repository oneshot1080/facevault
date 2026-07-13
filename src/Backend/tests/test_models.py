import pytest
from sqlalchemy import create_engine, inspect
from facevault.db.models import Base

@pytest.fixture
def db_inspector():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    yield inspector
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
