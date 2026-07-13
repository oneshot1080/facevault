# FaceVault Ingestion Refactoring Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Integrate the newly developed Exemplar-set Online Assignment logic into the core `IngestionService` workflow so that newly ingested photos are automatically matched against existing subclusters or staged.

**Architecture:** Update `IngestionService.ingest_file` to load active subclusters and their exemplar embedding vectors from the database, analyze the incoming image for faces (InsightFace) and bodies (YOLOv8), and call `assign_face_to_subclusters` for each high-quality face detected.

**Tech Stack:** Python 3.11, SQLAlchemy, numpy, pytest.

---

### Task 1: Subcluster Exemplar Loader

**Files:**
- Create: `facevault/core/loader.py`
- Test: `tests/test_loader.py`

- [ ] **Step 1: Write the failing test for loading subclusters with exemplars**

```python
# tests/test_loader.py
import pytest
import json
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Subcluster, Face, Embedding
from facevault.core.uow import UnitOfWork
from facevault.core.loader import load_active_subclusters_with_exemplars

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_load_subclusters_with_exemplars(session_factory):
    uow = UnitOfWork(session_factory)
    
    vec = np.zeros(512, dtype=np.float32)
    vec[0] = 1.0
    
    with uow:
        # Create embedding, face, and subcluster
        emb = Embedding(vector=vec.tobytes(), dim=512)
        uow.session.add(emb)
        uow.session.flush()
        
        face = Face(embedding_id=emb.embedding_id)
        uow.session.add(face)
        uow.session.flush()
        
        sub = Subcluster(
            exemplar_face_ids=json.dumps([face.face_id]),
            status="active"
        )
        uow.session.add(sub)
        uow.session.commit()
        
    with uow:
        results = load_active_subclusters_with_exemplars(uow.session)
        assert len(results) == 1
        sub_obj, exemplars = results[0]
        assert len(exemplars) == 1
        assert np.array_equal(exemplars[0], vec)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_loader.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/loader.py
import json
import numpy as np
from sqlalchemy.orm import Session
from facevault.db.models import Subcluster, Face, Embedding

def load_active_subclusters_with_exemplars(session: Session) -> list[tuple[Subcluster, list[np.ndarray]]]:
    subclusters = session.query(Subcluster).filter_by(status="active").all()
    results = []
    
    for sub in subclusters:
        exemplar_ids = json.loads(sub.exemplar_face_ids or "[]")
        exemplars = []
        
        if exemplar_ids:
            faces = session.query(Face).filter(Face.face_id.in_(exemplar_ids)).all()
            for face in faces:
                if face.embedding_id:
                    emb = session.query(Embedding).filter_by(embedding_id=face.embedding_id).first()
                    if emb and emb.vector:
                        vec = np.frombuffer(emb.vector, dtype=np.float32)
                        exemplars.append(vec)
                        
        results.append((sub, exemplars))
        
    return results
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_loader.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_loader.py facevault/core/loader.py
git commit -m "feat: implement active subclusters and exemplars loader"
```

---

### Task 2: Refactor IngestionService Integration

**Files:**
- Modify: `facevault/core/ingestion_service.py`
- Test: `tests/test_ingestion_service.py`

- [ ] **Step 1: Write integration test verifying that ingestion triggers online assignment**

Open `tests/test_ingestion_service.py` and append this test case:

```python
# tests/test_ingestion_service.py (append this test)
from facevault.db.models import Subcluster, Person, SubclusterMember

def test_ingest_triggers_online_assignment(session_factory, tmp_path):
    # Setup mock image
    test_file = tmp_path / "test_ingest_assign.jpg"
    img = np.zeros((200, 200, 3), dtype=np.uint8)
    cv2.imwrite(str(test_file), img)

    # Face embedding
    face_emb = np.zeros((512,), dtype=np.float32)
    face_emb[0] = 1.0

    # Face that is high quality
    hq_face = MockFace(
        bbox=(50, 50, 100, 100),
        det_score=0.99,
        pose=(0.0, 0.0, 0.0),
        embedding=face_emb
    )

    face_engine = MockFaceEngine([hq_face])
    yolo_engine = MockYoloEngine([])

    uow = UnitOfWork(session_factory)
    svc = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)

    # Run ingestion
    photo = svc.ingest_file(str(test_file))
    assert photo is not None

    # Verify that assignment has automatically created a Subcluster and Person
    session = session_factory()
    subs = session.query(Subcluster).all()
    assert len(subs) == 1
    assert subs[0].member_count == 1

    persons = session.query(Person).all()
    assert len(persons) == 1
    assert persons[0].display_name == f"Person_{subs[0].exemplar_face_ids}" # Based on format 'Person_{face_id}'

    # Check member linkage
    members = session.query(SubclusterMember).all()
    assert len(members) == 1
    session.close()
```

- [ ] **Step 2: Run test to verify failure**

Run: `pytest tests/test_ingestion_service.py::test_ingest_triggers_online_assignment -v`
Expected: FAIL (AssertionError: Subcluster count is 0 because ingestion does not assign faces yet).

- [ ] **Step 3: Update `ingest_file` in IngestionService**

Open `facevault/core/ingestion_service.py` and modify `ingest_file` to:
1. Import `load_active_subclusters_with_exemplars` and `assign_face_to_subclusters`.
2. Retrieve active subclusters from the database before face processing.
3. For each face record with a valid `embedding_id`, run the assignment logic.

```python
# Add imports in facevault/core/ingestion_service.py
from facevault.core.loader import load_active_subclusters_with_exemplars
from facevault.core.assignment import assign_face_to_subclusters

# Inside ingest_file() method, before committing, add:
            # 1. Load active subclusters and exemplar vectors
            active_subs = load_active_subclusters_with_exemplars(self.uow.session)

            # 2. Loop through face records to assign high-quality faces
            for face_record, f in zip(face_records, detected_faces):
                if face_record.embedding_id is not None:
                    assign_face_to_subclusters(
                        self.uow,
                        face_id=face_record.face_id,
                        embedding=f.embedding.astype(np.float32),
                        subclusters_with_exemplars=active_subs
                    )
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `pytest tests/test_ingestion_service.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add facevault/core/ingestion_service.py tests/test_ingestion_service.py
git commit -m "refactor: integrate online assignment workflow into photo ingestion service"
```

