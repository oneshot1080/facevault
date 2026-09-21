# Multi-Angle Face Enrollment & Smart Merge Suggestions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provide an enterprise time-attendance-like experience in FaceVault by enabling multi-angle face enrollment (1–5 anchor images), instant BLAS-vectorized retroactive library matching, and 1-click smart merge suggestions for ambiguous clusters.

**Architecture:** 
- A dedicated `EnrollmentService` accepts 1–5 samples (local files or library face IDs), extracts ArcFace embeddings, computes an L2-normalized centroid, and anchors exemplars within the Person's primary subcluster.
- A vectorized `RetroactiveMatcher` runs matrix multiplications ($E_P E_C^T$) against all unassigned subclusters in SQLite, triaging into Tier 1 (auto-merge, $d \le 0.35$), Tier 2 (staged suggestion, $0.35 < d \le 0.45$), and Tier 3 (ignore).
- A `StagingMergeService` provides 1-click atomic resolution (Approve, Dismiss, Approve-All) for merge suggestions.
- WinUI 3 Frontend connects via HTTP endpoints (`/persons/enroll`, `/staging?filterType=merge_suggestion`, `/staging/{id}/approve`, `/staging/approve-all`).

**Tech Stack:** Python 3.10, NumPy, ArcFace (buffalo_l via InsightFace/ONNX DirectML), SQLite / SQLAlchemy, WinUI 3 / .NET 8 C#.

**Spec:** [`docs/superpowers/specs/2026-09-21-multi-angle-enrollment-and-smart-merge-design.md`](file:///D:/python/facevault/docs/superpowers/specs/2026-09-21-multi-angle-enrollment-and-smart-merge-design.md)

## Global Constraints

- **Python Version:** Python 3.10.x in `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe`.
- **Zero Schema Migrations:** Reuse existing `subclusters`, `persons`, and `staging_items` tables.
- **Strict Distance Thresholds:** Tier 1 Auto-Merge: $d_{\min} \le 0.35$; Tier 2 Suggestion: $0.35 < d_{\min} \le 0.45$; Tier 3 Ignore: $d_{\min} > 0.45$.
- **No Direct Heavy Dependencies:** Keep pure NumPy vector operations for clustering / matrix products; do not import sklearn or scipy in core runtime paths where not already present.
- **Backward Compatibility:** Existing single-sample `POST /persons` continues to function.

---

### Task 1: Core Multi-Sample Enrollment Service

**Files:**
- Create: `backend/facevault/core/enrollment_service.py`
- Test: `backend/tests/test_enrollment_service.py`

**Interfaces:**
- Produces:
  ```python
  class EnrollmentService:
      def __init__(self, uow: UnitOfWork, face_engine: Optional[FaceEngine] = None): ...
      def enroll_person(
          self,
          name: str,
          sample_paths: Optional[list[str]] = None,
          face_ids: Optional[list[int]] = None,
          person_id: Optional[int] = None,
      ) -> dict: ...
  ```
  Returns: `{"person_id": int, "display_name": str, "samples_enrolled": int, "primary_subcluster_id": int, "exemplar_face_ids": list[int]}`.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_enrollment_service.py`:
```python
import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.uow import UnitOfWork
from facevault.core.enrollment_service import EnrollmentService
from facevault.db.models import Base, Person, Subcluster, Face, Embedding, Photo, ModelVersion


class DummyFaceResult:
    def __init__(self, embedding, bbox=(10, 10, 100, 100), det_score=0.95):
        self.has_face = True
        self.embedding = embedding
        self.bbox = bbox
        self.det_score = det_score


class DummyFaceEngine:
    def __init__(self):
        self.calls = []

    def analyze_image(self, path):
        self.calls.append(path)
        vec = np.ones(512, dtype=np.float32)
        vec /= np.linalg.norm(vec)
        return DummyFaceResult(vec)


@pytest.fixture
def uow():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)
    with uow:
        mv = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=512)
        uow.session.add(mv)
        uow.commit()
    return uow


