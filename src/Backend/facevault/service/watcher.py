"""Watchdog-based folder watcher that feeds new images to FaceEngine."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional, TYPE_CHECKING

from watchdog.events import FileCreatedEvent, FileSystemEventHandler
from watchdog.observers import Observer

if TYPE_CHECKING:
    from watchdog.observers.api import BaseObserver

logger = logging.getLogger(__name__)


class _ImageHandler(FileSystemEventHandler):
    SUPPORTED_EXT: frozenset[str] = frozenset({
        ".jpg", ".jpeg", ".png", ".bmp",
        ".webp", ".tiff", ".tif",
    })

    def __init__(
        self,
        exclude_paths: list[Path],
        callback: Callable[[Path], None],
        delay: float = 2.0,
    ) -> None:
        super().__init__()
        self._exclude_resolved = {p.resolve() for p in exclude_paths}
        self._callback = callback
        self._delay    = delay
        self._pending: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def on_created(self, event: FileCreatedEvent) -> None:  # type: ignore[override]
        if event.is_directory:
            return
        p = Path(str(event.src_path))
        if p.suffix.lower() not in self.SUPPORTED_EXT:
            return
        # Skip excluded paths
        if any(p.resolve().is_relative_to(ex) for ex in self._exclude_resolved):
            return
        self._schedule(p)

    def _schedule(self, p: Path) -> None:
        key = str(p)
        with self._lock:
            if key in self._pending:
                self._pending[key].cancel()
            timer = threading.Timer(self._delay, self._fire, args=[p])
            self._pending[key] = timer
            timer.start()

    def _fire(self, p: Path) -> None:
        with self._lock:
            self._pending.pop(str(p), None)
        if p.exists():
            try:
                self._callback(p)
            except Exception as exc:
                logger.error("Watcher callback error for %s: %s", p, exc)


class FolderWatcher:
    """Watch multiple directories and call *on_new_image* for each new image file."""

    def __init__(
        self,
        watch_paths:   list[Path],
        exclude_paths: list[Path],
        on_new_image:  Callable[[Path], None],
        delay:         float = 2.0,
    ) -> None:
        self._watch_paths   = watch_paths
        self._exclude_paths = exclude_paths
        self._on_new_image  = on_new_image
        self._delay         = delay
        self._observer: Optional[BaseObserver] = None

    def start(self) -> None:
        if self._observer and self._observer.is_alive():
            logger.warning("Watcher already running")
            return

        handler = _ImageHandler(
            exclude_paths=self._exclude_paths,
            callback=self._on_new_image,
            delay=self._delay,
        )
        self._observer = Observer()
        for path in self._watch_paths:
            path = Path(path)
            if path.exists():
                self._observer.schedule(handler, str(path), recursive=True)
                logger.info("Watching: %s", path)
            else:
                logger.warning("Watch path not found: %s", path)

        self._observer.start()
        logger.info("FolderWatcher started")

    def stop(self) -> None:
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
        logger.info("FolderWatcher stopped")

    @property
    def is_running(self) -> bool:
        return self._observer is not None and self._observer.is_alive()
