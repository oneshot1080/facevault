import json
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from facevault.core.event_log_repo import EventLogRepository
from facevault.core.model_migration_service import ModelMigrationService
from facevault.db.models import Base, Embedding, EventLog, Face, ModelVersion, BackgroundJob


def test_model_migration_reembeds_only_old_version(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    old = ModelVersion(model_name="arcface", version_tag="old", dim=2)
    new = ModelVersion(model_name="arcface", version_tag="new", dim=2)
    session.add_all([old, new])
    session.flush()
    embedding = Embedding(vector=np.array([1.0, 2.0], dtype=np.float32).tobytes(), dim=2)
    session.add(embedding)
    session.flush()
    face = Face(embedding_id=embedding.embedding_id, model_version_id=old.model_version_id)
    session.add(face)
    session.commit()
    old_id, new_id = old.model_version_id, new.model_version_id
    session.close()

    job_id = ModelMigrationService(Session, EventLogRepository).run(
        old_id, new_id, lambda vector: vector * 2
    )

    session = Session()
    migrated_face = session.query(Face).one()
    embeddings = session.query(Embedding).order_by(Embedding.embedding_id).all()
    migrated_embedding = embeddings[-1]
    job = session.get(BackgroundJob, job_id)
    assert migrated_face.model_version_id == new_id
    assert len(embeddings) == 2
    assert np.allclose(np.frombuffer(embeddings[0].vector, dtype=np.float32), [1.0, 2.0])
    assert migrated_embedding.model_version_id == new_id
    assert np.allclose(np.frombuffer(migrated_embedding.vector, dtype=np.float32), [2.0, 4.0])
    assert job.status == "completed"
    assert session.query(EventLog).filter_by(event_type="model_migration_completed").count() == 1
    session.close()
    engine.dispose()
