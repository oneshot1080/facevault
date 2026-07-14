import json

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.bulk_import_service import BulkImportService
from facevault.db.models import Base, EventLog, Face, Photo, StagingItem, Subcluster


def test_bulk_import_clusters_batch_without_online_assignment(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bulk.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    calls = []

    def detector(path):
        return [{"bbox": (0, 0, 10, 10), "confidence": 0.9, "quality": 0.9,
                 "embedding": np.array([1.0, 0.0], dtype=np.float32)}]

    def online_assignment(*args, **kwargs):
        calls.append((args, kwargs))

    service = BulkImportService(Session, detector=detector, online_assigner=online_assignment)
    paths = [str(tmp_path / "one.jpg"), str(tmp_path / "two.jpg")]
    for index, path in enumerate(paths):
        (tmp_path / path.split("\\")[-1]).write_bytes(f"fixture-{index}".encode())

    job_id = service.run(paths, "batch-1")

    with Session() as session:
        photos = session.query(Photo).filter_by(import_batch_id="batch-1").all()
        assert len(photos) == 2
        assert calls == []
        assert session.query(Face).count() == 2
        assert session.query(Subcluster).count() >= 1
        assert session.query(StagingItem).filter_by(item_type="bulk_import_onboarding").count() == session.query(Subcluster).count()
        events = session.query(EventLog).filter_by(event_type="bulk_import_clustered").all()
        assert len(events) == session.query(Subcluster).count()
        assert all(json.loads(event.after_state)["job_id"] == job_id for event in events)
