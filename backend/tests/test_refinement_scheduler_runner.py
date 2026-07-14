import json

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.refinement_scheduler_runner import RefinementSchedulerRunner
from facevault.db.models import Base, Embedding, Face, Photo, StagingItem


class FakeRefinementService:
    def __init__(self):
        self.received = None

    def run(self, embeddings, request_id=None):
        self.received = (embeddings, request_id)
        return "job-1"


def test_scheduler_runner_starts_bounded_refinement_job(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'scheduler.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    photo = Photo(file_path="photo.jpg", file_hash="hash", status="active")
    session.add(photo)
    session.flush()
    embedding = Embedding(vector=np.array([1, 0], dtype=np.float32).tobytes(), dim=2)
    session.add(embedding)
    session.flush()
    face = Face(photo_id=photo.photo_id, embedding_id=embedding.embedding_id)
    session.add(face)
    session.flush()
    session.add(StagingItem(item_type="uncertain_face", payload_json=json.dumps({"face_id": face.face_id})))
    session.commit()
    service = FakeRefinementService()

    result = RefinementSchedulerRunner(Session, lambda: service).run_once("request-1")

    assert result == "job-1"
    assert service.received[0][face.face_id].tolist() == [1.0, 0.0]
    assert service.received[1] == "request-1"
