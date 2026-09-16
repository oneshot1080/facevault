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


def test_quality_absolute_scale_favors_large_sharp_faces_in_high_res_images():
    # 4K image with a large 300x300 sharp face
    np.random.seed(42)
    img_4k = np.random.randint(0, 256, (3000, 4000, 3), dtype=np.uint8)
    bbox_4k = (500, 500, 800, 800)  # 300x300
    score_4k = calculate_quality_score(img_4k, bbox_4k, (0.0, 0.0))

    # Low-res 640x480 image with a small 60x60 face
    img_sd = np.random.randint(0, 256, (480, 640, 3), dtype=np.uint8)
    bbox_sd = (100, 100, 160, 160)  # 60x60
    score_sd = calculate_quality_score(img_sd, bbox_sd, (0.0, 0.0))

    # The 300x300 face has much higher absolute detail and must score higher than the 60x60 face
    assert score_4k > score_sd


def test_quality_padding_preserves_bounds_near_edges():
    # Face located right at image origin (0, 0)
    np.random.seed(42)
    img = np.random.randint(0, 256, (200, 200, 3), dtype=np.uint8)
    bbox_corner = (0, 0, 80, 80)
    score = calculate_quality_score(img, bbox_corner, (0.0, 0.0))
    assert 0.0 < score <= 1.0

