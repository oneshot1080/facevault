from __future__ import annotations

from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import onnxruntime as ort


class YoloEngine:
    """YOLOv8 person detector backed by ONNX Runtime DirectML."""

    INPUT_SIZE = 640
    PERSON_CLASS_ID = 0
    CONFIDENCE_THRESHOLD = 0.25
    NMS_THRESHOLD = 0.45
    PROVIDERS = ["DmlExecutionProvider", "CPUExecutionProvider"]

    def __init__(self):
        self.model: Optional[ort.InferenceSession] = None
        self.active_provider: Optional[str] = None
        self._input_name: Optional[str] = None

    @staticmethod
    def _weights_path() -> Path:
        return Path(__file__).resolve().parents[2] / "yolov8n.pt"

    @staticmethod
    def _model_path() -> Path:
        return Path(__file__).resolve().parents[2] / "yolov8n.onnx"

    @classmethod
    def _export_onnx(cls) -> Optional[Path]:
        weights = cls._weights_path()
        if not weights.exists():
            return None
        try:
            from ultralytics import YOLO

            exported = YOLO(str(weights)).export(
                format="onnx", imgsz=cls.INPUT_SIZE, simplify=False, dynamic=False
            )
            path = Path(exported)
            return path if path.exists() else None
        except (ConnectionError, OSError, RuntimeError, ValueError):
            return None

    def initialize(self):
        """Load packaged YOLO ONNX weights with DirectML, falling back to CPU."""
        model_path = self._model_path()
        if not model_path.exists():
            try:
                exported = self._export_onnx()
            except (ConnectionError, OSError, RuntimeError, ValueError):
                exported = None
            if exported is None:
                return
            model_path = exported

        try:
            self.model = ort.InferenceSession(str(model_path), providers=self.PROVIDERS)
            providers = self.model.get_providers()
            self.active_provider = providers[0] if providers else None
            self._input_name = self.model.get_inputs()[0].name
        except (OSError, RuntimeError, ValueError):
            self.model = None
            self.active_provider = None
            self._input_name = None

    @classmethod
    def _preprocess(cls, image: np.ndarray) -> tuple[np.ndarray, float, int, int]:
        height, width = image.shape[:2]
        scale = min(cls.INPUT_SIZE / width, cls.INPUT_SIZE / height)
        resized_width, resized_height = round(width * scale), round(height * scale)
        resized = cv2.resize(image, (resized_width, resized_height), interpolation=cv2.INTER_LINEAR)
        pad_x = (cls.INPUT_SIZE - resized_width) // 2
        pad_y = (cls.INPUT_SIZE - resized_height) // 2
        padded = cv2.copyMakeBorder(
            resized,
            pad_y,
            cls.INPUT_SIZE - resized_height - pad_y,
            pad_x,
            cls.INPUT_SIZE - resized_width - pad_x,
            cv2.BORDER_CONSTANT,
            value=(114, 114, 114),
        )
        tensor = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)
        return np.ascontiguousarray(tensor[None], dtype=np.float32) / 255.0, scale, pad_x, pad_y

    def detect_bodies(self, image: np.ndarray) -> list[tuple[float, float, float, float, float]]:
        """Return person detections as (x1, y1, x2, y2, confidence)."""
        if self.model is None or self._input_name is None:
            return []

        tensor, scale, pad_x, pad_y = self._preprocess(image)
        output = self.model.run(None, {self._input_name: tensor})[0]
        predictions = np.squeeze(output, axis=0).T
        person_confidence = predictions[:, 4 + self.PERSON_CLASS_ID]
        selected = person_confidence >= self.CONFIDENCE_THRESHOLD
        predictions, person_confidence = predictions[selected], person_confidence[selected]
        if not len(predictions):
            return []

        boxes = predictions[:, :4]
        xywh = np.column_stack((boxes[:, 0] - boxes[:, 2] / 2, boxes[:, 1] - boxes[:, 3] / 2, boxes[:, 2], boxes[:, 3]))
        keep = cv2.dnn.NMSBoxes(xywh.tolist(), person_confidence.tolist(), self.CONFIDENCE_THRESHOLD, self.NMS_THRESHOLD)
        if len(keep) == 0:
            return []

        height, width = image.shape[:2]
        detections = []
        for index in np.asarray(keep).reshape(-1):
            x, y, box_width, box_height = xywh[index]
            x1 = max(0.0, (x - pad_x) / scale)
            y1 = max(0.0, (y - pad_y) / scale)
            x2 = min(float(width), (x + box_width - pad_x) / scale)
            y2 = min(float(height), (y + box_height - pad_y) / scale)
            detections.append((x1, y1, x2, y2, float(person_confidence[index])))
        return detections
