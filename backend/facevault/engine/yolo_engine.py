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
