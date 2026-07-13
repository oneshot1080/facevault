import json
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session
from facevault.db.models import Face, StagingItem, Subcluster, Embedding

def build_candidate_set(session: Session, k_neighbors: int = 20, max_batch: int = 5000) -> set[int]:
    candidates = set()
    
    # 1. Unresolved staging item faces
    staged = session.query(StagingItem).filter(StagingItem.resolution == None).all()
    for item in staged:
        try:
            payload = json.loads(item.payload_json)
            if "face_id" in payload:
                candidates.add(int(payload["face_id"]))
        except Exception:
            continue
            
    # 2. Members of high-variance subclusters (>90th percentile of intra_std)
    all_stds = [sub.intra_std for sub in session.query(Subcluster).filter(Subcluster.intra_std != None).all()]
    if all_stds:
        p90 = np.percentile(all_stds, 90)
        high_var_subs = session.query(Subcluster).filter(Subcluster.intra_std >= p90, Subcluster.status == "active").all()
        for sub in high_var_subs:
            try:
                ids = json.loads(sub.exemplar_face_ids or "[]")
                for fid in ids:
                    candidates.add(int(fid))
            except Exception:
                continue

    # Cap to max_batch
    return set(list(candidates)[:max_batch])
