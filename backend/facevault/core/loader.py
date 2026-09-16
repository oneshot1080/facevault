import json
import numpy as np
from sqlalchemy.orm import Session
from facevault.db.models import Subcluster, Face, Embedding

def load_active_subclusters_with_exemplars(
    session: Session, model_version_id: int | None = None
) -> list[tuple[Subcluster, list[np.ndarray]]]:
    subclusters = session.query(Subcluster).filter_by(status="active").all()
    sub_exemplar_map = []
    all_face_ids = set()

    for sub in subclusters:
        try:
            ids = json.loads(sub.exemplar_face_ids or "[]")
        except Exception:
            ids = []
        sub_exemplar_map.append((sub, ids))
        all_face_ids.update(ids)

    face_vector_map: dict[int, np.ndarray] = {}
    if all_face_ids:
        query = (
            session.query(Face.face_id, Embedding.vector)
            .join(Embedding, Face.embedding_id == Embedding.embedding_id)
            .filter(Face.face_id.in_(all_face_ids))
        )
        if model_version_id is not None:
            query = query.filter(
                Face.model_version_id == model_version_id,
                Embedding.model_version_id == model_version_id,
            )
        rows = query.all()
        for fid, vbytes in rows:
            if vbytes:
                face_vector_map[fid] = np.frombuffer(vbytes, dtype=np.float32)

    results = []
    for sub, ids in sub_exemplar_map:
        exemplars = [face_vector_map[fid] for fid in ids if fid in face_vector_map]
        results.append((sub, exemplars))

    return results
