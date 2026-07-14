import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.db.models import Base, Embedding, Face, ModelVersion, Photo
from facevault.infrastructure.vector_index import VectorIndex


def test_vector_index_filters_candidates_by_model_version():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    session.add_all([ModelVersion(model_version_id=1), ModelVersion(model_version_id=2)])
    p1 = Photo(file_path="one.jpg", file_hash="one", status="active")
    p2 = Photo(file_path="two.jpg", file_hash="two", status="active")
    session.add_all([p1, p2])
    session.flush()
    e1 = Embedding(vector=np.array([1, 0], dtype=np.float32).tobytes(), dim=2)
    e2 = Embedding(vector=np.array([1, 0], dtype=np.float32).tobytes(), dim=2)
    session.add_all([e1, e2])
    session.flush()
    session.add_all([
        Face(photo_id=p1.photo_id, embedding_id=e1.embedding_id, model_version_id=1),
        Face(photo_id=p2.photo_id, embedding_id=e2.embedding_id, model_version_id=2),
    ])
    session.commit()

    result = VectorIndex(session).search(np.array([1, 0], dtype=np.float32), top_k=20, model_version_id=1)
    assert [candidate.face_id for candidate in result] == [1]
