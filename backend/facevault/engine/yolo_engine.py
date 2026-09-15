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

    def __init__(self, backend: str = "directml", device_id: int = 0):
        self.backend = (backend or "directml").lower()
        self.device_id = device_id
        self.model: Optional[ort.InferenceSession] = None
        self.active_provider: Optional[str] = None
        self._input_name: Optional[str] = None

    @staticmethod
    def _model_path() -> Path:
        return Path(__file__).resolve().parents[2] / "yolov8n.onnx"

    def initialize(self):
        """Load packaged YOLO ONNX weights with DirectML or CPU as configured."""
        model_path = self._model_path()
        if not model_path.exists():
            return

        if self.backend == "cpu":
            providers = ["CPUExecutionProvider"]
            provider_options = None
        else:
            providers = list(self.PROVIDERS)
            provider_options = [{"device_id": str(self.device_id)}, {}]

        try:
            try:
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                opts.inter_op_num_threads = 1
                if provider_options:
                    self.model = ort.InferenceSession(
                        str(model_path),
                        sess_options=opts,
                        providers=providers,
                        provider_options=provider_options,
                    )
                else:
                    self.model = ort.InferenceSession(
                        str(model_path),
                        sess_options=opts,
                        providers=providers,
                    )
            except (TypeError, AttributeError):
                self.model = ort.InferenceSession(str(model_path), providers=providers)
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
