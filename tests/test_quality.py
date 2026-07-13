# tests/test_quality.py
import pytest
import numpy as np
from facevault.core.quality import calculate_quality_score

def test_quality_score_calculation():
    # Mock image: clean 100x100 white block
    img = np.ones((200, 200, 3), dtype=np.uint8) * 255
    bbox = (50, 50, 150, 150) # x1, y1, x2, y2
    pose = (10.0, -5.0) # yaw, pitch
    
    score = calculate_quality_score(img, bbox, pose)
    assert 0.0 <= score <= 1.0
