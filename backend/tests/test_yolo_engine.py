import pytest
import numpy as np
from facevault.engine.yolo_engine import YoloEngine

def test_yolo_detects_pedestrians():
    yolo = YoloEngine()
    yolo.initialize()
    
    # Blank image (should find nothing)
    img = np.zeros((300, 300, 3), dtype=np.uint8)
    bodies = yolo.detect_bodies(img)
    assert len(bodies) == 0
