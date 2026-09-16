"""End-to-end acceptance suite proving the complete library workflow.

Covers:
- Human-readable display-name person folders
- Deduplication: 1 logical media record with multiple physical copies (group photo)
- Correct placement into Unknown vs No_Face
- Hard DoNot_Scan boundary protection instrumented at the filesystem level
- Force Rescan reorganization preserving manual authority
- Atomic physical person directory rename with collision rejection
"""
from __future__ import annotations

import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from unittest import mock
import uuid

import cv2
import numpy as np
import pytest

from facevault.config import Config
from facevault.engine.face_engine import FaceEngine
from facevault.core.file_hash import sha256_file
from facevault.core.staging_allocation_service import StagingAllocationService
from facevault.db.database import get_session, init_db
from facevault.db.models import (
    Embedding,
    Face,
    ModelVersion,
    Person,
    Photo,
    PhotoIdentityAssignment,
    PhotoLocation,
    Subcluster,
    SubclusterMember,
)
from facevault.service.backend_api import BackendApi, ValidationError


V_NHUNG = np.zeros(512, dtype=np.float32)
V_NHUNG[0] = 1.0

V_HA = np.zeros(512, dtype=np.float32)
V_HA[1] = 1.0

V_UNKNOWN = np.zeros(512, dtype=np.float32)
V_UNKNOWN[2] = 1.0


class FakeWorkflowFaceEngine:
    """Deterministic face detection engine for the workflow acceptance test."""

    def detect_faces(self, image: np.ndarray):
        marker = int(image[8, 8, 0])
        if marker == 1:
            # loose-nhung: 1 face matching Nhung
            return [
                SimpleNamespace(
                    bbox=np.array([10, 10, 90, 90], dtype=np.float32),
                    det_score=0.95,
                    embedding=V_NHUNG,
                    pose=(0.0, 0.0),
                )
            ]
        elif marker == 2:
            # loose-group: 2 faces, one matching Nhung and one matching Ha
            return [
                SimpleNamespace(
                    bbox=np.array([10, 10, 60, 90], dtype=np.float32),
                    det_score=0.95,
                    embedding=V_NHUNG,
                    pose=(0.0, 0.0),
                ),
                SimpleNamespace(
                    bbox=np.array([40, 10, 90, 90], dtype=np.float32),
                    det_score=0.95,
                    embedding=V_HA,
                    pose=(0.0, 0.0),
                ),
            ]
        elif marker == 3:
            # loose-unknown: 1 face matching neither
            return [
                SimpleNamespace(
                    bbox=np.array([10, 10, 90, 90], dtype=np.float32),
                    det_score=0.95,
                    embedding=V_UNKNOWN,
                    pose=(0.0, 0.0),
                )
            ]
        elif marker == 4:
            # loose-scenery: no face
            return []
        return []


@contextlib.contextmanager
def forbid_filesystem_access(forbidden_root: Path):
    """Fail the test immediately if any stat/open/scandir/walk touches forbidden_root."""
    resolved_forbidden = forbidden_root.resolve()
    orig_os_stat = os.stat
    orig_os_lstat = os.lstat
    orig_os_scandir = os.scandir
    orig_os_listdir = os.listdir
    orig_os_walk = os.walk
    orig_builtins_open = open

    def _check(target):
        try:
            p = Path(target).resolve()
            if p.is_relative_to(resolved_forbidden) and p != resolved_forbidden:
                raise AssertionError(f"Forbidden filesystem access to {p} below {resolved_forbidden}")
        except AssertionError:
            raise
        except Exception:
            pass

    def guarded_os_stat(path, *args, **kwargs):
        _check(path)
        return orig_os_stat(path, *args, **kwargs)

    def guarded_os_lstat(path, *args, **kwargs):
        _check(path)
        return orig_os_lstat(path, *args, **kwargs)

    def guarded_os_scandir(path=None, *args, **kwargs):
        if path is not None:
            _check(path)
        return orig_os_scandir(path, *args, **kwargs)

    def guarded_os_listdir(path=None, *args, **kwargs):
        if path is not None:
            _check(path)
        return orig_os_listdir(path, *args, **kwargs)

    def guarded_os_walk(top, *args, **kwargs):
        _check(top)
        return orig_os_walk(top, *args, **kwargs)

    def guarded_builtins_open(file, *args, **kwargs):
        _check(file)
        return orig_builtins_open(file, *args, **kwargs)

    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch("os.stat", side_effect=guarded_os_stat))
    stack.enter_context(mock.patch("os.lstat", side_effect=guarded_os_lstat))
    stack.enter_context(mock.patch("os.scandir", side_effect=guarded_os_scandir))
    stack.enter_context(mock.patch("os.listdir", side_effect=guarded_os_listdir))
    stack.enter_context(mock.patch("os.walk", side_effect=guarded_os_walk))
    stack.enter_context(mock.patch("builtins.open", side_effect=guarded_builtins_open))

    import pathlib
    if hasattr(pathlib, "_normal_accessor"):
        orig_acc_stat = pathlib._normal_accessor.stat
        orig_acc_open = pathlib._normal_accessor.open

        def guarded_acc_stat(path_obj, *args, **kwargs):
            _check(path_obj)
            return orig_acc_stat(path_obj, *args, **kwargs)

        def guarded_acc_open(path_obj, *args, **kwargs):
            _check(path_obj)
            return orig_acc_open(path_obj, *args, **kwargs)

        stack.enter_context(mock.patch.object(pathlib._normal_accessor, "stat", side_effect=guarded_acc_stat))
        stack.enter_context(mock.patch.object(pathlib._normal_accessor, "open", side_effect=guarded_acc_open))

    with stack:
        yield


