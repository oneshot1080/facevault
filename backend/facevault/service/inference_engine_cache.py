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

            yolo_factory = YoloEngine
        self._face_factory = face_factory
        self._yolo_factory = yolo_factory
        self._lock = threading.Lock()
        self._key: tuple[str, int] | None = None
        self._engines: tuple[object, object] | None = None

    def get(self, backend: str, device_id: int) -> tuple[object, object]:
        key = (backend, device_id)
        with self._lock:
            if self._key != key or self._engines is None:
                face_engine = self._face_factory(backend, device_id)
                yolo_engine = self._yolo_factory()
                face_engine.initialize()
                yolo_engine.initialize()
                self._key = key
                self._engines = (face_engine, yolo_engine)
            return self._engines

    def invalidate(self) -> None:
        with self._lock:
            self._key = None
            self._engines = None
