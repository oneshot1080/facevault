import cv2
import numpy as np

MIN_FACE_SIDE: int = 48
MIN_LAPLACIAN_VARIANCE: float = 20.0


def calculate_quality_score(
    image: np.ndarray,
    bbox: tuple[float, float, float, float] | list[float],
    pose: tuple[float, float] | None = None,
) -> float:
    """Calculate composite quality score for a detected face crop.

    Hard gates:
    - Clipped bbox width and height must each be at least MIN_FACE_SIDE (48px).
    - Laplacian variance of the crop grayscale must be at least MIN_LAPLACIAN_VARIANCE (20.0).
    If either gate fails, returns 0.0 immediately.
    """
    x1, y1, x2, y2 = map(int, bbox)
    h, w = image.shape[:2]

    # Clip bbox against image boundaries
    cx1 = max(0, min(w, x1))
    cy1 = max(0, min(h, y1))
    cx2 = max(0, min(w, x2))
    cy2 = max(0, min(h, y2))

    crop_w = cx2 - cx1
    crop_h = cy2 - cy1

    # Hard gate 1: Minimum face side
    if crop_w < MIN_FACE_SIDE or crop_h < MIN_FACE_SIDE:
        return 0.0

    crop = image[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return 0.0

    # Hard gate 2: Blur / sharpness via Laplacian variance with contextual margin padding (8%)
    pad_x = int(crop_w * 0.08)
    pad_y = int(crop_h * 0.08)
    px1 = max(0, cx1 - pad_x)
    py1 = max(0, cy1 - pad_y)
    px2 = min(w, cx2 + pad_x)
    py2 = min(h, cy2 + pad_y)
    sharpness_crop = image[py1:py2, px1:px2]
    if sharpness_crop.size == 0:
        sharpness_crop = crop

    gray = cv2.cvtColor(sharpness_crop, cv2.COLOR_BGR2GRAY)
    laplacian_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if laplacian_var < MIN_LAPLACIAN_VARIANCE:
        return 0.0

    # 1. BBox scale score based on absolute face crop resolution
    # Standard ArcFace input is 112x112; 256x256 captures full facial texture details.
    # >= 256px -> 1.0; 112px..256px -> 0.6..1.0; 48px..112px -> 0.2..0.6
    effective_side = float(np.sqrt(crop_w * crop_h))
    if effective_side >= 256.0:
        scale_score = 1.0
    elif effective_side >= 112.0:
        scale_score = 0.6 + 0.4 * ((effective_side - 112.0) / (256.0 - 112.0))
    elif effective_side >= float(MIN_FACE_SIDE):
        scale_score = 0.2 + 0.4 * ((effective_side - float(MIN_FACE_SIDE)) / (112.0 - float(MIN_FACE_SIDE)))
    else:
        scale_score = 0.0
    scale_score = min(1.0, max(0.0, scale_score))

    # 2. Blur score (Normalized to 500 threshold)
    blur_score = min(1.0, laplacian_var / 500.0)

    # 3. Pose penalty (yaw/pitch deviation)
    # If pose is provided, compute deviation. If pose is None/missing, score is 0.0 (no frontal bonus).
    if pose is not None:
        yaw, pitch = pose
        pose_dev = float(np.sqrt(yaw**2 + pitch**2))
        pose_score = max(0.0, 1.0 - (pose_dev / 45.0))
    else:
        pose_score = 0.0

    # Composite score
    return float(0.2 * scale_score + 0.5 * blur_score + 0.3 * pose_score)

