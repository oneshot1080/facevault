# Inference Engine Cache Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reuse initialized FaceEngine and YoloEngine instances across FaceVault RPCs so scan and benchmark do not repeatedly create ONNX sessions.

**Architecture:** A thread-safe `InferenceEngineCache` owns one engine pair for the active `(gpu_backend, gpu_device_id)` key. `PhotoManagementServicer` obtains engines from this cache for scan, benchmark, and one-off image operations; changing either GPU setting invalidates the pair for subsequent requests.

**Tech Stack:** Python 3.10, threading, InsightFace, ONNX Runtime, pytest.

## Global Constraints

- Keep all model use in the existing `gpu_env` backend process.
- Preserve the `FaceEngine` and `YoloEngine` public APIs.
- Never reuse engines after backend or device configuration changes.

---

### Task 1: Add a thread-safe cache with configuration-aware invalidation

**Files:**
- Create: `backend/facevault/service/inference_engine_cache.py`
- Create: `backend/tests/test_inference_engine_cache.py`

**Interfaces:**
- Produces: `InferenceEngineCache.get(backend: str, device_id: int) -> tuple[object, object]` and `invalidate() -> None`.
- Consumes: injectable face/yolo factories that expose `initialize()`.

- [ ] **Step 1: Write failing reuse and invalidation tests**

```python
def test_get_reuses_initialized_pair_for_same_gpu_key():
    cache = InferenceEngineCache(face_factory, yolo_factory)
    assert cache.get("directml", 1) == cache.get("directml", 1)
    assert face_factory.call_count == 1

def test_get_rebuilds_pair_when_gpu_key_changes():
    cache = InferenceEngineCache(face_factory, yolo_factory)
    first = cache.get("directml", 1)
    second = cache.get("directml", 0)
    assert first != second
    assert face_factory.call_count == 2
```

- [ ] **Step 2: Run tests to verify failure**

Run: `PYTHONPATH=backend python -m pytest backend/tests/test_inference_engine_cache.py -q`

Expected: FAIL because `InferenceEngineCache` does not exist.

- [ ] **Step 3: Implement cache**

Create one `threading.Lock`; under it, compare `(backend, device_id)` to the cached key. Construct and initialize both engines only when the key changes. `invalidate()` clears key and references under the same lock.

- [ ] **Step 4: Run focused tests**

Run: `PYTHONPATH=backend python -m pytest backend/tests/test_inference_engine_cache.py -q`

Expected: PASS.

### Task 2: Route RPC engine creation through the cache

**Files:**
- Modify: `backend/facevault/service/grpc_server.py:37-60, 441-443, 533-535, 832-836, 1118-1120`
- Test: `backend/tests/test_grpc_ingest.py`

**Interfaces:**
- Consumes: `InferenceEngineCache.get()`.
- Produces: the existing RPC results using reused engine instances.

- [ ] **Step 1: Add a cache field to `PhotoManagementServicer`**

```python
self._engine_cache = InferenceEngineCache()

def _get_engines(self, backend, device_id):
    return self._engine_cache.get(backend, device_id)
```

- [ ] **Step 2: Replace direct FaceEngine/YoloEngine construction in RPCs**

Use `face_engine, yolo_engine = self._get_engines(gpu_backend, gpu_device_id)` for ingest; use the face component for benchmark and image operations.

- [ ] **Step 3: Invalidate after GPU configuration update**

```python
if {"gpu_backend", "gpu_device_id"} & set(request.settings):
    self._engine_cache.invalidate()
```

- [ ] **Step 4: Run regression tests**

Run: `PYTHONPATH=backend python -m pytest backend/tests/test_inference_engine_cache.py backend/tests/test_grpc_ingest.py backend/tests/test_yolo_engine.py -q`

Expected: PASS.

