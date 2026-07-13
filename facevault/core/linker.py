# facevault/core/linker.py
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
