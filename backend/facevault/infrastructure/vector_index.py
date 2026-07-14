"""Model-version-isolated local vector search adapter."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from facevault.db.models import Embedding, Face


@dataclass(frozen=True)
class VectorCandidate:
    face_id: int
    distance: float
    model_version_id: int


class VectorIndex:
    """SQLite-compatible fallback with the same contract as sqlite-vec."""

    def __init__(self, session):
        self.session = session

    def search(self, vector: np.ndarray, top_k: int, model_version_id: int) -> list[VectorCandidate]:
        query = self.session.query(Face, Embedding).join(
            Embedding, Face.embedding_id == Embedding.embedding_id
        ).filter(Face.model_version_id == model_version_id)
        normalized = self._normalize(vector)
        candidates = []
        for face, embedding in query.all():
            stored = np.frombuffer(embedding.vector, dtype=np.float32)
            if stored.size != normalized.size:
                continue
            distance = float(1.0 - np.dot(normalized, self._normalize(stored)))
            candidates.append(VectorCandidate(face.face_id, distance, model_version_id))
        return sorted(candidates, key=lambda item: item.distance)[:max(0, top_k)]

    def search_ids(self, vector: np.ndarray, top_k: int, model_version_id: int | None = None) -> list[int]:
        if model_version_id is None:
            raise ValueError("model_version_id is required for version-isolated search")
        return [candidate.face_id for candidate in self.search(vector, top_k, model_version_id)]

    @staticmethod
    def _normalize(vector: np.ndarray) -> np.ndarray:
        value = np.asarray(vector, dtype=np.float32)
        norm = np.linalg.norm(value)
        return value if norm == 0 else value / norm
