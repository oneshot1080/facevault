# YOLO DirectML Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run body detection with YOLO through ONNX Runtime's DirectML provider in the existing `gpu_env` conda environment.

**Architecture:** `YoloEngine` exports the packaged `backend/yolov8n.pt` once to `backend/yolov8n.onnx` when no ONNX artifact exists, then creates an ONNX Runtime session with `DmlExecutionProvider` first and `CPUExecutionProvider` only as fallback. `detect_bodies` retains its current list-of-boxes interface.

**Tech Stack:** Python 3.10, Ultralytics export, ONNX Runtime 1.23 DirectML, NumPy, OpenCV, pytest.

## Global Constraints

- Execute only through `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe`.
- Prefer `DmlExecutionProvider`; preserve a CPU fallback when DML or the model cannot initialize.
- Do not change `IngestionService`'s `detect_bodies(image)` contract.

---

### Task 1: Replace PyTorch YOLO inference with a DirectML ONNX session

**Files:**
- Modify: `backend/facevault/engine/yolo_engine.py`
- Modify: `backend/tests/test_yolo_engine.py`

**Interfaces:**
- Produces: `YoloEngine.active_provider: str | None` and unchanged `detect_bodies(image) -> list[tuple[float, float, float, float, float]]`.
- Consumes: packaged `backend/yolov8n.pt` and generated `backend/yolov8n.onnx`.

- [ ] **Step 1: Write failing provider-selection test**

```python
def test_yolo_prefers_directml_onnx_session(monkeypatch, tmp_path):
    created = {}
    class FakeSession:
        def __init__(self, path, providers):
            created["path"] = path
            created["providers"] = providers
        def get_providers(self):
            return ["DmlExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setattr(yolo_module, "ort", SimpleNamespace(InferenceSession=FakeSession))
    monkeypatch.setattr(YoloEngine, "_model_path", staticmethod(lambda: tmp_path / "yolov8n.onnx"))
    (tmp_path / "yolov8n.onnx").touch()
    engine = YoloEngine()
    engine.initialize()
    assert created["providers"] == ["DmlExecutionProvider", "CPUExecutionProvider"]
    assert engine.active_provider == "DmlExecutionProvider"
```

- [ ] **Step 2: Run the focused test and observe failure**

Run: `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_yolo_engine.py::test_yolo_prefers_directml_onnx_session -q`

Expected: FAIL because `yolo_module.ort` and the ONNX session path do not exist.

- [ ] **Step 3: Implement ONNX export/session initialization and detection parsing**

Use `onnxruntime.InferenceSession(path, providers=["DmlExecutionProvider", "CPUExecutionProvider"])`; export packaged weights with `YOLO(...).export(format="onnx", imgsz=640, simplify=False)` only if the ONNX artifact is missing. Preprocess to 640×640 NCHW float32, parse YOLOv8 detection output, apply confidence filter and NMS, then map boxes to source-image coordinates.

- [ ] **Step 4: Run focused and full YOLO tests**

Run: `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_yolo_engine.py -q`

Expected: PASS.

- [ ] **Step 5: Verify the real provider**

Run a `YoloEngine` initialization in `gpu_env` and print `active_provider`.

Expected: `DmlExecutionProvider`.

