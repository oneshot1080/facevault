import json
from types import SimpleNamespace

import cv2
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.event_log_repo import EventLogRepository
from facevault.core.ingestion_service import IngestionService
from facevault.core.refinement_candidates import build_candidate_set
from facevault.core.refinement_service import RefinementService
from facevault.core.undo_service import UndoService
from facevault.core.uow import UnitOfWork
from facevault.db.models import (
    BackgroundJob,
    Base,
    EventLog,
    Face,
    Embedding,
    Person,
    Photo,
    PhotoIdentityAssignment,
    PhotoLocation,
    StagingItem,
    Subcluster,
    SubclusterMember,
)
from facevault.core.library_paths import is_forbidden_path, managed_scan_exclusions


class FakeFaceEngine:
    def __init__(self, vector):
        self.vector = vector

    def detect_faces(self, image):
        return [SimpleNamespace(
            bbox=np.array([10, 10, 90, 90], dtype=np.float32),
            det_score=0.95,
            embedding=self.vector,
            pose=(0.0, 0.0),
        )]


def test_ingest_refine_merge_and_undo_flow(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'e2e.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    image1 = np.random.RandomState(42).randint(0, 256, (100, 100, 3), dtype=np.uint8)
    image2 = np.random.RandomState(43).randint(0, 256, (100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(first), image1)
    cv2.imwrite(str(second), image2)

    for path, vector in ((first, np.array([1.0, 0.0], dtype=np.float32)),
                         (second, np.array([0.0, 1.0], dtype=np.float32))):
        uow = UnitOfWork(Session)
        IngestionService(uow, face_engine=FakeFaceEngine(vector)).ingest_file(str(path), batch_id="e2e")

    with Session() as session:
        assert session.query(Face).count() == 2
        # Initial ingestion keeps unmatched faces in unidentified groups.
        assert session.query(Person).count() == 0
        candidates = build_candidate_set(session, since=None, max_batch=5000)
        embeddings = {
            face.face_id: np.frombuffer(session.get(Embedding, face.embedding_id).vector, dtype=np.float32)
            for face in session.query(Face).all()
        }
        assert candidates

    job_id = RefinementService(Session).run(embeddings, request_id="e2e-request")
    with Session() as session:
        # Refinement only generates suggestions; unresolved groups stay staged
        # until the user explicitly creates a person.
        assert session.query(EventLog).filter_by(event_type="new_subcluster_created").count() == 0
        assert session.query(Person).count() == 0
        assert session.get(BackgroundJob, job_id).status == "completed"
        unresolved = (
            session.query(Subcluster)
            .filter_by(person_id=None, status="unidentified")
            .all()
        )
        assert len(unresolved) == 2
        unresolved_ids = {sub.subcluster_id for sub in unresolved}
        memberships = session.query(SubclusterMember).all()
        assert len(memberships) == 2
        assert {membership.subcluster_id for membership in memberships} == unresolved_ids
        staging = session.query(StagingItem).filter_by(item_type="unidentified_group").all()
        assert len(staging) == 2
        assert {json.loads(item.payload_json)["subcluster_id"] for item in staging} == unresolved_ids
        # Simulate explicit user resolution before exercising merge/undo.
        person = Person(display_name="Resolved", status="active")
        session.add(person)
        session.flush()
        event = EventLog(
            event_type="person_merge_confirmed",
            actor="user",
            target_type="person",
            target_id=person.person_id,
            before_state=json.dumps({"status": "active"}),
            after_state=json.dumps({"status": "merged"}),
            trigger_reason=json.dumps({"reason": "e2e"}),
            batch_id="e2e-merge",
        )
        person.status = "merged"
        session.add(event)
        session.commit()
        UndoService(session, EventLogRepository(session)).undo_batch("e2e-merge")
        session.commit()
        assert session.get(Person, person.person_id).status == "active"


def test_end_to_end_library_invariants(tmp_path):
    """Verify core library completion invariants: locations, authority, and boundaries."""
    engine = create_engine(f"sqlite:///{tmp_path / 'invariants.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    library = tmp_path / "library"
    library.mkdir(parents=True, exist_ok=True)

    with Session() as session:
        # Invariant 1: Human-readable display-name folders
        nhung = Person(display_name="Nhung", status="active")
        ha = Person(display_name="Ha", status="active")
        session.add_all([nhung, ha])
        session.flush()

        # Invariant 2: One logical media record with multiple physical locations
        photo = Photo(
            file_path=str(library / "Nhung" / "group.jpg"),
            file_hash="group_hash_123",
            status="active",
        )
        session.add(photo)
        session.flush()

        loc_canonical = PhotoLocation(
            photo_id=photo.photo_id,
            person_id=nhung.person_id,
            path=str(library / "Nhung" / "group.jpg"),
            role="canonical",
            content_hash="group_hash_123",
        )
        loc_copy = PhotoLocation(
            photo_id=photo.photo_id,
            person_id=ha.person_id,
            path=str(library / "Ha" / "group.jpg"),
            role="person_copy",
            content_hash="group_hash_123",
        )
        session.add_all([loc_canonical, loc_copy])

        # Invariant 3: Manual assignment authority
        manual_assign = PhotoIdentityAssignment(
            photo_id=photo.photo_id,
            person_id=nhung.person_id,
            evidence_type="manual",
            assignment_method="user_confirmed",
            authority="manual",
        )
        session.add(manual_assign)
        session.commit()

        assert session.query(Photo).filter_by(file_hash="group_hash_123").count() == 1
        assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 2
        assert session.query(PhotoIdentityAssignment).filter_by(photo_id=photo.photo_id, authority="manual").count() == 1

        # Invariant 4: Managed exclusions include active persons and system folders
        exclusions = managed_scan_exclusions(session, library)
        assert library / "Nhung" in exclusions
        assert library / "Ha" in exclusions
        assert library / "DoNot_Scan" in exclusions
        assert library / "Unknown" in exclusions
        assert library / "No_Face" in exclusions

    # Invariant 5: Hard DoNot_Scan boundary
    assert is_forbidden_path(library / "DoNot_Scan", library)
    assert is_forbidden_path(library / "DoNot_Scan" / "secret.jpg", library)
    assert not is_forbidden_path(library / "Nhung" / "group.jpg", library)
