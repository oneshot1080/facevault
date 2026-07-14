import pytest
import numpy as np
from pathlib import Path
from types import SimpleNamespace
import facevault.engine.yolo_engine as yolo_module
from facevault.engine.yolo_engine import YoloEngine

def test_yolo_detects_pedestrians():
    yolo = YoloEngine()
    yolo.initialize()
    
    # Blank image (should find nothing)
    img = np.zeros((300, 300, 3), dtype=np.uint8)
    bodies = yolo.detect_bodies(img)
    assert len(bodies) == 0


def test_yolo_initialization_tolerates_offline_model(monkeypatch):
    monkeypatch.setattr(YoloEngine, "_model_path", staticmethod(lambda: Path("missing.onnx")))

    def unavailable_model():
        raise ConnectionError("offline")

    monkeypatch.setattr(YoloEngine, "_export_onnx", staticmethod(unavailable_model))
    yolo = YoloEngine()
    yolo.initialize()
    assert yolo.detect_bodies(np.zeros((20, 20, 3), dtype=np.uint8)) == []


def test_yolo_prefers_packaged_repo_weights(monkeypatch):
    weights = YoloEngine._weights_path()

    assert weights.name == "yolov8n.pt"
    assert weights.is_absolute()
    assert weights.exists()


def test_yolo_prefers_directml_onnx_session(monkeypatch, tmp_path):
    created = {}

    class FakeSession:
        def __init__(self, path, providers):
            created["path"] = path
            created["providers"] = providers

        def get_providers(self):
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="images")]

    monkeypatch.setattr(yolo_module, "ort", SimpleNamespace(InferenceSession=FakeSession))
    monkeypatch.setattr(YoloEngine, "_model_path", staticmethod(lambda: tmp_path / "yolov8n.onnx"))
    (tmp_path / "yolov8n.onnx").touch()

    engine = YoloEngine()
    engine.initialize()

    assert created["providers"] == ["DmlExecutionProvider", "CPUExecutionProvider"]
    assert engine.active_provider == "DmlExecutionProvider"
