"""Background task execution and async thumbnail loading helpers for keeping Qt6 UI responsive."""
from __future__ import annotations

from collections import OrderedDict
import logging
import os
from pathlib import Path
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage, QPixmap

from facevault_ui.services.desktop_utils import load_qimage

logger = logging.getLogger(__name__)


class _TaskSignals(QObject):
    finished = Signal(object)
    failed = Signal(Exception)
    done = Signal()


class _FunctionRunnable(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: _TaskSignals) -> None:
        super().__init__()
        self._fn = fn
        self._signals = signals

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001
            self._signals.failed.emit(exc)
        else:
            self._signals.finished.emit(result)
        finally:
            self._signals.done.emit()


class AsyncTaskRunner(QObject):
    """Submits callables to Qt's global thread pool and delivers results on the UI thread."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool.globalInstance()
        self._active_signals: set[_TaskSignals] = set()

    def submit(
        self,
        fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        on_finally: Callable[[], None] | None = None,
    ) -> None:
        signals = _TaskSignals(self)
        self._active_signals.add(signals)

        if on_success is not None:
            signals.finished.connect(on_success)
        if on_error is not None:
            signals.failed.connect(on_error)
        elif on_success is not None:
            signals.failed.connect(lambda exc: logger.warning("Async task failed: %s", exc))

        def _cleanup() -> None:
            if on_finally is not None:
                try:
                    on_finally()
                except Exception:
                    logger.exception("on_finally callback raised")
            self._active_signals.discard(signals)
            signals.deleteLater()

        signals.done.connect(_cleanup)
        self._pool.start(_FunctionRunnable(fn, signals))


class _ThumbnailSignals(QObject):
    loaded = Signal(int, object, object)  # (generation, cache_key, QImage | None)


class _ThumbnailRunnable(QRunnable):
    def __init__(
        self,
        *,
        generation: int,
        get_current_generation: Callable[[], int],
        cache_key: tuple[str, int],
        path: str,
        max_dim: int,
        client: Any,
        signals: _ThumbnailSignals,
    ) -> None:
        super().__init__()
        self._generation = generation
        self._get_current_generation = get_current_generation
        self._cache_key = cache_key
        self._path = path
        self._max_dim = max_dim
        self._client = client
        self._signals = signals

    def run(self) -> None:
        # Drop stale work immediately before making any HTTP or disk call.
        if self._get_current_generation() != self._generation:
            return
        img: QImage | None = None
        try:
            img = load_qimage(self._path, self._max_dim, client=self._client)
        except Exception:
            img = None
        if self._get_current_generation() != self._generation:
            return
        try:
            self._signals.loaded.emit(self._generation, self._cache_key, img)
        except RuntimeError:
            # Parent QObject already destroyed while worker finished
            pass


# Shared in-memory LRU QPixmap cache (accessed strictly on the Qt GUI main thread).
_PIXMAP_LRU: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
_PIXMAP_LRU_MAX = 512


def _cache_get(key: tuple[str, int]) -> QPixmap | None:
    pix = _PIXMAP_LRU.get(key)
    if pix is not None:
        _PIXMAP_LRU.move_to_end(key)
    return pix


def _cache_put(key: tuple[str, int], pix: QPixmap) -> None:
    _PIXMAP_LRU[key] = pix
    _PIXMAP_LRU.move_to_end(key)
    while len(_PIXMAP_LRU) > _PIXMAP_LRU_MAX:
        _PIXMAP_LRU.popitem(last=False)


class AsyncThumbnailLoader(QObject):
    """Non-blocking thumbnail loader with a dedicated worker pool, LRU cache, and cancellation.

    Worker threads fetch/decode into thread-safe ``QImage`` instances and emit them back to
    the GUI thread, where ``QPixmap.fromImage`` is applied without ever blocking UI interaction.
    """

    def __init__(self, parent: QObject | None = None, *, max_workers: int | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        workers = max_workers if max_workers is not None else min(4, max(2, (os.cpu_count() or 2) // 2))
        self._pool.setMaxThreadCount(workers)
        self._gen_lock = threading.Lock()
        self._generation = 0
        self._pending_callbacks: dict[tuple[int, tuple[str, int]], list[Callable[[QPixmap | None], None]]] = {}
        self._signals = _ThumbnailSignals(self)
        self._signals.loaded.connect(self._on_image_loaded)

    def current_generation(self) -> int:
        with self._gen_lock:
            return self._generation

    def next_generation(self) -> int:
        """Invalidate all queued thumbnail requests (e.g. when switching person or reloading page)."""
        with self._gen_lock:
            self._generation += 1
            gen = self._generation
        self._pending_callbacks.clear()
        self._pool.clear()
        return gen

    def request(
        self,
        path: str | Path | None,
        max_dim: int,
        *,
        client: Any,
        on_ready: Callable[[QPixmap | None], None],
        generation: int | None = None,
    ) -> None:
        clean = str(path).strip() if path is not None else ""
        if not clean:
            on_ready(None)
            return
        dim = max(16, int(max_dim or 256))
        key = (clean, dim)

        cached = _cache_get(key)
        if cached is not None:
            on_ready(cached)
            return

        gen = self.current_generation() if generation is None else generation
        cb_key = (gen, key)
        callbacks = self._pending_callbacks.get(cb_key)
        if callbacks is not None:
            # Deduplicate identical in-flight requests within the same generation
            callbacks.append(on_ready)
            return

        self._pending_callbacks[cb_key] = [on_ready]
        self._pool.start(
            _ThumbnailRunnable(
                generation=gen,
                get_current_generation=self.current_generation,
                cache_key=key,
                path=clean,
                max_dim=dim,
                client=client,
                signals=self._signals,
            )
        )

    def _on_image_loaded(self, generation: int, key: tuple[str, int], img: QImage | None) -> None:
        callbacks = self._pending_callbacks.pop((generation, key), None)
        pix: QPixmap | None = None
        if img is not None and not img.isNull():
            pix = QPixmap.fromImage(img)
            if not pix.isNull():
                _cache_put(key, pix)
            else:
                pix = None
        if generation != self.current_generation() or not callbacks:
            return
        for cb in callbacks:
            try:
                cb(pix)
            except RuntimeError:
                # Target Qt widget was already deleted
                pass
