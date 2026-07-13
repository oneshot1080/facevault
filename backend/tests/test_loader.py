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