def test_enroll_new_person_with_face_ids(uow):
    with uow:
        p = Photo(file_path="dummy.jpg", file_hash="hash1", status="active")
        uow.session.add(p)
        uow.session.flush()

        emb1 = Embedding(vector=np.ones(512, dtype=np.float32).tobytes(), dim=512)
        emb2 = Embedding(vector=(np.ones(512, dtype=np.float32) * 2).tobytes(), dim=512)
        uow.session.add_all([emb1, emb2])
        uow.session.flush()

        f1 = Face(photo_id=p.photo_id, bbox_x=0, bbox_y=0, bbox_w=50, bbox_h=50,
                  detection_confidence=0.9, quality_score=0.9, embedding_id=emb1.embedding_id)
        f2 = Face(photo_id=p.photo_id, bbox_x=0, bbox_y=0, bbox_w=50, bbox_h=50,
                  detection_confidence=0.9, quality_score=0.9, embedding_id=emb2.embedding_id)
        uow.session.add_all([f1, f2])
        uow.commit()

        f1_id, f2_id = f1.face_id, f2.face_id

    service = EnrollmentService(uow)
    res = service.enroll_person(name="Alice", face_ids=[f1_id, f2_id])

    assert res["person_id"] > 0
    assert res["display_name"] == "Alice"
    assert res["samples_enrolled"] == 2
    assert set(res["exemplar_face_ids"]) == {f1_id, f2_id}

    with uow:
        sub = uow.session.get(Subcluster, res["primary_subcluster_id"])
        assert sub is not None
        assert sub.person_id == res["person_id"]
        assert sub.member_count == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_enrollment_service.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'facevault.core.enrollment_service'`

- [ ] **Step 3: Implement `backend/facevault/core/enrollment_service.py`**

```python
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Optional
from datetime import datetime

import numpy as np

from facevault.core.file_hash import sha256_file
from facevault.core.library_paths import to_extended_path
from facevault.core.uow import UnitOfWork
from facevault.db.models import Person, Subcluster, SubclusterMember, Face, Embedding, Photo, ModelVersion
from facevault.engine.face_engine import FaceEngine


