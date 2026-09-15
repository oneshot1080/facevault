import json
import numpy as np
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.orm import Session
from facevault.db.models import Face, StagingItem, Subcluster, Embedding

def build_candidate_set(
    session: Session,
    k_neighbors: int = 20,
    max_batch: int = 5000,
    since: datetime | None = None,
    vector_index=None,
    model_version_id: int | None = None,
) -> set[int]:
    candidates = set()
    
    # 1. Unresolved staging item faces
    staged = session.query(StagingItem.payload_json).filter(StagingItem.resolution.is_(None)).all()
    for (payload_json,) in staged:
        try:
            payload = json.loads(payload_json)
            if "face_id" in payload:
                candidates.add(int(payload["face_id"]))
        except Exception:
            continue

    # 2. Faces added since the previous refinement.
    if since is not None:
        candidates.update(
            face_id for (face_id,) in session.query(Face.face_id)
            .filter(Face.created_at > since)
            .all()
        )
            
    # 3. Members of high-variance subclusters (>90th percentile of intra_std)
    all_stds = [std for (std,) in session.query(Subcluster.intra_std).filter(Subcluster.intra_std.isnot(None)).all()]
    if all_stds:
        p90 = np.percentile(all_stds, 90)
        high_var_subs = (
            session.query(Subcluster.exemplar_face_ids)
            .filter(Subcluster.intra_std >= p90, Subcluster.status == "active")
            .all()
        )
        for (exemplar_face_ids,) in high_var_subs:
            try:
                ids = json.loads(exemplar_face_ids or "[]")
                for fid in ids:
                    candidates.add(int(fid))
            except Exception:
                continue

    # 4. ANN neighbors are optional so this core function remains usable in
    # unit tests and with alternative local indexes.
    if vector_index is not None and candidates and model_version_id is not None:
        seed_ids = list(candidates)
        for i in range(0, len(seed_ids), 500):
            batch_ids = seed_ids[i:i + 500]
            rows = (
                session.query(Embedding.vector)
                .join(Face, Face.embedding_id == Embedding.embedding_id)
                .filter(Face.face_id.in_(batch_ids))
                .all()
            )
            for (vector_bytes,) in rows:
                if not vector_bytes:
                    continue
                vector = np.frombuffer(vector_bytes, dtype=np.float32)
                candidates.update(vector_index.search_ids(vector, top_k=k_neighbors, model_version_id=model_version_id))

    # Cap to max_batch
    return set(list(candidates)[:max_batch])