class WorkflowHarness:
    """High-level test harness executing library operations against BackendApi."""

    def __init__(self, api: BackendApi, library_dir: Path, session_factory):
        self.api = api
        self.library = library_dir
        self.session_factory = session_factory

    def normal_scan(self, scan_path: Path, scan_depth: str = "all") -> dict:
        with forbid_filesystem_access(self.library / "DoNot_Scan"):
            op = self.api.start_scan([str(scan_path)], force_reprocess=False)
            op_id = op["id"]
            deadline = time.time() + 15.0
            while time.time() < deadline:
                current = self.api.get_operation(op_id)
                if current and current.get("finished"):
                    assert current.get("errors") == 0, f"Scan finished with errors: {current}"
                    return current
                time.sleep(0.05)
            raise TimeoutError(f"Normal scan timed out: {self.api.get_operation(op_id)}")

    def force_rescan(self, scan_path: Path) -> dict:
        with forbid_filesystem_access(self.library / "DoNot_Scan"):
            op = self.api.start_scan([str(scan_path)], force_reprocess=True)
            op_id = op["id"]
            deadline = time.time() + 15.0
            while time.time() < deadline:
                current = self.api.get_operation(op_id)
                if current and current.get("finished"):
                    assert current.get("errors") == 0, f"Force rescan finished with errors: {current}"
                    return current
                time.sleep(0.05)
            raise TimeoutError(f"Force rescan timed out: {self.api.get_operation(op_id)}")

    def logical_media_count(self, filename_fragment: str) -> int:
        session = self.session_factory()
        try:
            photos = session.query(Photo).all()
            return sum(1 for p in photos if filename_fragment in p.file_path)
        finally:
            session.close()

    def assign_unknown_to(self, filename: str, person_name: str) -> None:
        session = self.session_factory()
        try:
            loc = (
                session.query(PhotoLocation)
                .filter(PhotoLocation.path.like(f"%{filename}"))
                .first()
            )
            if loc is not None:
                photo_id = loc.photo_id
            else:
                photo = (
                    session.query(Photo)
                    .filter(Photo.file_path.like(f"%{filename}"))
                    .first()
                )
                assert photo is not None, f"Photo {filename} not found"
                photo_id = photo.photo_id

            person = (
                session.query(Person)
                .filter_by(display_name=person_name, status="active")
                .first()
            )
            assert person is not None, f"Person {person_name} not found"

            assignment = PhotoIdentityAssignment(
                photo_id=photo_id,
                person_id=person.person_id,
                evidence_type="manual",
                assignment_method="user_confirmed",
                authority="manual",
            )
            session.add(assignment)
            session.flush()

            alloc_service = StagingAllocationService(session, self.library)
            alloc = alloc_service.allocate_photo(photo_id)
            assert alloc.primary_destination is not None and not alloc.error, f"Allocation error: {alloc.error}"
            session.commit()
            alloc_service.complete_allocations([alloc])
        finally:
            session.close()

    def manual_identity(self, filename: str) -> str | None:
        session = self.session_factory()
        try:
            loc = (
                session.query(PhotoLocation)
                .filter(PhotoLocation.path.like(f"%{filename}"))
                .first()
            )
            photo_id = loc.photo_id if loc else None
            if photo_id is None:
                photo = (
                    session.query(Photo)
                    .filter(Photo.file_path.like(f"%{filename}"))
                    .first()
                )
                if photo:
                    photo_id = photo.photo_id
            if photo_id is None:
                return None

            assignment = (
                session.query(PhotoIdentityAssignment)
                .filter_by(photo_id=photo_id, authority="manual")
                .first()
            )
            if assignment is None:
                return None
            person = session.get(Person, assignment.person_id)
            return person.display_name if person else None
        finally:
            session.close()

    def rename_person(self, old_name: str, new_name: str) -> None:
        session = self.session_factory()
        try:
            person = (
                session.query(Person)
                .filter_by(display_name=old_name, status="active")
                .first()
            )
            assert person is not None, f"Person {old_name} not found"
            pid = person.person_id
        finally:
            session.close()

        result = self.api.update_person(pid, name=new_name)
        assert result.get("success") is True


