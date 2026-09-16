import numpy as np
import pytest
from facevault.core.linker import compute_iou, link_faces_to_bodies, suppress_overlapping_faces

def test_iou_linking():
    face_bbox = (50, 50, 100, 100) # x1, y1, x2, y2 (Area: 2500)
    body_bbox = (45, 45, 105, 150) # x1, y1, x2, y2 (Area: 6300, Intersection: 2500)
    
    # Simple IoU test
    iou = compute_iou(face_bbox, body_bbox)
    # IoU is 2500 / 6300 = ~0.397
    assert iou > 0.3
    
    # Linking verification
    face_list = [{"id": 1, "bbox": face_bbox}]
    body_list = [{"id": 10, "bbox": body_bbox}]
    links = link_faces_to_bodies(face_list, body_list, threshold=0.3)
    assert links[1] == 10 # Face ID 1 linked to Body ID 10


def test_suppress_overlapping_faces_keeps_distinct_faces_with_orthogonal_embeddings():
    class Face:
        def __init__(self, bbox, det_score, embedding):
            self.bbox = bbox
            self.det_score = det_score
            self.embedding = embedding

    v1 = np.zeros(512, dtype=np.float32)
    v1[0] = 1.0
    v2 = np.zeros(512, dtype=np.float32)
    v2[1] = 1.0

    # IoU > 0.90
    high = Face((0, 0, 100, 100), 0.95, v1)
    low = Face((1, 1, 99, 99), 0.70, v2)
    kept, discarded = suppress_overlapping_faces([low, high])
    assert set(kept) == {high, low}
    assert discarded == []


def test_suppress_overlapping_faces_keeps_faces_when_embeddings_missing():
    class Face:
        def __init__(self, bbox, det_score, embedding=None):
            self.bbox = bbox
            self.det_score = det_score
            self.embedding = embedding

    high = Face((0, 0, 100, 100), 0.95, None)
    low = Face((1, 1, 99, 99), 0.70, None)
    kept, discarded = suppress_overlapping_faces([low, high])
    assert set(kept) == {high, low}
    assert discarded == []


def test_suppress_overlapping_faces_collapses_near_identical_boxes_and_embeddings():
    class Face:
        def __init__(self, bbox, det_score, embedding):
            self.bbox = bbox
            self.det_score = det_score
            self.embedding = embedding

    v1 = np.ones(512, dtype=np.float32)
    v2 = v1.copy()

    # IoU > 0.90
    high = Face((0, 0, 100, 100), 0.95, v1)
    low = Face((1, 1, 99, 99), 0.70, v2)
    kept, discarded = suppress_overlapping_faces([low, high])
    assert kept == [high]
    assert discarded == [low]

