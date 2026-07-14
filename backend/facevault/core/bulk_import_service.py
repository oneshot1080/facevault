"""Batch cold-start import that is isolated from online assignment."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np

from facevault.core.event_log_repo import EventLogRepository
from facevault.core.refinement_runner import run_hdbscan_refinement
from facevault.db.models import (
    BackgroundJob,
    Embedding,
    Face,
    Photo,
    StagingItem,
    Subcluster,
    SubclusterMember,
)


class BulkImportService:
    """Detect/embed all files first, then cluster only within this import batch."""

    def __init__(self, session_factory, detector=None, embedder=None, online_assigner=None):
        self.session_factory = session_factory
        self.detector = detector
        self.embedder = embedder
        self.online_assigner = online_assigner

    @staticmethod
    def _file_hash(path: str) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def run(self, paths, import_batch_id: str) -> str:
        job_id = str(uuid.uuid4())
        session = self.session_factory()
        try:
            job = BackgroundJob(
                job_id=job_id,
                job_type="bulk_import",
                status="running",
                progress=0.0,
                payload_json=json.dumps({"import_batch_id": import_batch_id}),
                started_at=datetime.utcnow(),
            )
            session.add(job)
            session.flush()
            face_vectors: dict[int, np.ndarray] = {}
            photo_ids = []

            for path in paths:
                file_hash = self._file_hash(path)
                photo = Photo(
                    file_path=str(path),
                    file_hash=file_hash,
                    import_batch_id=import_batch_id,
                    status="active",
                )
                session.add(photo)
                session.flush()
                photo_ids.append(photo.photo_id)

                detections = self.detector(path) if self.detector else []
                for detection in detections:
                    vector = np.asarray(
                        detection.get("embedding")
                        if detection.get("embedding") is not None
                        else self.embedder(path, detection),
                        dtype=np.float32,
                    )
                    embedding = Embedding(vector=vector.tobytes(), dim=int(vector.size))
                    session.add(embedding)
                    session.flush()
                    x1, y1, x2, y2 = detection["bbox"]
                    face = Face(
                        photo_id=photo.photo_id,
                        bbox_x=float(x1),
                        bbox_y=float(y1),
                        bbox_w=float(x2 - x1),
                        bbox_h=float(y2 - y1),
                        detection_confidence=float(detection.get("confidence", 0.0)),
                        quality_score=float(detection.get("quality", 0.0)),
                        embedding_id=embedding.embedding_id,
                    )
                    session.add(face)
                    session.flush()
                    face_vectors[face.face_id] = vector

            clusters = run_hdbscan_refinement(face_vectors)
            event_log = EventLogRepository(session)
            for cluster in clusters:
                vectors = [face_vectors[face_id] for face_id in cluster]
                centroid = np.mean(np.vstack(vectors), axis=0).astype(np.float32)
                subcluster = Subcluster(
                    person_id=None,
                    exemplar_face_ids=json.dumps(sorted(cluster)[:8]),
                    centroid_vector=centroid.tobytes(),
                    member_count=len(cluster),
                    intra_mean=0.0,
                    intra_std=0.0,
                    status="inactive",
                )
                session.add(subcluster)
                session.flush()
                for face_id in cluster:
                    session.add(SubclusterMember(
                        subcluster_id=subcluster.subcluster_id,
                        face_id=face_id,
                        assignment_method="bulk_import",
                    ))
                session.add(StagingItem(
                    item_type="bulk_import_onboarding",
                    payload_json=json.dumps({
                        "import_batch_id": import_batch_id,
                        "subcluster_id": subcluster.subcluster_id,
                        "face_ids": sorted(cluster),
                        "requires_person_assignment": True,
                    }),
                ))
                event_log.add_log(
                    "bulk_import_clustered",
                    "system",
                    "subcluster",
                    subcluster.subcluster_id,
                    {"reason": "bulk_cold_start", "import_batch_id": import_batch_id},
                    after_state={"job_id": job_id, "face_ids": sorted(cluster)},
                    batch_id=import_batch_id,
                )

            job.status = "completed"
            job.progress = 1.0
            job.completed_at = datetime.utcnow()
            session.commit()
            return job_id
        except Exception as exc:
            session.rollback()
            job = session.get(BackgroundJob, job_id)
            if job is not None:
                job.status = "failed"
                job.error_message = str(exc)
                job.completed_at = datetime.utcnow()
                session.commit()
            raise
        finally:
            session.close()