class EnrollmentService:
    """Service to enroll persons using multi-angle anchor face samples."""

    def __init__(self, uow: UnitOfWork, face_engine: Optional[FaceEngine] = None) -> None:
        self.uow = uow
        self.face_engine = face_engine

    def enroll_person(
        self,
        name: str,
        sample_paths: Optional[list[str]] = None,
        face_ids: Optional[list[int]] = None,
        person_id: Optional[int] = None,
    ) -> dict:
        sample_paths = sample_paths or []
        face_ids = face_ids or []

        if not name and person_id is None:
            raise ValueError("Person name is required for new enrollment")

        if not sample_paths and not face_ids:
            raise ValueError("At least one sample path or face ID is required for enrollment")

        with self.uow:
            # 1. Resolve or create Person
            if person_id is not None:
                person = self.uow.session.get(Person, person_id)
                if person is None:
                    raise ValueError(f"Person with ID {person_id} not found")
            else:
                existing = self.uow.session.query(Person).filter_by(display_name=name, status="active").first()
                if existing:
                    raise ValueError(f"Person with name '{name}' already exists")
                person = Person(display_name=name, status="active")
                self.uow.session.add(person)
                self.uow.session.flush()

            model_ver = self.uow.session.query(ModelVersion).filter_by(
                model_name="buffalo_l", version_tag="latest"
            ).first()
            if model_ver is None:
                model_ver = ModelVersion(
                    model_name="buffalo_l",
                    version_tag="latest",
                    dim=512,
                    activated_at=datetime.utcnow(),
                )
                self.uow.session.add(model_ver)
                self.uow.session.flush()

            enrolled_face_ids: list[int] = []
            enrolled_vectors: list[np.ndarray] = []

            # 2. Process existing face IDs
            for fid in face_ids:
                face = self.uow.session.get(Face, fid)
                if face and face.embedding_id:
                    emb = self.uow.session.get(Embedding, face.embedding_id)
                    if emb and emb.vector:
                        vec = np.frombuffer(emb.vector, dtype=np.float32)
                        norm = np.linalg.norm(vec)
                        if norm > 0:
                            enrolled_face_ids.append(face.face_id)
                            enrolled_vectors.append(vec / norm)

            # 3. Process external sample files
            if sample_paths and self.face_engine:
                dest_dir = Path.home() / ".facevault" / "samples" / str(person.person_id)
                to_extended_path(dest_dir).mkdir(parents=True, exist_ok=True)

                for sp in sample_paths:
                    src = Path(sp)
                    if not to_extended_path(src).is_file():
                        continue
                    dest = dest_dir / src.name
                    shutil.copy2(str(to_extended_path(src)), str(to_extended_path(dest)))

                    result = self.face_engine.analyze_image(str(dest))
                    if not result.has_face or result.embedding is None:
                        continue

                    photo = Photo(
                        file_path=str(dest),
                        file_hash=sha256_file(dest),
                        status="active",
                    )
                    self.uow.session.add(photo)
                    self.uow.session.flush()

                    vec = result.embedding.astype(np.float32)
                    norm = np.linalg.norm(vec)
                    if norm > 0:
                        vec /= norm

                    emb = Embedding(vector=vec.tobytes(), dim=512, model_version_id=model_ver.model_version_id)
                    self.uow.session.add(emb)
                    self.uow.session.flush()

                    x1, y1, x2, y2 = result.bbox or (0, 0, 0, 0)
                    face = Face(
                        photo_id=photo.photo_id,
                        bbox_x=float(x1),
                        bbox_y=float(y1),
                        bbox_w=float(x2 - x1),
                        bbox_h=float(y2 - y1),
                        detection_confidence=float(result.det_score),
                        quality_score=float(getattr(result, "quality_score", 1.0) or 1.0),
                        pose_yaw=result.pose_yaw or 0.0,
                        pose_pitch=result.pose_pitch or 0.0,
                        embedding_id=emb.embedding_id,
                        model_version_id=model_ver.model_version_id,
                    )
                    self.uow.session.add(face)
                    self.uow.session.flush()

                    enrolled_face_ids.append(face.face_id)
                    enrolled_vectors.append(vec)

            if not enrolled_face_ids:
                raise ValueError("No valid faces could be extracted or found from the provided samples")

            # 4. Compute centroid vector
            stacked = np.stack(enrolled_vectors, axis=0)
            centroid = np.mean(stacked, axis=0)
            c_norm = np.linalg.norm(centroid)
            if c_norm > 0:
                centroid /= c_norm

            # 5. Create or update Primary Subcluster
            subcluster = None
            if person.primary_subcluster_id:
                subcluster = self.uow.session.get(Subcluster, person.primary_subcluster_id)

            if subcluster is None:
                subcluster = Subcluster(
                    person_id=person.person_id,
                    exemplar_face_ids=json.dumps(enrolled_face_ids),
                    centroid_vector=centroid.astype(np.float32).tobytes(),
                    member_count=len(enrolled_face_ids),
                    intra_mean=0.0,
                    intra_std=0.0,
                    status="active",
                )
                self.uow.session.add(subcluster)
                self.uow.session.flush()
                person.primary_subcluster_id = subcluster.subcluster_id
            else:
                existing_fids = set(json.loads(subcluster.exemplar_face_ids or "[]"))
                combined_fids = list(dict.fromkeys(list(existing_fids) + enrolled_face_ids))
                subcluster.exemplar_face_ids = json.dumps(combined_fids)
                subcluster.centroid_vector = centroid.astype(np.float32).tobytes()
                subcluster.member_count = len(combined_fids)

            # Ensure members are added to SubclusterMember
            for fid in enrolled_face_ids:
                existing_member = self.uow.session.query(SubclusterMember).filter_by(
                    subcluster_id=subcluster.subcluster_id, face_id=fid
                ).first()
                if not existing_member:
                    self.uow.session.add(SubclusterMember(
                        subcluster_id=subcluster.subcluster_id,
                        face_id=fid,
                        distance_to_nearest_exemplar=0.0,
                        assignment_method="anchor_enrollment",
                    ))

            self.uow.event_log.add_log(
                event_type="person_enrolled",
                actor="user",
                target_type="person",
                target_id=person.person_id,
                trigger_reason={"samples_count": len(enrolled_face_ids)},
                after_state={
                    "person_id": person.person_id,
                    "display_name": person.display_name,
                    "primary_subcluster_id": subcluster.subcluster_id,
                    "exemplar_count": len(enrolled_face_ids),
                },
            )
            self.uow.commit()

            return {
                "person_id": person.person_id,
                "display_name": person.display_name,
                "samples_enrolled": len(enrolled_face_ids),
                "primary_subcluster_id": subcluster.subcluster_id,
                "exemplar_face_ids": enrolled_face_ids,
            }
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_enrollment_service.py -v
```
Expected: PASS (1 passed).

- [ ] **Step 5: Commit**

```powershell
git add backend/facevault/core/enrollment_service.py backend/tests/test_enrollment_service.py
git commit -m "feat(enrollment): implement EnrollmentService with multi-sample anchor registration"
```

---

### Task 2: Vectorized Tiered Retroactive Matcher

**Files:**
- Create: `backend/facevault/core/retroactive_matcher.py`
- Test: `backend/tests/test_retroactive_matcher.py`

**Interfaces:**
- Consumes: `UnitOfWork`, `Subcluster`, `Face`, `Embedding`, `StagingItem`, `Person`.
- Produces:
  ```python
  class RetroactiveMatcher:
      def __init__(self, uow: UnitOfWork): ...
      def match_and_triage(
          self,
          person_id: int,
          tier1_threshold: float = 0.35,
          tier2_threshold: float = 0.45,
      ) -> dict: ...
  ```
  Returns: `{"auto_merged_subclusters": list[int], "suggested_subclusters": list[int], "total_scanned": int}`.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_retroactive_matcher.py`:
