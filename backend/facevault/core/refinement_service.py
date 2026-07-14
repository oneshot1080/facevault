"""Bounded refinement orchestration and persisted background job state."""

from __future__ import annotations

import uuid
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

import numpy as np

from facevault.core.refinement_runner import run_hdbscan_refinement
from facevault.core.refinement_suggester import process_refinement_suggestions
from facevault.db.models import BackgroundJob


def _cluster_embeddings(face_embeddings: dict[int, np.ndarray]):
    return run_hdbscan_refinement(face_embeddings)


class RefinementService:
    def __init__(self, session_factory, max_workers: int = 2):
        self.session_factory = session_factory
        self.max_workers = max_workers

    def run(self, face_embeddings: dict[int, np.ndarray], request_id: str | None = None) -> str:
        job_id = str(uuid.uuid4())
        session = self.session_factory()
        session.add(BackgroundJob(
            job_id=job_id,
            job_type="refinement",
            status="running",
            progress=0.0,
            payload_json='{"candidate_count": %d}' % len(face_embeddings),
            request_id=request_id,
            started_at=datetime.utcnow(),
        ))
        session.commit()
        session.close()

        try:
            with ProcessPoolExecutor(max_workers=self.max_workers) as executor:
                proposed_clusters = executor.submit(_cluster_embeddings, face_embeddings).result()
            session = self.session_factory()
            try:
                from facevault.core.uow import UnitOfWork
                uow = UnitOfWork(self.session_factory)
                with uow:
                    process_refinement_suggestions(uow, proposed_clusters)
                    job = uow.session.get(BackgroundJob, job_id)
                    job.status = "completed"
                    job.progress = 1.0
                    job.completed_at = datetime.utcnow()
                    uow.commit()
            finally:
                session.close()
        except Exception as exc:
            session = self.session_factory()
            try:
                job = session.get(BackgroundJob, job_id)
                job.status = "failed"
                job.error_message = str(exc)
                job.completed_at = datetime.utcnow()
                session.commit()
            finally:
                session.close()
            raise
        return job_id
