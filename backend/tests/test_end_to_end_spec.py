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
    StagingItem,
    Subcluster,
    SubclusterMember,
)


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
    image = np.full((100, 100, 3), 180, dtype=np.uint8)
    cv2.imwrite(str(first), image)
    cv2.imwrite(str(second), image - 10)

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