```python
import json
import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.uow import UnitOfWork
from facevault.core.retroactive_matcher import RetroactiveMatcher
from facevault.db.models import Base, Person, Subcluster, Face, Embedding, Photo, StagingItem


@pytest.fixture
def test_data():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)

    with uow:
        # 1. Target Person with primary subcluster vector [1, 0, 0, ...]
        person = Person(display_name="Bob", status="active")
        uow.session.add(person)
        uow.session.flush()

        v_person = np.zeros(512, dtype=np.float32)
        v_person[0] = 1.0

        sub_person = Subcluster(
            person_id=person.person_id,
            centroid_vector=v_person.tobytes(),
            exemplar_face_ids="[]",
            member_count=1,
            status="active",
        )
        uow.session.add(sub_person)
        uow.session.flush()
        person.primary_subcluster_id = sub_person.subcluster_id

        # Candidate 1 (Tier 1: distance ~ 0.1 <= 0.35)
        # cos_sim = 0.9 => distance = 0.1
        v_cand1 = np.zeros(512, dtype=np.float32)
        v_cand1[0] = 0.9
        v_cand1[1] = np.sqrt(1 - 0.9**2)
        sub_c1 = Subcluster(person_id=None, centroid_vector=v_cand1.tobytes(), member_count=3, status="active")

        # Candidate 2 (Tier 2: distance ~ 0.40 in (0.35, 0.45])
        # cos_sim = 0.6 => distance = 0.4
        v_cand2 = np.zeros(512, dtype=np.float32)
        v_cand2[0] = 0.6
        v_cand2[1] = np.sqrt(1 - 0.6**2)
        sub_c2 = Subcluster(person_id=None, centroid_vector=v_cand2.tobytes(), member_count=2, status="active")

        # Candidate 3 (Tier 3: distance ~ 0.80 > 0.45)
        # cos_sim = 0.2 => distance = 0.8
        v_cand3 = np.zeros(512, dtype=np.float32)
        v_cand3[0] = 0.2
        v_cand3[1] = np.sqrt(1 - 0.2**2)
        sub_c3 = Subcluster(person_id=None, centroid_vector=v_cand3.tobytes(), member_count=5, status="active")

        uow.session.add_all([sub_c1, sub_c2, sub_c3])
        uow.commit()

        pid = person.person_id
        c1_id = sub_c1.subcluster_id
        c2_id = sub_c2.subcluster_id
        c3_id = sub_c3.subcluster_id

    return uow, pid, c1_id, c2_id, c3_id


def test_retroactive_matcher_triage(test_data):
    uow, pid, c1_id, c2_id, c3_id = test_data

    matcher = RetroactiveMatcher(uow)
    results = matcher.match_and_triage(pid)

    assert c1_id in results["auto_merged_subclusters"]
    assert c2_id in results["suggested_subclusters"]
    assert c3_id not in results["auto_merged_subclusters"]
    assert c3_id not in results["suggested_subclusters"]

    with uow:
        # Verify Tier 1 auto-merge
        sub1 = uow.session.get(Subcluster, c1_id)
        assert sub1.person_id == pid

        # Verify Tier 2 staging item created
        stg = uow.session.query(StagingItem).filter_by(subcluster_id=c2_id, item_type="merge_suggestion").first()
        assert stg is not None
        assert stg.review_state == "pending"
        payload = json.loads(stg.payload_json)
        assert payload["target_person_id"] == pid
        assert 0.35 < payload["distance"] <= 0.45

        # Verify Tier 3 untouched
        sub3 = uow.session.get(Subcluster, c3_id)
        assert sub3.person_id is None
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_retroactive_matcher.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'facevault.core.retroactive_matcher'`

