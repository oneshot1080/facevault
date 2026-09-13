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


def test_yolo_initialization_tolerates_a_missing_model(monkeypatch, tmp_path):
    monkeypatch.setattr(YoloEngine, "_model_path", staticmethod(lambda: tmp_path / "missing.onnx"))
    yolo = YoloEngine()
    yolo.initialize()
    assert yolo.detect_bodies(np.zeros((20, 20, 3), dtype=np.uint8)) == []


def test_yolo_uses_the_packaged_exported_model():
    weights = YoloEngine._model_path()

    assert weights.name == "yolov8n.onnx"
    assert weights.is_absolute()
    assert weights.exists()


def test_yolo_engine_has_no_runtime_ultralytics_export_path():
    source = Path(yolo_module.__file__).read_text(encoding="utf-8")

    assert "ultralytics" not in source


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
