# FaceVault Backend Foundation & Ingestion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the complete SQLite database schema, the Unit of Work / Repository pattern for data access, and the core photo ingestion pipeline (file hashing, face/body detection, quality filtering) as defined in the system specification.

**Architecture:** Python backend using SQLAlchemy ORM (WAL mode SQLite). Data access will be wrapped in a Unit of Work pattern to ensure every database mutation is paired with a corresponding `event_log` entry. The ingestion pipeline integrates InsightFace and YOLOv8n.

**Tech Stack:** Python 3.11, SQLAlchemy, SQLite, InsightFace (SCRFD/ArcFace), YOLOv8n, pytest.

---

### Task 1: Complete the ORM Schema

**Files:**
- Modify: `facevault/db/models.py`
- Test: `tests/test_models.py`

- [ ] **Step 1: Write the failing test for schema completeness**

```python
# tests/test_models.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_models.py::test_all_tables_exist -v`
Expected: FAIL due to missing tables.

- [ ] **Step 3: Write minimal implementation**

Update `facevault/db/models.py` to define all tables exactly as specified in the schema, including `bodies`, `subclusters`, `subcluster_members`, `persons`, `staging_items`, `event_log`, and `model_versions`.

```python
# facevault/db/models.py
# (Add these models to the existing file)
from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, Float, DateTime, ForeignKey, BLOB
from sqlalchemy.orm import DeclarativeBase

class Base(DeclarativeBase):
    pass

class Photo(Base):
    __tablename__ = 'photos'
    photo_id = Column(Integer, primary_key=True)
    file_path = Column(Text, nullable=False)
    file_hash = Column(Text, nullable=False, unique=True)
    taken_at = Column(DateTime)
    imported_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    width = Column(Integer)
    height = Column(Integer)
    import_batch_id = Column(Text)
    status = Column(Text) # 'active', 'corrupt', 'unreadable', 'deleted'

class Embedding(Base):
    __tablename__ = 'embeddings'
    embedding_id = Column(Integer, primary_key=True)
    vector = Column(BLOB, nullable=False)
    dim = Column(Integer, nullable=False)

class Face(Base):
    __tablename__ = 'faces'
    face_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'))
    bbox_x = Column(Float)
    bbox_y = Column(Float)
    bbox_w = Column(Float)
    bbox_h = Column(Float)
    detection_confidence = Column(Float)
    quality_score = Column(Float)
    pose_yaw = Column(Float)
    pose_pitch = Column(Float)
    embedding_id = Column(Integer, ForeignKey('embeddings.embedding_id'))
    model_version_id = Column(Integer, ForeignKey('model_versions.model_version_id'))
    created_at = Column(DateTime, default=datetime.utcnow)

class Body(Base):
    __tablename__ = 'bodies'
    body_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey('photos.photo_id'))
    bbox_x = Column(Float)
    bbox_y = Column(Float)
    bbox_w = Column(Float)
    bbox_h = Column(Float)
    detection_confidence = Column(Float)
    linked_face_id = Column(Integer, ForeignKey('faces.face_id'), nullable=True)

class Subcluster(Base):
    __tablename__ = 'subclusters'
    subcluster_id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('persons.person_id'), nullable=True)
    exemplar_face_ids = Column(Text)
    centroid_vector = Column(BLOB)
    member_count = Column(Integer, default=0)
    intra_mean = Column(Float)
    intra_std = Column(Float)
    status = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class Person(Base):
    __tablename__ = 'persons'
    person_id = Column(Integer, primary_key=True)
    display_name = Column(Text)
    primary_subcluster_id = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)
    status = Column(Text)

class SubclusterMember(Base):
    __tablename__ = 'subcluster_members'
    subcluster_id = Column(Integer, ForeignKey('subclusters.subcluster_id'), primary_key=True)
    face_id = Column(Integer, ForeignKey('faces.face_id'), primary_key=True)
    distance_to_nearest_exemplar = Column(Float)
    assignment_method = Column(Text)
    assigned_at = Column(DateTime, default=datetime.utcnow)

class StagingItem(Base):
    __tablename__ = 'staging_items'
    staging_id = Column(Integer, primary_key=True)
    item_type = Column(Text)
    payload_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime)
    resolution = Column(Text)

class EventLog(Base):
    __tablename__ = 'event_log'
    event_id = Column(Integer, primary_key=True)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow)
    event_type = Column(Text, nullable=False)
    actor = Column(Text)
    target_type = Column(Text, nullable=False)
    target_id = Column(Integer, nullable=False)
    before_state = Column(Text)
    after_state = Column(Text)
    trigger_reason = Column(Text, nullable=False)
    batch_id = Column(Text)

class ModelVersion(Base):
    __tablename__ = 'model_versions'
    model_version_id = Column(Integer, primary_key=True)
    model_name = Column(Text)
    version_tag = Column(Text)
    dim = Column(Integer)
    activated_at = Column(DateTime)
    deprecated_at = Column(DateTime)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_models.py::test_all_tables_exist -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_models.py facevault/db/models.py
git commit -m "feat: complete database ORM schema for FaceVault"
```