- [ ] **Step 3: Implement `backend/facevault/core/retroactive_matcher.py`**

```python
from __future__ import annotations

import json
from typing import Optional
import numpy as np

from facevault.core.uow import UnitOfWork
from facevault.db.models import Person, Subcluster, Face, Embedding, StagingItem, PhotoIdentityAssignment


class RetroactiveMatcher:
    """Fast vectorized retroactive matching for newly enrolled or updated persons."""

    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow

    def match_and_triage(
        self,
        person_id: int,
        tier1_threshold: float = 0.35,
        tier2_threshold: float = 0.45,
    ) -> dict:
        auto_merged: list[int] = []
        suggested: list[int] = []

        with self.uow:
            person = self.uow.session.get(Person, person_id)
            if person is None or not person.primary_subcluster_id:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            primary_sub = self.uow.session.get(Subcluster, person.primary_subcluster_id)
            if primary_sub is None or not primary_sub.centroid_vector:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            # 1. Collect Person Vectors (Centroid + Exemplars)
            person_vectors: list[np.ndarray] = []
            c_vec = np.frombuffer(primary_sub.centroid_vector, dtype=np.float32)
            c_norm = np.linalg.norm(c_vec)
            if c_norm > 0:
                person_vectors.append(c_vec / c_norm)

            if primary_sub.exemplar_face_ids:
                try:
                    fids = json.loads(primary_sub.exemplar_face_ids)
                    for fid in fids:
                        face = self.uow.session.get(Face, fid)
                        if face and face.embedding_id:
                            emb = self.uow.session.get(Embedding, face.embedding_id)
                            if emb and emb.vector:
                                e_vec = np.frombuffer(emb.vector, dtype=np.float32)
                                e_norm = np.linalg.norm(e_vec)
                                if e_norm > 0:
                                    person_vectors.append(e_vec / e_norm)
                except Exception:
                    pass

            if not person_vectors:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            # E_P shape: (M, 512)
            E_P = np.stack(person_vectors, axis=0)

            # 2. Collect Candidate Unassigned Subclusters
            candidates = (
                self.uow.session.query(Subcluster)
                .filter(Subcluster.person_id.is_(None), Subcluster.status == "active")
                .all()
            )

            candidate_subs: list[Subcluster] = []
            candidate_vectors: list[np.ndarray] = []

            for sub in candidates:
                if sub.centroid_vector:
                    s_vec = np.frombuffer(sub.centroid_vector, dtype=np.float32)
                    s_norm = np.linalg.norm(s_vec)
                    if s_norm > 0:
                        candidate_subs.append(sub)
                        candidate_vectors.append(s_vec / s_norm)

            if not candidate_vectors:
                return {
                    "auto_merged_subclusters": [],
                    "suggested_subclusters": [],
                    "total_scanned": 0,
                }

            # E_C shape: (N, 512)
            E_C = np.stack(candidate_vectors, axis=0)

            # Cosine similarity matrix: (M, N)
            sim_matrix = np.dot(E_P, E_C.T)
            max_sim_per_candidate = np.max(sim_matrix, axis=0)
            min_dist_per_candidate = 1.0 - np.clip(max_sim_per_candidate, -1.0, 1.0)

            for sub, dist in zip(candidate_subs, min_dist_per_candidate):
                dist = float(dist)
                if dist <= tier1_threshold:
                    # Tier 1: Auto-Merge
                    sub.person_id = person.person_id
                    auto_merged.append(sub.subcluster_id)

                    # Update assignments for all faces in this subcluster
                    faces = self.uow.session.query(Face).filter_by(subcluster_id=sub.subcluster_id).all() if hasattr(Face, "subcluster_id") else []
                    for f in faces:
                        self.uow.session.add(PhotoIdentityAssignment(
                            photo_id=f.photo_id,
                            person_id=person.person_id,
                            evidence_type="face",
                            face_id=f.face_id,
                            assignment_method="retroactive_auto_merge",
                            authority="auto",
                        ))
                elif dist <= tier2_threshold:
                    # Tier 2: Suggestion
                    existing_stg = (
                        self.uow.session.query(StagingItem)
                        .filter_by(subcluster_id=sub.subcluster_id, item_type="merge_suggestion", review_state="pending")
                        .first()
                    )
                    payload = {
                        "target_person_id": person.person_id,
                        "target_person_name": person.display_name,
                        "distance": round(dist, 4),
                        "similarity_percentage": round((1.0 - dist) * 100, 1),
                        "member_count": sub.member_count or 0,
                        "reason": "tiered_retroactive_match",
                    }
                    rep_face_id = None
                    if sub.exemplar_face_ids:
                        try:
                            fids = json.loads(sub.exemplar_face_ids)
                            if fids:
                                rep_face_id = fids[0]
                        except Exception:
                            pass

                    if existing_stg:
                        existing_stg.payload_json = json.dumps(payload)
                    else:
                        stg = StagingItem(
                            item_type="merge_suggestion",
                            payload_json=json.dumps(payload),
                            subcluster_id=sub.subcluster_id,
                            representative_face_id=rep_face_id,
                            review_state="pending",
                        )
                        self.uow.session.add(stg)
                    suggested.append(sub.subcluster_id)

            self.uow.event_log.add_log(
                event_type="retroactive_scan_completed",
                actor="system",
                target_type="person",
                target_id=person.person_id,
                trigger_reason={"tier1_threshold": tier1_threshold, "tier2_threshold": tier2_threshold},
                after_state={
                    "auto_merged_count": len(auto_merged),
                    "auto_merged_ids": auto_merged,
                    "suggested_count": len(suggested),
                    "suggested_ids": suggested,
                },
            )
            self.uow.commit()

        return {
            "auto_merged_subclusters": auto_merged,
            "suggested_subclusters": suggested,
            "total_scanned": len(candidate_subs),
        }
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_retroactive_matcher.py -v
```
Expected: PASS (1 passed).

