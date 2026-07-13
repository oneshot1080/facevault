# FaceVault ML Pipeline Integration Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the face and body detection pipeline using YOLOv8n and InsightFace, calculate quality scores, link bodies to faces, and persist results using the Unit of Work framework.

**Architecture:** Extend the `IngestionService` to run image processing. It will call the `FaceEngine` (for SCRFD face detection and ArcFace embedding), a new `YoloEngine` (for YOLOv8n body detection), and a `QualityCalculator` (for blur, scale, and pose checks). Detected bodies are linked to faces in the same image using IoU > 0.3.

**Tech Stack:** Python 3.11, ultralytics (YOLOv8n), InsightFace, opencv-python, numpy, SQLAlchemy.

---

### Task 1: Implement Face Quality Calculator

**Files:**
- Create: `facevault/core/quality.py`
- Test: `tests/test_quality.py`

- [ ] **Step 1: Write the failing test for quality calculation**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_quality.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

Implement Laplacian variance for blur detection, scale normalized to bbox size, and pose penalties.

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_quality.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_quality.py facevault/core/quality.py
git commit -m "feat: implement face quality score calculation"
```

---

### Task 2: Implement YOLOv8n Body Detector

**Files:**
- Create: `facevault/engine/yolo_engine.py`
- Test: `tests/test_yolo_engine.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_yolo_engine.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_yolo_engine.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

Instantiate YOLOv8n via the `ultralytics` package. Target only class 0 (person).

```python
# facevault/engine/yolo_engine.py
from ultralytics import YOLO
import numpy as np

class YoloEngine:
    def __init__(self):
        self.model = None

    def initialize(self):
        # Loads YOLOv8n model
        self.model = YOLO("yolov8n.pt")

    def detect_bodies(self, image: np.ndarray) -> list[tuple[float, float, float, float, float]]:
        """Returns list of (x1, y1, x2, y2, confidence) for detected persons."""
        if self.model is None:
            raise RuntimeError("YoloEngine not initialized.")
        
        results = self.model(image, verbose=False)
        detected = []
        for result in results:
            boxes = result.boxes
            for box in boxes:
                cls_id = int(box.cls[0])
                if cls_id == 0: # Person
                    x1, y1, x2, y2 = box.xyxy[0].tolist()
                    conf = float(box.conf[0])
                    detected.append((x1, y1, x2, y2, conf))
        return detected
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_yolo_engine.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_yolo_engine.py facevault/engine/yolo_engine.py
git commit -m "feat: implement YOLOv8n body detection engine"
```

---

### Task 3: Implement Face-Body Linker (IoU calculation)

**Files:**
- Create: `facevault/core/linker.py`
- Test: `tests/test_linker.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_linker.py
import pytest
from facevault.core.linker import compute_iou, link_faces_to_bodies

def test_iou_linking():
    face_bbox = (50, 50, 100, 100) # x1, y1, x2, y2
    body_bbox = (40, 40, 120, 200) # x1, y1, x2, y2
    
    # Simple IoU test
    iou = compute_iou(face_bbox, body_bbox)
    assert iou > 0.3
    
    # Linking verification
    face_list = [{"id": 1, "bbox": face_bbox}]
    body_list = [{"id": 10, "bbox": body_bbox}]
    links = link_faces_to_bodies(face_list, body_list, threshold=0.3)
    assert links[1] == 10 # Face ID 1 linked to Body ID 10
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_linker.py -v`
Expected: FAIL due to ModuleNotFoundError.

- [ ] **Step 3: Write minimal implementation**

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_linker.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_linker.py facevault/core/linker.py
git commit -m "feat: implement IoU face-to-body linking algorithm"
```

---

### Task 4: Integrate ML Pipeline in IngestionService

**Files:**
- Modify: `facevault/core/ingestion_service.py`
- Test: `tests/test_ingestion_service.py`

- [ ] **Step 1: Write the failing integration test**

```python
# Add to tests/test_ingestion_service.py
def test_ingest_image_extracts_faces_and_bodies(session_factory, tmp_path):
    uow = UnitOfWork(session_factory)
    
    # Initialize real engines or mock them
    # For unit testing, mock engines are cleaner, but we want to ensure data matches schema.
    # We will verify that data is saved correctly into photos, faces, bodies, and embeddings.
    pass
```

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Update `IngestionService` logic**

Inject `FaceEngine`, `YoloEngine` into `IngestionService`. When processing a photo:
1. Open image with OpenCV.
2. Run Face detection.
3. Filter low-quality faces (`quality_score < 0.3`) -> Save with null embeddings or flag, stage in `staging_items` as `uncertain_face`.
4. Create ArcFace embedding for high-quality faces.
5. Run Body detection.
6. Link bodies to faces.
7. Save everything in DB (SQLite WAL transaction).
8. Write appropriate events to `event_log`.

- [ ] **Step 4: Run tests**

- [ ] **Step 5: Commit**
