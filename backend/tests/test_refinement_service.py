import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.refinement_service import RefinementService
from facevault.db.models import BackgroundJob, Base


def test_refinement_service_persists_completed_job(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'refinement.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    service = RefinementService(Session)

    job_id = service.run({
        1: np.array([1.0, 0.0, 0.0]),
        2: np.array([0.99, 0.01, 0.0]),
        3: np.array([0.0, 1.0, 0.0]),
        4: np.array([0.01, 0.99, 0.0]),
    }, request_id="req-test")

    session = Session()
    job = session.get(BackgroundJob, job_id)
    assert job.status == "completed"
    assert job.progress == 1.0
    assert job.request_id == "req-test"
    session.close()
    engine.dispose()
