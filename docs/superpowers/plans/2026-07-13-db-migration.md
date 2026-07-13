# FaceVault SQLite Schema Database Migration Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement automated scanning, migration, and background re-embedding logic to migrate data from legacy schemas (such as the schema with `person_samples` or old `persons` columns) to the new normalized schema tables without losing manual user tag assignments.

**Architecture:** Create a migrations service in `facevault/db/migration.py`. It will inspect the current database or an external database file, map legacy `persons` and `person_samples` to the new `persons`, `subclusters`, `subcluster_members`, `faces`, and `embeddings` tables, and generate `event_log` entries marking the migration process.

**Tech Stack:** Python 3.11, SQLAlchemy, SQLite, pytest.

---

### Task 1: Write Migration Service Logic

**Files:**
- Create: `facevault/db/migration.py`
- Test: `tests/test_migration.py`

- [ ] **Step 1: Write the failing test for migration**

```python
# tests/test_migration.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_migration.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/db/migration.py
import json
import sqlite3
import numpy as np
from facevault.core.uow import UnitOfWork
from facevault.db.models import Person, Subcluster, Face, Embedding, Photo

def migrate_legacy_db(uow: UnitOfWork, conn: sqlite3.Connection):
    cursor = conn.cursor()
    
    # Query legacy persons
    try:
        cursor.execute("SELECT id, name, embedding_mean FROM persons")
        legacy_persons = cursor.fetchall()
    except sqlite3.OperationalError:
        # Tables don't exist, skip migration
        return
        
    for p_id, p_name, old_mean_str in legacy_persons:
        # Check if already migrated
        existing = uow.session.query(Person).filter_by(display_name=p_name).first()
        if existing:
            continue
            
        # Create new Person
        new_person = Person(
            display_name=p_name,
            status="active"
        )
        uow.session.add(new_person)
        uow.session.flush()
        
        # Load legacy samples for this person to build Subcluster
        cursor.execute("SELECT file_path, embedding FROM person_samples WHERE person_id = ?", (p_id,))
        samples = cursor.fetchall()
        
        face_ids = []
        for file_path, emb_str in samples:
            # Register Photo
            photo = Photo(
                file_path=file_path,
                file_hash=file_path,  # Fallback for legacy
                status="active"
            )
            uow.session.add(photo)
            uow.session.flush()
            
            # Save Embedding vector
            emb_vec = np.array(json.loads(emb_str), dtype=np.float32)
            emb = Embedding(
                vector=emb_vec.tobytes(),
                dim=len(emb_vec)
            )
            uow.session.add(emb)
            uow.session.flush()
            
            # Register Face
            face = Face(
                photo_id=photo.photo_id,
                embedding_id=emb.embedding_id,
                bbox_x=0.0, bbox_y=0.0, bbox_w=100.0, bbox_h=100.0,
                quality_score=1.0
            )
            uow.session.add(face)
            uow.session.flush()
            face_ids.append(face.face_id)
            
        # Create Subcluster
        if face_ids:
            sub = Subcluster(
                person_id=new_person.person_id,
                exemplar_face_ids=json.dumps(face_ids[:8]), # Max 8
                member_count=len(face_ids),
                status="active"
            )
            uow.session.add(sub)
            uow.session.flush()
            new_person.primary_subcluster_id = sub.subcluster_id
            
        uow.event_log.add_log(
            event_type="bulk_import_clustered",
            actor="system",
            target_type="person",
            target_id=new_person.person_id,
            trigger_reason={"reason": "schema_migration_legacy_import"}
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_migration.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_migration.py facevault/db/migration.py
git commit -m "feat: implement legacy SQLite migration service"
```
