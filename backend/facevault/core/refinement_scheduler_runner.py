"""Background runner connecting refinement policy to bounded refinement jobs."""

from __future__ import annotations

import logging
import threading

import numpy as np

from facevault.core.refinement_candidates import build_candidate_set
from facevault.core.refinement_scheduler import RefinementScheduler
from facevault.db.models import Embedding, Face, ModelVersion

logger = logging.getLogger(__name__)


class RefinementSchedulerRunner:
    """Poll the refinement policy and start at most one bounded job at a time."""

    def __init__(self, session_factory, refinement_service_factory,
                 scheduler: RefinementScheduler | None = None,
                 poll_interval: float = 60.0):
        self.session_factory = session_factory
        self.refinement_service_factory = refinement_service_factory
        self.scheduler = scheduler or RefinementScheduler()
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._run_lock = threading.Lock()

    def run_once(self, request_id: str | None = None) -> str | None:
        """Evaluate policy, collect candidates, and submit one job."""
        if not self._run_lock.acquire(blocking=False):
            return None
        session = self.session_factory()
        try:
            if not self.scheduler.should_trigger_session(session):
                return None
            active_model = session.query(ModelVersion).filter(
                ModelVersion.activated_at.isnot(None),
                ModelVersion.deprecated_at.is_(None),
            ).order_by(ModelVersion.activated_at.desc()).first()
            model_version_id = active_model.model_version_id if active_model else None
            candidate_ids = build_candidate_set(session, model_version_id=model_version_id)
            if not candidate_ids:
                return None
            query = session.query(Face, Embedding).join(
                Embedding, Face.embedding_id == Embedding.embedding_id
            ).filter(Face.face_id.in_(candidate_ids))
            if model_version_id is not None:
                query = query.filter(Face.model_version_id == model_version_id)
            embeddings = {
                face.face_id: np.frombuffer(embedding.vector, dtype=np.float32).copy()
                for face, embedding in query.all()
            }
        finally:
            session.close()
            self._run_lock.release()
        if not embeddings:
            return None
        return self.refinement_service_factory().run(embeddings, request_id=request_id)

    def start(self) -> "RefinementSchedulerRunner":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop,
                                         name="facevault-refinement-scheduler",
                                         daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("Scheduled refinement run failed")
            self._stop_event.wait(self.poll_interval)