---

### Task 2: Implement UnitOfWork and EventLogRepository

**Files:**
- Create: `facevault/core/uow.py`
- Create: `facevault/core/event_log_repo.py`
- Test: `tests/test_uow.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_uow.py
import pytest
import json
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, EventLog
from facevault.core.uow import UnitOfWork
from facevault.core.event_log_repo import EventLogRepository

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_uow_commits_and_logs(session_factory):
    uow = UnitOfWork(session_factory)
    
    with uow:
        uow.event_log.add_log(
            event_type="test_event",
            actor="system",
            target_type="face",
            target_id=1,
            trigger_reason={"reason": "test"}
        )
        uow.commit()
    
    # Verify commit
    session = session_factory()
    logs = session.query(EventLog).all()
    assert len(logs) == 1
    assert logs[0].event_type == "test_event"
    assert json.loads(logs[0].trigger_reason) == {"reason": "test"}
    session.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_uow.py::test_uow_commits_and_logs -v`
Expected: FAIL (ModuleNotFoundError for `facevault.core.uow`)

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/event_log_repo.py
import json
from sqlalchemy.orm import Session
from facevault.db.models import EventLog

class EventLogRepository:
    def __init__(self, session: Session):
        self.session = session

    def add_log(self, event_type: str, actor: str, target_type: str, target_id: int, trigger_reason: dict, before_state: dict = None, after_state: dict = None, batch_id: str = None):
        log_entry = EventLog(
            event_type=event_type,
            actor=actor,
            target_type=target_type,
            target_id=target_id,
            trigger_reason=json.dumps(trigger_reason),
            before_state=json.dumps(before_state) if before_state else None,
            after_state=json.dumps(after_state) if after_state else None,
            batch_id=batch_id
        )
        self.session.add(log_entry)
```

```python
# facevault/core/uow.py
from sqlalchemy.orm import sessionmaker, Session
from facevault.core.event_log_repo import EventLogRepository

class UnitOfWork:
    def __init__(self, session_factory: sessionmaker):
        self.session_factory = session_factory
        self.session: Session = None

    def __enter__(self):
        self.session = self.session_factory()
        self.event_log = EventLogRepository(self.session)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.rollback()
        self.session.close()

    def commit(self):
        self.session.commit()

    def rollback(self):
        self.session.rollback()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_uow.py::test_uow_commits_and_logs -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_uow.py facevault/core/uow.py facevault/core/event_log_repo.py
git commit -m "feat: implement UnitOfWork and EventLogRepository"
```

---

### Task 3: Ingestion Service Foundation (Hash Deduplication)

**Files:**
- Create: `facevault/core/ingestion_service.py`
- Test: `tests/test_ingestion_service.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_ingestion_service.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_ingestion_service.py::test_ingest_duplicate_file_is_skipped -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/ingestion_service.py
import hashlib
from facevault.core.uow import UnitOfWork
from facevault.db.models import Photo

class IngestionService:
    def __init__(self, uow: UnitOfWork):
        self.uow = uow

    def _hash_file(self, file_path: str) -> str:
        h = hashlib.sha256()
        with open(file_path, 'rb') as f:
            while chunk := f.read(8192):
                h.update(chunk)
        return h.hexdigest()

    def ingest_file(self, file_path: str, batch_id: str = None):
        file_hash = self._hash_file(file_path)
        
        with self.uow:
            # Check for duplicate
            existing = self.uow.session.query(Photo).filter_by(file_hash=file_hash).first()
            if existing:
                return None
                
            photo = Photo(
                file_path=file_path,
                file_hash=file_hash,
                import_batch_id=batch_id,
                status="active"
            )
            self.uow.session.add(photo)
            self.uow.commit()
            
            return photo
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_ingestion_service.py::test_ingest_duplicate_file_is_skipped -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_ingestion_service.py facevault/core/ingestion_service.py
git commit -m "feat: implement file ingestion with hash deduplication"
```

---

*Note: Further tasks would integrate InsightFace/YOLOv8 inside `ingest_file` for detection, filtering by `quality_score`, and generating embeddings. A separate sub-plan should cover the Machine Learning pipeline integration (detection + ONNX Runtime).*