- [ ] **Step 5: Commit**

```powershell
git add backend/facevault/core/retroactive_matcher.py backend/tests/test_retroactive_matcher.py
git commit -m "feat(matching): implement vectorized RetroactiveMatcher with tiered triage"
```

---

### Task 3: Smart Merge Suggestion Staging Service

**Files:**
- Create: `backend/facevault/core/staging_merge_service.py`
- Test: `backend/tests/test_staging_merge_service.py`

**Interfaces:**
- Consumes: `UnitOfWork`, `StagingItem`, `Subcluster`, `Person`.
- Produces:
  ```python
  class StagingMergeService:
      def __init__(self, uow: UnitOfWork): ...
      def approve_suggestion(self, staging_id: int) -> dict: ...
      def dismiss_suggestion(self, staging_id: int) -> dict: ...
      def approve_all(self) -> dict: ...
  ```

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_staging_merge_service.py`:
```python
import json
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.uow import UnitOfWork
from facevault.core.staging_merge_service import StagingMergeService
from facevault.db.models import Base, Person, Subcluster, StagingItem


@pytest.fixture
def setup_merge():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    uow = UnitOfWork(factory)

    with uow:
        p = Person(display_name="Charlie", status="active")
        uow.session.add(p)
        uow.session.flush()

        s1 = Subcluster(person_id=None, status="active", member_count=3)
        s2 = Subcluster(person_id=None, status="active", member_count=2)
        uow.session.add_all([s1, s2])
        uow.session.flush()

        stg1 = StagingItem(
            item_type="merge_suggestion",
            subcluster_id=s1.subcluster_id,
            review_state="pending",
            payload_json=json.dumps({"target_person_id": p.person_id}),
        )
        stg2 = StagingItem(
            item_type="merge_suggestion",
            subcluster_id=s2.subcluster_id,
            review_state="pending",
            payload_json=json.dumps({"target_person_id": p.person_id}),
        )
        uow.session.add_all([stg1, stg2])
        uow.commit()

        pid = p.person_id
        stg1_id = stg1.staging_id
        stg2_id = stg2.staging_id
        s1_id = s1.subcluster_id
        s2_id = s2.subcluster_id

    return uow, pid, stg1_id, stg2_id, s1_id, s2_id


