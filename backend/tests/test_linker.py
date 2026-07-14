# tests/test_linker.py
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


def test_suppress_overlapping_faces_keeps_highest_confidence():
    class Face:
        def __init__(self, bbox, det_score):
            self.bbox = bbox
            self.det_score = det_score

    high = Face((0, 0, 100, 100), 0.95)
    low = Face((5, 5, 95, 95), 0.70)
    kept, discarded = suppress_overlapping_faces([low, high], threshold=0.6)
    assert kept == [high]
    assert discarded == [low]
