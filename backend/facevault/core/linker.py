import numpy as np


def compute_iou(boxA: tuple[float, float, float, float], boxB: tuple[float, float, float, float]) -> float:
    # box format: (x1, y1, x2, y2)
    xA = max(boxA[0], boxB[0])
    yA = max(boxA[1], boxB[1])
    xB = min(boxA[2], boxB[2])
    yB = min(boxA[3], boxB[3])

    interArea = max(0.0, xB - xA) * max(0.0, yB - yA)
    boxAArea = (boxA[2] - boxA[0]) * (boxA[3] - boxA[1])
    boxBArea = (boxB[2] - boxB[0]) * (boxB[3] - boxB[1])

    denom = boxAArea + boxBArea - interArea
    return interArea / denom if denom > 0 else 0.0


def link_faces_to_bodies(faces: list[dict], bodies: list[dict], threshold: float = 0.3) -> dict[int, int]:
    """Links face_id to body_id based on maximum IoU intersection in the same frame."""
    links = {}
    for face in faces:
        best_body_id = None
        best_iou = 0.0
        for body in bodies:
            iou = compute_iou(face["bbox"], body["bbox"])
            if iou > best_iou:
                best_iou = iou
                best_body_id = body["id"]
        
        if best_iou > threshold:
            links[face["id"]] = best_body_id
    return links


def _cosine_similarity(vec_a, vec_b) -> float:
    """Safely compute cosine similarity between two vectors."""
    if vec_a is None or vec_b is None:
        return 0.0
    try:
        a = np.asarray(vec_a, dtype=np.float32).ravel()
        b = np.asarray(vec_b, dtype=np.float32).ravel()
        if a.size == 0 or b.size == 0 or a.size != b.size:
            return 0.0
        if not np.all(np.isfinite(a)) or not np.all(np.isfinite(b)):
            return 0.0
        norm_a = float(np.linalg.norm(a))
        norm_b = float(np.linalg.norm(b))
        if norm_a <= 0.0 or norm_b <= 0.0:
            return 0.0
        dot = float(np.dot(a, b))
        sim = dot / (norm_a * norm_b)
        return float(np.clip(sim, -1.0, 1.0))
    except Exception:
        return 0.0


def _is_duplicate_detection(candidate, existing, iou_threshold: float = 0.90, sim_threshold: float = 0.98) -> bool:
    """Return True only if boxes heavily overlap AND embeddings are near-identical."""
    iou = compute_iou(tuple(candidate.bbox), tuple(existing.bbox))
    if iou <= iou_threshold:
        return False
    cand_emb = getattr(candidate, "embedding", None)
    exist_emb = getattr(existing, "embedding", None)
    if cand_emb is None or exist_emb is None:
        return False
    return _cosine_similarity(cand_emb, exist_emb) > sim_threshold


def suppress_overlapping_faces(faces: list, threshold: float = 0.90) -> tuple[list, list]:
    """Keep distinct faces and suppress only near-identical duplicate detections.

    Duplicate rule: IoU > threshold (default 0.90) AND cosine similarity > 0.98.
    Missing embeddings never qualify as duplicates. Bounding-box overlap alone
    never deletes a face.
    """
    kept = []
    discarded = []
    for candidate in sorted(faces, key=lambda face: float(face.det_score), reverse=True):
        if any(_is_duplicate_detection(candidate, existing, iou_threshold=threshold) for existing in kept):
            discarded.append(candidate)
        else:
            kept.append(candidate)
    kept_ids = {id(face) for face in kept}
    return [face for face in faces if id(face) in kept_ids], discarded