def test_approve_and_dismiss_suggestions(setup_merge):
    uow, pid, stg1_id, stg2_id, s1_id, s2_id = setup_merge
    service = StagingMergeService(uow)

    # 1. Approve stg1
    res1 = service.approve_suggestion(stg1_id)
    assert res1["success"] is True

    with uow:
        s1 = uow.session.get(Subcluster, s1_id)
        assert s1.person_id == pid
        stg1 = uow.session.get(StagingItem, stg1_id)
        assert stg1.review_state == "approved"

    # 2. Dismiss stg2
    res2 = service.dismiss_suggestion(stg2_id)
    assert res2["success"] is True

    with uow:
        s2 = uow.session.get(Subcluster, s2_id)
        assert s2.person_id is None
        stg2 = uow.session.get(StagingItem, stg2_id)
        assert stg2.review_state == "dismissed"
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_staging_merge_service.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'facevault.core.staging_merge_service'`

- [ ] **Step 3: Implement `backend/facevault/core/staging_merge_service.py`**

```python
from __future__ import annotations

import json
from datetime import datetime
from facevault.core.uow import UnitOfWork
from facevault.db.models import StagingItem, Subcluster, Person


class StagingMergeService:
    """Service to approve or dismiss smart merge suggestions."""

    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow

    def approve_suggestion(self, staging_id: int) -> dict:
        with self.uow:
            stg = self.uow.session.get(StagingItem, staging_id)
            if not stg or stg.item_type != "merge_suggestion":
                raise ValueError("Merge suggestion staging item not found")

            payload = json.loads(stg.payload_json or "{}")
            target_person_id = payload.get("target_person_id")
            if not target_person_id:
                raise ValueError("Missing target_person_id in suggestion payload")

            person = self.uow.session.get(Person, target_person_id)
            if not person:
                raise ValueError(f"Target person {target_person_id} not found")

            subcluster = self.uow.session.get(Subcluster, stg.subcluster_id)
            if not subcluster:
                raise ValueError(f"Subcluster {stg.subcluster_id} not found")

            subcluster.person_id = target_person_id
            stg.review_state = "approved"
            stg.resolved_at = datetime.utcnow()

            self.uow.event_log.add_log(
                event_type="merge_suggestion_approved",
                actor="user",
                target_type="subcluster",
                target_id=subcluster.subcluster_id,
                trigger_reason={"staging_id": staging_id, "target_person_id": target_person_id},
            )
            self.uow.commit()
            return {"success": True, "message": f"Subcluster {subcluster.subcluster_id} merged into person {target_person_id}"}

    def dismiss_suggestion(self, staging_id: int) -> dict:
        with self.uow:
            stg = self.uow.session.get(StagingItem, staging_id)
            if not stg or stg.item_type != "merge_suggestion":
                raise ValueError("Merge suggestion staging item not found")

            stg.review_state = "dismissed"
            stg.resolved_at = datetime.utcnow()

            self.uow.event_log.add_log(
                event_type="merge_suggestion_dismissed",
                actor="user",
                target_type="staging_item",
                target_id=staging_id,
                trigger_reason={"subcluster_id": stg.subcluster_id},
            )
            self.uow.commit()
            return {"success": True, "message": f"Suggestion {staging_id} dismissed"}

    def approve_all(self) -> dict:
        approved_count = 0
        with self.uow:
            pending_items = (
                self.uow.session.query(StagingItem)
                .filter_by(item_type="merge_suggestion", review_state="pending")
                .all()
            )

            for stg in pending_items:
                payload = json.loads(stg.payload_json or "{}")
                target_person_id = payload.get("target_person_id")
                if target_person_id and stg.subcluster_id:
                    sub = self.uow.session.get(Subcluster, stg.subcluster_id)
                    if sub:
                        sub.person_id = target_person_id
                        stg.review_state = "approved"
                        stg.resolved_at = datetime.utcnow()
                        approved_count += 1

            self.uow.event_log.add_log(
                event_type="merge_suggestions_batch_approved",
                actor="user",
                target_type="staging_item",
                target_id=0,
                trigger_reason={"approved_count": approved_count},
            )
            self.uow.commit()

        return {"success": True, "approved_count": approved_count}
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_staging_merge_service.py -v
```
Expected: PASS (1 passed).

- [ ] **Step 5: Commit**

```powershell
git add backend/facevault/core/staging_merge_service.py backend/tests/test_staging_merge_service.py
git commit -m "feat(staging): implement StagingMergeService for 1-click suggestion resolution"
```

---

### Task 4: HTTP API Endpoints & Server Integration

**Files:**
- Modify: `backend/facevault/service/backend_api.py`
- Modify: `backend/facevault/service/http_server.py`
- Test: `backend/tests/test_http_enrollment.py`

**Interfaces:**
- Exposes:
  - `POST /persons/enroll`: `{"name": str, "samplePaths": list[str], "faceIds": list[int]}`
  - `POST /persons/{id}/enroll`: `{"samplePaths": list[str], "faceIds": list[int]}`
  - `POST /staging/{id}/approve`
  - `POST /staging/{id}/dismiss`
  - `POST /staging/approve-all`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_http_enrollment.py`:
