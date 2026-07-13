import json
import numpy as np
from sqlalchemy.orm import Session
from facevault.db.models import Subcluster, Face, Embedding

def load_active_subclusters_with_exemplars(session: Session) -> list[tuple[Subcluster, list[np.ndarray]]]:
    subclusters = session.query(Subcluster).filter_by(status="active").all()
    results = []
    
    for sub in subclusters:
        exemplar_ids = json.loads(sub.exemplar_face_ids or "[]")
        exemplars = []
        
        if exemplar_ids:
            faces = session.query(Face).filter(Face.face_id.in_(exemplar_ids)).all()
            for face in faces:
                if face.embedding_id:
                    emb = session.query(Embedding).filter_by(embedding_id=face.embedding_id).first()
                    if emb and emb.vector:
                        vec = np.frombuffer(emb.vector, dtype=np.float32)
                        exemplars.append(vec)
                        
        results.append((sub, exemplars))
        
    return results
