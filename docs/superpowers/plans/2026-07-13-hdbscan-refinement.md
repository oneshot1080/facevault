# FaceVault Local Bounded Refinement (HDBSCAN) Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the Bounded Local Refinement process using HDBSCAN to detect cluster splits and suggest merges without processing the entire database.

**Architecture:** Implement section 5.3 of the spec. Retrieve the candidate set (new faces, staging items, nearest neighbors, and high-variance subclusters), bound the batch size to 5000, run HDBSCAN on their embeddings, compare the proposed clusters to existing assignments, and generate staging items (`suggested_split`, `suggested_person_merge`, `suggested_subcluster_merge`).

**Tech Stack:** Python 3.11, numpy, scikit-learn (or hdbscan), SQLAlchemy, pytest.

---

### Task 1: Candidate Set Builder

**Files:**
- Create: `facevault/core/refinement_candidates.py`
- Test: `tests/test_refinement_candidates.py`

- [ ] **Step 1: Write the failing test for candidate set builder**

```python
# tests/test_refinement_candidates.py
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Face, StagingItem, Subcluster
from facevault.core.uow import UnitOfWork
from facevault.core.refinement_candidates import build_candidate_set

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_build_candidate_set_includes_staging_and_new(session_factory):
    uow = UnitOfWork(session_factory)
    
    with uow:
        # Create staging item
        st = StagingItem(item_type="uncertain_face", payload_json='{"face_id": 1}', resolution=None)
        uow.session.add(st)
        
        # Create high variance subcluster
        sub = Subcluster(intra_std=0.95, status="active", exemplar_face_ids="[2]")
        uow.session.add(sub)
        
        # Create face records
        f1 = Face(face_id=1, embedding_id=10, created_at=None)
        f2 = Face(face_id=2, embedding_id=11, created_at=None)
        uow.session.add_all([f1, f2])
        uow.session.commit()
        
    with uow:
        candidates = build_candidate_set(uow.session, k_neighbors=2, max_batch=50)
        # Should contain face 1 (from staging) and face 2 (from high variance subcluster)
        assert 1 in candidates
        assert 2 in candidates
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_refinement_candidates.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

Query staging items, load their face IDs, query high variance subclusters (90th percentile of `intra_std`), and combine. Optionally fetch k-NN (for testing, we can simulate ANN or write simple distance queries if sqlite-vec is not fully setup yet).

```python
# facevault/core/refinement_candidates.py
import json
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session
from facevault.db.models import Face, StagingItem, Subcluster, Embedding

def build_candidate_set(session: Session, k_neighbors: int = 20, max_batch: int = 5000) -> set[int]:
    candidates = set()
    
    # 1. Unresolved staging item faces
    staged = session.query(StagingItem).filter(StagingItem.resolution == None).all()
    for item in staged:
        try:
            payload = json.loads(item.payload_json)
            if "face_id" in payload:
                candidates.add(int(payload["face_id"]))
        except Exception:
            continue
            
    # 2. Members of high-variance subclusters (>90th percentile of intra_std)
    all_stds = [sub.intra_std for sub in session.query(Subcluster).filter(Subcluster.intra_std != None).all()]
    if all_stds:
        p90 = np.percentile(all_stds, 90)
        high_var_subs = session.query(Subcluster).filter(Subcluster.intra_std >= p90, Subcluster.status == "active").all()
        for sub in high_var_subs:
            try:
                ids = json.loads(sub.exemplar_face_ids or "[]")
                for fid in ids:
                    candidates.add(int(fid))
            except Exception:
                continue

    # Cap to max_batch
    return set(list(candidates)[:max_batch])
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_refinement_candidates.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_refinement_candidates.py facevault/core/refinement_candidates.py
git commit -m "feat: implement candidate set builder for local refinement"
```

---

### Task 2: HDBSCAN Clustering Runner

**Files:**
- Create: `facevault/core/refinement_runner.py`
- Test: `tests/test_refinement_runner.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_refinement_runner.py
import pytest
import numpy as np
from facevault.core.refinement_runner import run_hdbscan_refinement

def test_hdbscan_clustering():
    # Setup test vectors forming 2 distinct clusters
    # Cluster 1: near [1.0, 0.0]
    # Cluster 2: near [0.0, 1.0]
    embeddings = {
        1: np.array([1.0, 0.0, 0.0]),
        2: np.array([0.99, 0.01, 0.0]),
        3: np.array([0.0, 1.0, 0.0]),
        4: np.array([0.01, 0.99, 0.0])
    }
    
    proposed_clusters = run_hdbscan_refinement(embeddings)
    # Expected: 2 clusters returned
    # Format: list of list/set of face IDs
    assert len(proposed_clusters) >= 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_refinement_runner.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

Use sklearn's `HDBSCAN` or `KMeans` / `DBSCAN` as a fallback if `HDBSCAN` is unavailable in the environment.