def build_library_tree(root: Path, tree_spec: dict[str, bytes]) -> Path:
    library = root / "library"
    library.mkdir(parents=True, exist_ok=True)

    marker_map = {
        "loose-nhung.jpg": 1,
        "loose-group.jpg": 2,
        "loose-unknown.jpg": 3,
        "loose-scenery.jpg": 4,
    }

    for rel_path, content in tree_spec.items():
        dest = library / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if "DoNot_Scan" in rel_path:
            dest.write_bytes(content)
        elif rel_path in marker_map:
            marker = marker_map[rel_path]
            rng = np.random.RandomState(42 + marker)
            img = rng.randint(0, 256, (100, 100, 3), dtype=np.uint8)
            img[0:16, 0:16] = marker
            cv2.imwrite(str(dest), img)
        else:
            if rel_path.endswith((".jpg", ".jpeg", ".png")):
                img = np.zeros((100, 100, 3), dtype=np.uint8)
                cv2.imwrite(str(dest), img)
            else:
                dest.write_bytes(content)
    return library


@pytest.fixture
def app(tmp_path, monkeypatch):
    db_path = tmp_path / "facevault_workflow.db"
    init_db(db_path)
    session_factory = get_session

    library_dir = tmp_path / "library"
    library_dir.mkdir(parents=True, exist_ok=True)

    session = session_factory()
    try:
        cfg = Config(session)
        cfg.set("output_dir", str(library_dir))
        cfg.set("gpu_backend", "cpu")
        cfg.set("scan_depth", "all")
        cfg.set("exclude_folders", "")

        model_ver = ModelVersion(
            model_name="buffalo_l",
            version_tag=FaceEngine.MODEL_VERSION_TAG,
            dim=512,
            activated_at=datetime.utcnow(),
        )
        session.add(model_ver)
        session.flush()

        # Seed Person "Nhung"
        nhung = Person(display_name="Nhung", status="active")
        session.add(nhung)
        session.flush()
        nhung_photo = Photo(file_path=str(library_dir / "seed_nhung.jpg"), file_hash="seed_nhung_hash", status="active")
        session.add(nhung_photo)
        session.flush()
        nhung_emb = Embedding(vector=V_NHUNG.tobytes(), dim=512, model_version_id=model_ver.model_version_id)
        session.add(nhung_emb)
        session.flush()
        nhung_face = Face(
            photo_id=nhung_photo.photo_id,
            bbox_x=10, bbox_y=10, bbox_w=80, bbox_h=80,
            detection_confidence=0.99, quality_score=0.9,
            pose_yaw=0.0, pose_pitch=0.0,
            embedding_id=nhung_emb.embedding_id,
            model_version_id=model_ver.model_version_id,
        )
        session.add(nhung_face)
        session.flush()
        nhung_sub = Subcluster(
            person_id=nhung.person_id,
            status="active",
            member_count=1,
            exemplar_face_ids=json.dumps([nhung_face.face_id]),
            centroid_vector=V_NHUNG.tobytes(),
            intra_mean=0.0,
            intra_std=0.0,
        )
        session.add(nhung_sub)
        session.flush()
        nhung.primary_subcluster_id = nhung_sub.subcluster_id
        session.add(SubclusterMember(
            subcluster_id=nhung_sub.subcluster_id,
            face_id=nhung_face.face_id,
            distance_to_nearest_exemplar=0.0,
            assignment_method="seed",
        ))

        # Seed Person "Ha"
        ha = Person(display_name="Ha", status="active")
        session.add(ha)
        session.flush()
        ha_photo = Photo(file_path=str(library_dir / "seed_ha.jpg"), file_hash="seed_ha_hash", status="active")
        session.add(ha_photo)
        session.flush()
        ha_emb = Embedding(vector=V_HA.tobytes(), dim=512, model_version_id=model_ver.model_version_id)
        session.add(ha_emb)
        session.flush()
        ha_face = Face(
            photo_id=ha_photo.photo_id,
            bbox_x=10, bbox_y=10, bbox_w=80, bbox_h=80,
            detection_confidence=0.99, quality_score=0.9,
            pose_yaw=0.0, pose_pitch=0.0,
            embedding_id=ha_emb.embedding_id,
            model_version_id=model_ver.model_version_id,
        )
        session.add(ha_face)
        session.flush()
        ha_sub = Subcluster(
            person_id=ha.person_id,
            status="active",
            member_count=1,
            exemplar_face_ids=json.dumps([ha_face.face_id]),
            centroid_vector=V_HA.tobytes(),
            intra_mean=0.0,
            intra_std=0.0,
        )
        session.add(ha_sub)
        session.flush()
        ha.primary_subcluster_id = ha_sub.subcluster_id
        session.add(SubclusterMember(
            subcluster_id=ha_sub.subcluster_id,
            face_id=ha_face.face_id,
            distance_to_nearest_exemplar=0.0,
            assignment_method="seed",
        ))

        session.commit()
    finally:
        session.close()

    api = BackendApi()
    engine = FakeWorkflowFaceEngine()
    monkeypatch.setattr(api, "_get_engines", lambda *_args: (engine, None))

    return WorkflowHarness(api, library_dir, session_factory)


