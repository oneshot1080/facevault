import pytest
import json
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Base, ModelVersion, Subcluster, Face, Embedding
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


def test_load_subclusters_excludes_exemplars_from_other_model_versions(session_factory):
    uow = UnitOfWork(session_factory)
    old_vec = np.array([1.0, 0.0], dtype=np.float32)
    new_vec = np.array([0.0, 1.0], dtype=np.float32)

    with uow:
        old_version = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=2)
        new_version = ModelVersion(model_name="buffalo_l", version_tag="bgr-v1", dim=2)
        uow.session.add_all([old_version, new_version])
        uow.session.flush()
        new_model_version_id = new_version.model_version_id
        old_embedding = Embedding(vector=old_vec.tobytes(), dim=2, model_version_id=old_version.model_version_id)
        new_embedding = Embedding(vector=new_vec.tobytes(), dim=2, model_version_id=new_version.model_version_id)
        uow.session.add_all([old_embedding, new_embedding])
        uow.session.flush()
        old_face = Face(embedding_id=old_embedding.embedding_id, model_version_id=old_version.model_version_id)
        new_face = Face(embedding_id=new_embedding.embedding_id, model_version_id=new_version.model_version_id)
        uow.session.add_all([old_face, new_face])
        uow.session.flush()
        uow.session.add(Subcluster(
            exemplar_face_ids=json.dumps([old_face.face_id, new_face.face_id]), status="active"
        ))
        uow.session.commit()

    with uow:
        results = load_active_subclusters_with_exemplars(uow.session, new_model_version_id)

    assert len(results) == 1
    assert len(results[0][1]) == 1
    assert np.array_equal(results[0][1][0], new_vec)


def test_load_subclusters_excludes_embedding_version_mismatch(session_factory):
    uow = UnitOfWork(session_factory)
    vec = np.array([1.0, 0.0], dtype=np.float32)

    with uow:
        old_version = ModelVersion(model_name="buffalo_l", version_tag="latest", dim=2)
        new_version = ModelVersion(model_name="buffalo_l", version_tag="bgr-v1", dim=2)
        uow.session.add_all([old_version, new_version])
        uow.session.flush()
        embedding = Embedding(vector=vec.tobytes(), dim=2, model_version_id=old_version.model_version_id)
        uow.session.add(embedding)
        uow.session.flush()
        face = Face(embedding_id=embedding.embedding_id, model_version_id=new_version.model_version_id)
        uow.session.add(face)
        uow.session.flush()
        uow.session.add(Subcluster(exemplar_face_ids=json.dumps([face.face_id]), status="active"))
        uow.session.commit()
        new_model_version_id = new_version.model_version_id

    with uow:
        results = load_active_subclusters_with_exemplars(uow.session, new_model_version_id)

    assert results[0][1] == []