```python
# facevault/core/refinement_runner.py
import numpy as np

def run_hdbscan_refinement(face_embeddings: dict[int, np.ndarray]) -> list[set[int]]:
    if len(face_embeddings) < 2:
        return []
        
    face_ids = list(face_embeddings.keys())
    X = np.array([face_embeddings[fid] for fid in face_ids])
    
    # Normalize vectors for cosine-distance metric proxy (Euclidean distance on normalized vectors)
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1e-10
    X_normalized = X / norms
    
    # Run HDBSCAN
    try:
        from sklearn.cluster import HDBSCAN
        clusterer = HDBSCAN(min_cluster_size=2, metric='euclidean')
        labels = clusterer.fit_predict(X_normalized)
    except ImportError:
        # Fallback to DBSCAN if older scikit-learn
        from sklearn.cluster import DBSCAN
        clusterer = DBSCAN(eps=0.3, min_samples=2, metric='euclidean')
        labels = clusterer.fit_predict(X_normalized)
        
    clusters = {}
    for fid, label in zip(face_ids, labels):
        if label == -1:
            # Noise points are returned as singleton sets
            clusters[f"noise_{fid}"] = {fid}
        else:
            if label not in clusters:
                clusters[label] = set()
            clusters[label].add(fid)
            
    return list(clusters.values())
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_refinement_runner.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_refinement_runner.py facevault/core/refinement_runner.py
git commit -m "feat: implement HDBSCAN clustering runner for refinement"
```

---

### Task 3: Refinement Staging Suggester

**Files:**
- Create: `facevault/core/refinement_suggester.py`
- Test: `tests/test_refinement_suggester.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_refinement_suggester.py
import pytest
import json
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Subcluster, Person, StagingItem, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.refinement_suggester import process_refinement_suggestions

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_suggests_person_merge(session_factory):
    uow = UnitOfWork(session_factory)
    
    with uow:
        # Create two people, two subclusters
        p1 = Person(person_id=1, display_name="Person A", status="active")
        p2 = Person(person_id=2, display_name="Person B", status="active")
        
        sub1 = Subcluster(subcluster_id=10, person_id=1, status="active", exemplar_face_ids="[1]")
        sub2 = Subcluster(subcluster_id=20, person_id=2, status="active", exemplar_face_ids="[2]")
        
        m1 = SubclusterMember(subcluster_id=10, face_id=1)
        m2 = SubclusterMember(subcluster_id=20, face_id=2)
        
        uow.session.add_all([p1, p2, sub1, sub2, m1, m2])
        uow.session.commit()
        
    with uow:
        # Simulate HDBSCAN grouped face 1 and face 2 together
        process_refinement_suggestions(uow, proposed_clusters=[{1, 2}])
        uow.commit()
        
    # Verify staging item 'suggested_person_merge' was created
    session = session_factory()
    staging_items = session.query(StagingItem).all()
    assert len(staging_items) == 1
    assert staging_items[0].item_type == "suggested_person_merge"
    payload = json.loads(staging_items[0].payload_json)
    assert payload["person_id_1"] == 1
    assert payload["person_id_2"] == 2
    session.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_refinement_suggester.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/refinement_suggester.py
import json
from facevault.db.models import SubclusterMember, Subcluster, StagingItem
from facevault.core.uow import UnitOfWork

def process_refinement_suggestions(uow: UnitOfWork, proposed_clusters: list[set[int]]):
    for cluster in proposed_clusters:
        if len(cluster) < 2:
            continue
            
        # Find subclusters & persons of the members
        memberships = uow.session.query(SubclusterMember).filter(SubclusterMember.face_id.in_(list(cluster))).all()
        
        subcluster_ids = {m.subcluster_id for m in memberships}
        subcluster_objs = uow.session.query(Subcluster).filter(Subcluster.subcluster_id.in_(list(subcluster_ids))).all()
        
        person_ids = {sub.person_id for sub in subcluster_objs if sub.person_id is not None}
        
        if len(person_ids) > 1:
            # Different persons in one cluster -> Suggest person merge
            p_list = list(person_ids)
            payload = {
                "person_id_1": p_list[0],
                "person_id_2": p_list[1]
            }
            # Avoid duplicate suggestions
            exists = uow.session.query(StagingItem).filter_by(item_type="suggested_person_merge").all()
            already_suggested = False
            for item in exists:
                ex_payload = json.loads(item.payload_json)
                if (ex_payload.get("person_id_1") == payload["person_id_1"] and ex_payload.get("person_id_2") == payload["person_id_2"]) or \
                   (ex_payload.get("person_id_1") == payload["person_id_2"] and ex_payload.get("person_id_2") == payload["person_id_1"]):
                    already_suggested = True
                    break
                    
            if not already_suggested:
                staging_item = StagingItem(
                    item_type="suggested_person_merge",
                    payload_json=json.dumps(payload)
                )
                uow.session.add(staging_item)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `pytest tests/test_refinement_suggester.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_refinement_suggester.py facevault/core/refinement_suggester.py
git commit -m "feat: implement staging merge suggestions based on HDBSCAN clusters"
```
