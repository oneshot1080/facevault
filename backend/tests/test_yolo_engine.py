import pytest
import numpy as np
from pathlib import Path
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
    def unavailable_model(_name):
        raise ConnectionError("offline")

    monkeypatch.setattr(yolo_module, "YOLO", unavailable_model)
    yolo = YoloEngine()
    yolo.initialize()
    assert yolo.detect_bodies(np.zeros((20, 20, 3), dtype=np.uint8)) == []


def test_yolo_prefers_packaged_repo_weights(monkeypatch):
    captured = {}

    class FakeModel:
        pass

    def load_model(path):
        captured["path"] = path
        return FakeModel()

    monkeypatch.setattr(yolo_module, "YOLO", load_model)
    YoloEngine().initialize()

    assert Path(captured["path"]).name == "yolov8n.pt"
    assert Path(captured["path"]).is_absolute()
    assert Path(captured["path"]).exists()
