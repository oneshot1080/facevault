import pytest
from datetime import datetime, timedelta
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


def test_candidate_set_includes_faces_since_last_refine_and_is_capped(session_factory):
    uow = UnitOfWork(session_factory)
    now = datetime.utcnow()
    with uow:
        uow.session.add_all([
            Face(face_id=20, created_at=now),
            Face(face_id=21, created_at=now - timedelta(days=2)),
        ])
        uow.session.commit()
    with uow:
        candidates = build_candidate_set(
            uow.session,
            since=now - timedelta(hours=1),
            max_batch=1,
        )
        assert len(candidates) <= 1
        assert 20 in candidates
