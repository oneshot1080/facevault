# facevault/core/quality.py
import cv2
import numpy as np

def calculate_quality_score(image: np.ndarray, bbox: tuple[float, float, float, float], pose: tuple[float, float]) -> float:
    x1, y1, x2, y2 = map(int, bbox)
    h, w = image.shape[:2]
    
    # 1. BBox scale score (relative area to image)
    bbox_w = x2 - x1
    bbox_h = y2 - y1
    area_ratio = (bbox_w * bbox_h) / (w * h)
    scale_score = min(1.0, area_ratio * 10)  # Max out at 10% of image size
    
    # 2. Blur score (Laplacian variance inside bbox)
    crop = image[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
    if crop.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    laplacian_var = cv2.Laplacian(gray, cv2.CV_64F).var()
    blur_score = min(1.0, laplacian_var / 500.0) # Normalized to 500 threshold
    
    # 3. Pose penalty (yaw/pitch deviation)
    yaw, pitch = pose
    pose_dev = np.sqrt(yaw**2 + pitch**2)
    pose_score = max(0.0, 1.0 - (pose_dev / 45.0)) # Penalty drops to 0 at 45 degrees
    
    # Composite score
    return float(0.2 * scale_score + 0.5 * blur_score + 0.3 * pose_score)
