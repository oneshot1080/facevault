"""Version-isolated embedding migration with persisted progress."""

from __future__ import annotations

import json
import uuid
from datetime import datetime

import numpy as np

from facevault.db.models import BackgroundJob, Embedding, Face, ModelVersion


class ModelMigrationService:
    def __init__(self, session_factory, event_log_factory):
        self.session_factory = session_factory
        self.event_log_factory = event_log_factory

    def run(self, old_version_id: int, new_version_id: int, embedder) -> str:
        session = self.session_factory()
        job_id = str(uuid.uuid4())
        try:
            old_version = session.get(ModelVersion, old_version_id)
            new_version = session.get(ModelVersion, new_version_id)
            if old_version is None or new_version is None:
                raise ValueError("Both model versions must exist")
            faces = session.query(Face).filter(Face.model_version_id == old_version_id).all()
            session.add(BackgroundJob(
                job_id=job_id,
                job_type="model_migration",
                status="running",
                progress=0.0,
                payload_json=json.dumps({"old_version_id": old_version_id, "new_version_id": new_version_id}),
                started_at=datetime.utcnow(),
            ))
            old_version.deprecated_at = datetime.utcnow()
            new_version.activated_at = new_version.activated_at or datetime.utcnow()
            session.commit()
            event_log = self.event_log_factory(session)
            event_log.add_log(
                "model_migration_started", "system", "photo", 0,
                {"old_version_id": old_version_id, "new_version_id": new_version_id, "face_count": len(faces)},
                after_state={"job_id": job_id, "status": "running"},
            )
            session.commit()

            for index, face in enumerate(faces, start=1):
                embedding = session.get(Embedding, face.embedding_id)
                if embedding is None:
                    continue
                vector = np.frombuffer(embedding.vector, dtype=np.float32)
                migrated = np.asarray(embedder(vector), dtype=np.float32)
                migrated_embedding = Embedding(
                    vector=migrated.tobytes(),
                    dim=int(migrated.size),
                    model_version_id=new_version_id,
                )
                session.add(migrated_embedding)
                session.flush()
                face.embedding_id = migrated_embedding.embedding_id
                face.model_version_id = new_version_id
                job = session.get(BackgroundJob, job_id)
                job.progress = index / max(len(faces), 1)
                session.commit()

            job = session.get(BackgroundJob, job_id)
            job.status = "completed"
            job.progress = 1.0
            job.completed_at = datetime.utcnow()
            event_log.add_log(
                "model_migration_completed", "system", "photo", 0,
                {"old_version_id": old_version_id, "new_version_id": new_version_id, "face_count": len(faces)},
                after_state={"job_id": job_id, "status": "completed"},
            )
            session.commit()
            return job_id
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
