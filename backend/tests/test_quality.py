import pytest
import cv2
import numpy as np
from facevault.core.quality import calculate_quality_score, MIN_FACE_SIDE, MIN_LAPLACIAN_VARIANCE

def test_constants_defined():
    assert MIN_FACE_SIDE == 48
    assert MIN_LAPLACIAN_VARIANCE == 20.0

def test_quality_score_calculation():
    # Texture with high variance
    img = np.random.randint(0, 256, (200, 200, 3), dtype=np.uint8)
    bbox = (50, 50, 150, 150) # 100x100
    pose = (10.0, -5.0)
    
    score = calculate_quality_score(img, bbox, pose)
    assert 0.0 < score <= 1.0

def test_quality_rejects_crop_below_min_face_side():
    # Crop side 40px (< 48) must return 0.0
    img = np.random.randint(0, 256, (200, 200, 3), dtype=np.uint8)
    bbox = (50, 50, 90, 90) # 40x40
    assert calculate_quality_score(img, bbox, (0.0, 0.0)) == 0.0

def test_quality_rejects_clipped_crop_below_min_face_side():
    # Bbox is 60x60, but image is 100x100 and bbox is (80, 80, 140, 140) -> clipped to 20x20
    img = np.random.randint(0, 256, (100, 100, 3), dtype=np.uint8)
    bbox = (80, 80, 140, 140)
    assert calculate_quality_score(img, bbox, (0.0, 0.0)) == 0.0

def test_quality_rejects_laplacian_variance_below_min():
    # Flat color has variance 0.0 (< 20.0) -> must return 0.0
    img = np.ones((200, 200, 3), dtype=np.uint8) * 128
    bbox = (50, 50, 150, 150) # 100x100
    assert calculate_quality_score(img, bbox, (0.0, 0.0)) == 0.0

def test_quality_missing_pose_no_bonus():
    # High-texture image
    np.random.seed(42)
    img = np.random.randint(0, 256, (200, 200, 3), dtype=np.uint8)
    bbox = (50, 50, 150, 150)
    
    score_with_frontal = calculate_quality_score(img, bbox, (0.0, 0.0))
    score_with_none_pose = calculate_quality_score(img, bbox, None)
    
    assert score_with_none_pose > 0.0
    assert score_with_none_pose < score_with_frontal
