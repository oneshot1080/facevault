# FaceVault Exemplar-set Online Assignment Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the Exemplar-set Online Assignment algorithm for incoming face embeddings, replacing the legacy centroid-based matching.

**Architecture:** Implement the mathematical details from section 5.2 of the spec. Each `Subcluster` will maintain up to 8 representative face embeddings (`exemplars`). Incoming face embeddings are compared using Cosine Distance against the exemplar sets. Assignments are dynamically thresholded using cluster variance or fall back to staging items.

**Tech Stack:** Python 3.11, numpy, SQLAlchemy, SQLite, pytest.

---

### Task 1: Dynamic Threshold Calculator

**Files:**
- Create: `facevault/core/threshold.py`
- Test: `tests/test_threshold.py`

- [ ] **Step 1: Write the failing test for threshold calculator**

```python
# tests/test_threshold.py
import pytest
from facevault.core.threshold import compute_accept_threshold

def test_cold_start_threshold():
    # Fewer members than MIN_N_FOR_DYNAMIC (5) -> should return DEFAULT_THRESHOLD
    thresh = compute_accept_threshold(member_count=3, intra_mean=0.2, intra_std=0.05)
    assert thresh == 0.32

def test_dynamic_threshold():
    # Enough members -> compute_accept_threshold = intra_mean - k * intra_std
    # intra_mean = 0.35, intra_std = 0.05, k = 1.5 -> 0.35 - 0.075 = 0.275
    thresh = compute_accept_threshold(member_count=10, intra_mean=0.35, intra_std=0.05, k=1.5)
    assert pytest.approx(thresh) == 0.275

def test_threshold_boundaries():
    # Should be bounded by FLOOR (0.20) and HARD_CEILING (0.42)
    thresh_low = compute_accept_threshold(member_count=10, intra_mean=0.1, intra_std=0.01)
    assert thresh_low == 0.20
    
    thresh_high = compute_accept_threshold(member_count=10, intra_mean=0.6, intra_std=0.01)
    assert thresh_high == 0.42
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_threshold.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/threshold.py

DEFAULT_THRESHOLD = 0.32
HARD_CEILING = 0.42
DEFAULT_THRESHOLD_FLOOR = 0.20
MIN_N_FOR_DYNAMIC = 5

def compute_accept_threshold(member_count: int, intra_mean: float, intra_std: float, k: float = 1.5) -> float:
    if member_count < MIN_N_FOR_DYNAMIC:
        return DEFAULT_THRESHOLD
    
    dynamic = intra_mean - k * intra_std
    return min(HARD_CEILING, max(DEFAULT_THRESHOLD_FLOOR, dynamic))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_threshold.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_threshold.py facevault/core/threshold.py
git commit -m "feat: implement dynamic threshold calculation for subclusters"
```

---

### Task 2: Exemplar-Set Diversity Selection

**Files:**
- Create: `facevault/core/exemplars.py`
- Test: `tests/test_exemplars.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_exemplars.py
import pytest
import numpy as np
from facevault.core.exemplars import update_exemplars

def test_exemplars_under_max_limit():
    exemplars = [np.array([1.0, 0.0]), np.array([0.0, 1.0])]
    new_vec = np.array([0.7, 0.7])
    
    updated = update_exemplars(exemplars, new_vec, max_exemplars=8)
    assert len(updated) == 3
    assert np.allclose(updated[-1], new_vec)

def test_exemplar_replacement_by_diversity():
    # If limit (e.g. 3) is reached, replace the least diverse exemplar
    ex1 = np.array([1.0, 0.0])
    ex2 = np.array([0.99, 0.01]) # Very redundant to ex1
    ex3 = np.array([0.0, 1.0])   # Outlier
    exemplars = [ex1, ex2, ex3]
    
    # New candidate vector
    new_vec = np.array([0.7, 0.7])
    
    updated = update_exemplars(exemplars, new_vec, max_exemplars=3)
    # The redundant ex2 (or ex1) should be replaced because replacing it maintains or increases diversity
    assert len(updated) == 3
    # Check that ex3 remains (it is the distinct outlier)
    assert any(np.allclose(x, ex3) for x in updated)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_exemplars.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/exemplars.py
import numpy as np

def cosine_distance(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 1.0
    return float(1.0 - np.dot(a, b) / (na * nb))

def diversity_gain(vec: np.ndarray, set_of_vecs: list[np.ndarray]) -> float:
    # Compute mean distance to other vectors in the set
    if not set_of_vecs:
        return 1.0
    return float(np.mean([cosine_distance(vec, other) for other in set_of_vecs]))

def update_exemplars(exemplars: list[np.ndarray], new_vec: np.ndarray, max_exemplars: int = 8) -> list[np.ndarray]:
    if len(exemplars) < max_exemplars:
        return exemplars + [new_vec]
    
    # Evaluate replacing each current exemplar
    best_set = list(exemplars)
    best_diversity = np.mean([diversity_gain(x, [y for y in exemplars if not np.array_equal(x, y)]) for x in exemplars])
    
    for i in range(len(exemplars)):
        temp_set = list(exemplars)
        temp_set[i] = new_vec
        
        # Calculate overall diversity of the temp set
        temp_diversity = np.mean([diversity_gain(x, [y for y in temp_set if not np.array_equal(x, y)]) for x in temp_set])
        if temp_diversity > best_diversity:
            best_diversity = temp_diversity
            best_set = temp_set
            
    return best_set
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_exemplars.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_exemplars.py facevault/core/exemplars.py
git commit -m "feat: implement exemplar set update and diversity selection"
```