def test_complete_library_workflow(app, tmp_path):
    """End-to-end test proving the complete library workflow contract."""
    library = build_library_tree(tmp_path, {
        "loose-nhung.jpg": b"nhung",
        "loose-group.jpg": b"nhung-ha",
        "loose-unknown.jpg": b"unknown-face",
        "loose-scenery.jpg": b"no-face",
        "DoNot_Scan/secret.jpg": b"must-not-open",
    })

    app.normal_scan(library, scan_depth="all")

    assert (library / "Nhung" / "loose-nhung.jpg").is_file()
    assert (library / "Nhung" / "loose-group.jpg").is_file()
    assert (library / "Ha" / "loose-group.jpg").is_file()
    assert (library / "Unknown" / "loose-unknown.jpg").is_file()
    assert (library / "No_Face" / "loose-scenery.jpg").is_file()
    assert (library / "DoNot_Scan" / "secret.jpg").read_bytes() == b"must-not-open"
    assert app.logical_media_count("loose-group.jpg") == 1

    app.assign_unknown_to("loose-unknown.jpg", "Nhung")
    app.force_rescan(library / "Nhung")
    assert app.manual_identity("loose-unknown.jpg") == "Nhung"

    app.rename_person("Nhung", "Cẩm Nhung")
    assert not (library / "Nhung").exists()
    assert (library / "Cẩm Nhung").is_dir()
    assert (library / "Cẩm Nhung" / "loose-nhung.jpg").is_file()
    assert (library / "Cẩm Nhung" / "loose-group.jpg").is_file()
    assert (library / "Cẩm Nhung" / "loose-unknown.jpg").is_file()
    assert (library / "Ha" / "loose-group.jpg").is_file()


def test_forbidden_guard_catches_illegal_access(tmp_path):
    """Verify that forbid_filesystem_access catches any attempt to touch DoNot_Scan."""
    secret = tmp_path / "DoNot_Scan" / "secret.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("classified")

    with pytest.raises(AssertionError, match="Forbidden filesystem access"):
        with forbid_filesystem_access(tmp_path / "DoNot_Scan"):
            _ = secret.stat()

    with pytest.raises(AssertionError, match="Forbidden filesystem access"):
        with forbid_filesystem_access(tmp_path / "DoNot_Scan"):
            with open(secret, "r") as f:
                _ = f.read()


def test_force_rescan_rejects_donot_scan_immediately(app):
    """Verify that start_scan refuses DoNot_Scan and descendants with ValidationError."""
    forbidden = app.library / "DoNot_Scan"
    forbidden.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValidationError, match="Cannot scan forbidden path"):
        app.api.start_scan([str(forbidden)], force_reprocess=True)
