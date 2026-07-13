import pytest
import sqlite3
import json
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Person, Subcluster, Face, Embedding, EventLog
from facevault.core.uow import UnitOfWork
from facevault.db.migration import migrate_legacy_db

@pytest.fixture
def new_session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

@pytest.fixture
def legacy_db_conn():
    conn = sqlite3.connect(":memory:")
    cursor = conn.cursor()
    # Create legacy tables
    cursor.execute("CREATE TABLE persons (id INTEGER PRIMARY KEY, name TEXT, embedding_mean TEXT)")
    cursor.execute("CREATE TABLE person_samples (id INTEGER PRIMARY KEY, person_id INTEGER, file_path TEXT, embedding TEXT)")
    
    # Insert legacy data
    cursor.execute("INSERT INTO persons VALUES (1, 'Old Person A', '[1.0, 0.0]')")
    cursor.execute("INSERT INTO person_samples VALUES (10, 1, 'path/to/img1.jpg', '[0.99, 0.01]')")
    conn.commit()
    yield conn
    conn.close()

def test_legacy_database_migration(new_session_factory, legacy_db_conn):
    uow = UnitOfWork(new_session_factory)
    
    with uow:
        # Run migration on the legacy database connection
        migrate_legacy_db(uow, legacy_db_conn)
        uow.commit()
        
    session = new_session_factory()
    # Verify Person was migrated
    persons = session.query(Person).all()
    assert len(persons) == 1
    assert persons[0].display_name == "Old Person A"
    
    # Verify subcluster created for Person
    subs = session.query(Subcluster).all()
    assert len(subs) == 1
    
    # Verify Event Log registered
    logs = session.query(EventLog).filter_by(event_type="bulk_import_clustered").all()
    assert len(logs) == 1
    session.close()