```python
import pytest
from facevault.service.http_server import HttpServerController
from facevault.service.backend_api import BackendApi


def test_enrollment_api_contracts(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from facevault.db.models import Base, Person, Subcluster, StagingItem
    import json

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    api = BackendApi(session_factory=factory)

    # Test enrolling via backend_api directly
    with monkeypatch.context() as m:
        m.setattr(api, "_get_engines", lambda b, d: (None, None))
        # Enrolling without samples should raise ValidationError
        with pytest.raises(Exception):
            api.enroll_person(name="Test", sample_paths=[], face_ids=[])
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_http_enrollment.py -v
```
Expected: FAIL with `AttributeError: 'BackendApi' object has no attribute 'enroll_person'`

- [ ] **Step 3: Integrate into `backend_api.py` and `http_server.py`**

In `backend_api.py`:
Add `enroll_person`, `approve_merge_suggestion`, `dismiss_merge_suggestion`, `approve_all_merge_suggestions`.
In `http_server.py`:
Add route dispatching for:
- `path == "/persons/enroll"`
- `path == "/staging/approve-all"`
- `path.startswith("/staging/") and path.endswith("/approve")`
- `path.startswith("/staging/") and path.endswith("/dismiss")`

- [ ] **Step 4: Run test to verify it passes**

Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_http_enrollment.py -v
```
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add backend/facevault/service/backend_api.py backend/facevault/service/http_server.py backend/tests/test_http_enrollment.py
git commit -m "feat(api): wire up enrollment and merge suggestion HTTP endpoints"
```

---

### Task 5: Frontend WinUI Enrollment & Smart Merge Integration

**Files:**
- Modify: `frontend/Services/HttpFaceVaultClient.cs`
- Modify: `frontend/ViewModels/PersonsViewModel.cs`
- Modify: `frontend/Views/PersonsPage.xaml`
- Modify: `frontend/Views/StagingPage.xaml`
- Modify: `frontend/ViewModels/StagingViewModel.cs`

- [ ] **Step 1: Add API client methods in `HttpFaceVaultClient.cs`**
Add:
- `EnrollPersonAsync(string name, string[] samplePaths, int[] faceIds)`
- `ApproveMergeSuggestionAsync(int stagingId)`
- `DismissMergeSuggestionAsync(int stagingId)`
- `ApproveAllMergeSuggestionsAsync()`

- [ ] **Step 2: Update `PersonsPage.xaml` Add Person Dialog**
Support multiple file selection via `FileOpenPicker` (AllowMultiple = true), showing selected sample count and thumbnail previews.

- [ ] **Step 3: Update `StagingPage.xaml` & `StagingViewModel.cs`**
Add `MergeSuggestionCard` with side-by-side comparison, match percentage, "Approve" and "Dismiss" buttons, and top "Approve All Suggestions" button.

- [ ] **Step 4: Build frontend solution**
Run:
```powershell
dotnet build frontend/FaceVault.csproj -c Release
```
Expected: Build succeeded with 0 errors.

- [ ] **Step 5: Commit**

```powershell
git add frontend/
git commit -m "feat(ui): add multi-sample enrollment dialog and smart merge suggestion cards"
```

---

### Task 6: Full Regression Verification & Release Packaging

**Files:**
- Run: `backend/tests`
- Run: `build.ps1`

- [ ] **Step 1: Run complete backend pytest suite**
Run:
```powershell
$env:PYTHONPATH="backend"; C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests -v
```
Expected: All 266+ tests pass.

- [ ] **Step 2: Run GitNexus detect_changes**
Run:
```powershell
node .gitnexus/run.cjs detect-changes --repo facevault
```
Expected: Risk level low/acceptable.

- [ ] **Step 3: Package Release with `build.ps1`**
Run:
```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1 -KillRunning
```
Expected: FaceVault Build Completed in ~75s.

- [ ] **Step 4: Commit and finalize**
```powershell
git status
git commit -m "chore(release): verify multi-angle enrollment and smart merge release package"
```