---

### Task 3: Online Assignment Implementation

**Files:**
- Create: `facevault/core/assignment.py`
- Test: `tests/test_assignment.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_assignment.py
import pytest
import json
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, Subcluster, Person, StagingItem, EventLog, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.assignment import assign_face_to_subclusters

@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()

def test_assign_to_existing_subcluster(session_factory):
    uow = UnitOfWork(session_factory)
    
    # 1. Setup existing subcluster
    with uow:
        # Create a Person and a Subcluster with an exemplar
        person = Person(display_name="Test Person", status="active")
        uow.session.add(person)
        uow.session.flush()
        
        # Vector embedding of 512 dimensions (all zeros with one 1.0)
        vec = np.zeros(512, dtype=np.float32)
        vec[0] = 1.0
        
        sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([1]),
            centroid_vector=vec.tobytes(),
            member_count=1,
            intra_mean=0.1,
            intra_std=0.01,
            status="active"
        )
        uow.session.add(sub)
        uow.session.commit()

    # 2. Assign close embedding -> auto assign
    close_vec = np.zeros(512, dtype=np.float32)
    close_vec[0] = 0.99
    close_vec[1] = 0.01
    
    with uow:
        # Load subcluster and mock its exemplars
        sub_list = uow.session.query(Subcluster).all()
        # Mock the loaded exemplars list (we will map it in assign_face_to_subclusters)
        assign_face_to_subclusters(uow, face_id=2, embedding=close_vec, subclusters_with_exemplars=[(sub_list[0], [vec])])
        uow.commit()
        
    # Verify auto assignment
    session = session_factory()
    members = session.query(SubclusterMember).all()
    assert len(members) == 1
    assert members[0].face_id == 2
    assert members[0].assignment_method == "auto"
    
    # Verify EventLog entry
    logs = session.query(EventLog).filter_by(event_type="auto_assign_face").all()
    assert len(logs) == 1
    session.close()

def test_assign_to_staging_uncertain_face(session_factory):
    uow = UnitOfWork(session_factory)
    
    # Setup existing subcluster
    with uow:
        person = Person(display_name="Test Person", status="active")
        uow.session.add(person)
        uow.session.flush()
        
        vec = np.zeros(512, dtype=np.float32)
        vec[0] = 1.0
        
        sub = Subcluster(
            person_id=person.person_id,
            exemplar_face_ids=json.dumps([1]),
            centroid_vector=vec.tobytes(),
            member_count=1,
            intra_mean=0.1,
            intra_std=0.01,
            status="active"
        )
        uow.session.add(sub)
        uow.session.commit()

    # Dynamic threshold = 0.32 (since member_count < 5). Review margin is 0.08.
    # We want a distance in range (0.32, 0.40].
    # Cosine distance = 1 - cos(a,b). Let's design a vector with cosine distance = 0.35
    # cos(a,b) = 0.65.
    uncertain_vec = np.zeros(512, dtype=np.float32)
    uncertain_vec[0] = 0.65
    uncertain_vec[1] = np.sqrt(1 - 0.65**2)
    
    with uow:
        sub_list = uow.session.query(Subcluster).all()
        assign_face_to_subclusters(uow, face_id=3, embedding=uncertain_vec, subclusters_with_exemplars=[(sub_list[0], [vec])])
        uow.commit()
        
    # Verify staged item created
    session = session_factory()
    staged = session.query(StagingItem).all()
    assert len(staged) == 1
    assert staged[0].item_type == "uncertain_face"
    session.close()

def test_assign_new_subcluster(session_factory):
    uow = UnitOfWork(session_factory)
    
    new_vec = np.zeros(512, dtype=np.float32)
    new_vec[5] = 1.0
    
    with uow:
        assign_face_to_subclusters(uow, face_id=4, embedding=new_vec, subclusters_with_exemplars=[])
        uow.commit()
        
    # Verify new subcluster and person created
    session = session_factory()
    subclusters = session.query(Subcluster).all()
    assert len(subclusters) == 1
    assert subclusters[0].member_count == 1
    
    persons = session.query(Person).all()
    assert len(persons) == 1
    
    logs = session.query(EventLog).filter_by(event_type="new_subcluster_created").all()
    assert len(logs) == 1
    session.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_assignment.py -v`
Expected: FAIL (ModuleNotFoundError for `facevault.core.assignment`)

