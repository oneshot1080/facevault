"""Thread-safe cache for the backend's GPU inference engines."""

from __future__ import annotations

import threading
from typing import Callable


class InferenceEngineCache:
    def __init__(
        self,
        face_factory: Callable[[str, int], object] | None = None,
        yolo_factory: Callable[[], object] | None = None,
    ) -> None:
        if face_factory is None:
            from facevault.engine.face_engine import FaceEngine

            face_factory = lambda backend, device_id: FaceEngine(backend=backend, device_id=device_id)
        if yolo_factory is None:
            from facevault.engine.yolo_engine import YoloEngine

            yolo_factory = lambda backend="directml", device_id=0: YoloEngine(backend=backend, device_id=device_id)
        self._face_factory = face_factory
        self._yolo_factory = yolo_factory
        self._lock = threading.Lock()
        self._key: tuple[str, int] | None = None
        self._engines: tuple[object, object] | None = None

    def get(self, backend: str, device_id: int) -> tuple[object, object]:
        import logging
        _cache_logger = logging.getLogger(__name__)
        key = (backend, device_id)
        with self._lock:
            if self._key != key or self._engines is None:
                _cache_logger.info("InferenceEngineCache: instantiating engines for backend=%s device_id=%d", backend, device_id)
                face_engine = self._face_factory(backend, device_id)
                try:
                    yolo_engine = self._yolo_factory(backend, device_id)
                except TypeError:
                    yolo_engine = self._yolo_factory()
                _cache_logger.info("InferenceEngineCache: initializing face_engine...")
                face_engine.initialize()
                _cache_logger.info("InferenceEngineCache: initializing yolo_engine...")
                yolo_engine.initialize()
                _cache_logger.info("InferenceEngineCache: both engines initialized.")
                self._key = key
                self._engines = (face_engine, yolo_engine)
            return self._engines

    def invalidate(self) -> None:
        with self._lock:
            self._key = None
            self._engines = None
