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
        self._sqlite_vec = self._load_sqlite_vec()

    @property
    def using_sqlite_vec(self) -> bool:
        return self._sqlite_vec is not None

    def search(self, vector: np.ndarray, top_k: int, model_version_id: int) -> list[VectorCandidate]:
        if top_k <= 0:
            return []
        if self._sqlite_vec is not None:
            try:
                return self._search_sqlite_vec(vector, top_k, model_version_id)
            except Exception:
                # Keep the interface usable on unsupported SQLite builds or
                # databases containing mixed embedding dimensions.
                self._sqlite_vec = None
        query = self.session.query(Face.face_id, Embedding.vector).join(
            Embedding, Face.embedding_id == Embedding.embedding_id
        ).filter(Face.model_version_id == model_version_id)
        rows = query.all()
        if not rows:
            return []

        normalized = self._normalize(vector)
        valid_face_ids = []
        valid_vecs = []
        expected_size = normalized.size
        for fid, raw_bytes in rows:
            if not raw_bytes:
                continue
            arr = np.frombuffer(raw_bytes, dtype=np.float32)
            if arr.size == expected_size:
                valid_face_ids.append(fid)
                valid_vecs.append(arr)

        if not valid_vecs:
            return []

        mat = np.stack(valid_vecs, axis=0)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        mat_norm = mat / norms
        sims = np.dot(mat_norm, normalized)
        dists = 1.0 - sims

        if len(dists) > top_k:
            top_indices = np.argpartition(dists, top_k)[:top_k]
            top_indices = top_indices[np.argsort(dists[top_indices])]
        else:
            top_indices = np.argsort(dists)

        return [
            VectorCandidate(valid_face_ids[i], float(dists[i]), model_version_id)
            for i in top_indices
        ]

    def _search_sqlite_vec(self, vector: np.ndarray, top_k: int,
                           model_version_id: int) -> list[VectorCandidate]:
        value = np.asarray(vector, dtype=np.float32)
        rows = self.session.query(Face.face_id, Embedding.vector).join(
            Embedding, Face.embedding_id == Embedding.embedding_id
        ).filter(Face.model_version_id == model_version_id).all()
        valid = [
            (face_id, np.frombuffer(raw_bytes, dtype=np.float32))
            for face_id, raw_bytes in rows
            if raw_bytes and np.frombuffer(raw_bytes, dtype=np.float32).size == value.size
        ]
        if not valid:
            return []

        raw = self.session.connection().connection
        raw = getattr(raw, "driver_connection", raw)
        table = f"facevault_vec_{id(self):x}"
        raw.execute(
            f"CREATE VIRTUAL TABLE temp.{table} USING vec0(embedding float[{value.size}] distance_metric=cosine, +face_id integer)"
        )
        try:
            for face_id, stored in valid:
                raw.execute(
                    f"INSERT INTO temp.{table}(rowid, embedding, face_id) VALUES (?, ?, ?)",
                    (face_id, self._sqlite_vec.serialize_float32(stored.tolist()), face_id),
                )
            matches = raw.execute(
                f"SELECT face_id, distance FROM temp.{table} WHERE embedding MATCH ? AND k = ?",
                (self._sqlite_vec.serialize_float32(value.tolist()), max(0, top_k)),
            ).fetchall()
            return [VectorCandidate(int(face_id), float(distance), model_version_id)
                    for face_id, distance in matches]
        finally:
            raw.execute(f"DROP TABLE temp.{table}")

    def _load_sqlite_vec(self):
        try:
            import sqlite_vec
            raw = self.session.connection().connection
            raw = getattr(raw, "driver_connection", raw)
            raw.enable_load_extension(True)
            sqlite_vec.load(raw)
            raw.enable_load_extension(False)
            return sqlite_vec
        except Exception:
            return None

    def search_ids(self, vector: np.ndarray, top_k: int, model_version_id: int | None = None) -> list[int]:
        if model_version_id is None:
            raise ValueError("model_version_id is required for version-isolated search")
        return [candidate.face_id for candidate in self.search(vector, top_k, model_version_id)]

    @staticmethod
    def _normalize(vector: np.ndarray) -> np.ndarray:
        value = np.asarray(vector, dtype=np.float32)
        norm = np.linalg.norm(value)
        return value if norm == 0 else value / norm