- [ ] **Step 3: Write minimal implementation**

```python
# facevault/core/assignment.py
import json
import numpy as np
from facevault.db.models import Subcluster, Person, StagingItem, SubclusterMember
from facevault.core.uow import UnitOfWork
from facevault.core.threshold import compute_accept_threshold
from facevault.core.exemplars import cosine_distance, update_exemplars

def assign_face_to_subclusters(
    uow: UnitOfWork,
    face_id: int,
    embedding: np.ndarray,
    subclusters_with_exemplars: list[tuple[Subcluster, list[np.ndarray]]],
    review_margin: float = 0.08,
    k: float = 1.5
):
    best_subcluster = None
    best_distance = 1.0
    
    # 1. Search for nearest exemplar among candidates
    for sub, exemplars in subclusters_with_exemplars:
        for ex in exemplars:
            dist = cosine_distance(embedding, ex)
            if dist < best_distance:
                best_distance = dist
                best_subcluster = sub
                
    if best_subcluster is not None:
        accept_thresh = compute_accept_threshold(
            best_subcluster.member_count,
            best_subcluster.intra_mean or 0.32,
            best_subcluster.intra_std or 0.0,
            k=k
        )
        review_thresh = accept_thresh + review_margin
        
        if best_distance <= accept_thresh:
            # Auto-assign
            member = SubclusterMember(
                subcluster_id=best_subcluster.subcluster_id,
                face_id=face_id,
                distance_to_nearest_exemplar=best_distance,
                assignment_method="auto"
            )
            uow.session.add(member)
            
            # Update subcluster exemplars
            current_ex_bytes = uow.session.query(Subcluster).filter_by(subcluster_id=best_subcluster.subcluster_id).first()
            # We need to rebuild list of vectors from list of exemplars (using update_exemplars)
            # Find the actual exemplar vectors mapping to best_subcluster
            for sub_obj, exemplars_list in subclusters_with_exemplars:
                if sub_obj.subcluster_id == best_subcluster.subcluster_id:
                    updated_exs = update_exemplars(exemplars_list, embedding)
                    # Write updated stats
                    best_subcluster.member_count += 1
                    best_subcluster.intra_mean = float(np.mean([cosine_distance(x, y) for x in updated_exs for y in updated_exs if not np.array_equal(x, y)])) if len(updated_exs) > 1 else 0.0
                    best_subcluster.intra_std = float(np.std([cosine_distance(x, y) for x in updated_exs for y in updated_exs if not np.array_equal(x, y)])) if len(updated_exs) > 1 else 0.0
                    break
                    
            uow.event_log.add_log(
                event_type="auto_assign_face",
                actor="system",
                target_type="face",
                target_id=face_id,
                trigger_reason={
                    "algorithm": "online_assignment",
                    "distance_to_nearest_exemplar": best_distance,
                    "accept_threshold_used": accept_thresh
                }
            )
            return
            
        elif best_distance <= review_thresh:
            # Uncertain -> Stage
            payload = {
                "face_id": face_id,
                "candidate_subcluster_id": best_subcluster.subcluster_id,
                "distance": best_distance
            }
            item = StagingItem(
                item_type="uncertain_face",
                payload_json=json.dumps(payload)
            )
            uow.session.add(item)
            
            uow.event_log.add_log(
                event_type="face_low_quality_staged",
                actor="system",
                target_type="face",
                target_id=face_id,
                trigger_reason={
                    "reason": "uncertain_face_review_margin",
                    "distance": best_distance,
                    "threshold": accept_thresh
                }
            )
            return

    # Create new subcluster & person (if best_subcluster is None or distance > review_thresh)
    new_person = Person(
        display_name=f"Person_{face_id}",
        status="active"
    )
    uow.session.add(new_person)
    uow.session.flush() # Populate new_person.person_id
    
    new_sub = Subcluster(
        person_id=new_person.person_id,
        exemplar_face_ids=json.dumps([face_id]),
        centroid_vector=embedding.tobytes(),
        member_count=1,
        intra_mean=0.0,
        intra_std=0.0,
        status="active"
    )
    uow.session.add(new_sub)
    uow.session.flush() # Populate new_sub.subcluster_id
    
    new_person.primary_subcluster_id = new_sub.subcluster_id
    
    member = SubclusterMember(
        subcluster_id=new_sub.subcluster_id,
        face_id=face_id,
        distance_to_nearest_exemplar=0.0,
        assignment_method="auto"
    )
    uow.session.add(member)
    
    uow.event_log.add_log(
        event_type="new_subcluster_created",
        actor="system",
        target_type="subcluster",
        target_id=new_sub.subcluster_id,
        trigger_reason={
            "reason": "no_matching_subcluster",
            "distance": best_distance if best_subcluster else 1.0
        }
    )
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `pytest tests/test_assignment.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_assignment.py facevault/core/assignment.py
git commit -m "feat: implement online assignment logic with dynamic thresholding and staging"
```
