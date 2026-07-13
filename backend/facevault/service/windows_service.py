"""Windows Service for FaceVault watch mode.

Usage:
    # Install
    python -m facevault.service.windows_service install

    # Start / Stop / Remove
    python -m facevault.service.windows_service start
    python -m facevault.service.windows_service stop
    python -m facevault.service.windows_service remove

Requires: pywin32 (conda install pywin32)
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

SERVICE_NAME         = "FaceVaultWatcher"
SERVICE_DISPLAY_NAME = "FaceVault Photo Watcher"
SERVICE_DESCRIPTION  = "Monitors designated folders and organises photos by face recognition."


def _run_watcher() -> None:
    """Bootstrap watcher inside the service process."""
    from facevault.db.database import init_db, get_session
    from facevault.db.models import ScanFolder, ExcludeFolder
    from facevault.config import Config
    from facevault.engine.face_engine import FaceEngine, PersonRecord
    from facevault.engine.face_engine import FaceEngine
    from facevault.engine.organizer import FileOrganizer
    from facevault.engine.scanner import PhotoScanner, ScanProgress
    from facevault.service.watcher import FolderWatcher
    import json
    import numpy as np

    init_db()
    session = get_session()
    cfg     = Config(session)

    try:
        from facevault.audit import log_audit_event
        log_audit_event("service_start", {})
    except Exception:
        pass

    engine = FaceEngine(backend=cfg.gpu_backend, threshold=cfg.threshold)
    engine.initialize()

    def load_persons() -> list[PersonRecord]:
        from facevault.db.models import Person
        rows = session.query(Person).all()
        records = []
        for r in rows:
            cents = FaceEngine.centroids_from_json(r.embedding_centroids)
            records.append(PersonRecord(id=r.id, name=r.name,
                                        embedding_centroids=cents,
                                        sample_count=r.sample_count))
        return records

    scanner = PhotoScanner(
        engine=engine,
        output_dir=Path.home() / "Downloads" / "DEMO",
        threshold=cfg.threshold,
        unknown_subdir=cfg.unknown_subdir,
        new_faces_subdir=cfg.new_faces_subdir,
        no_face_subdir=cfg.no_face_subdir,
        session=session,
        scan_depth=cfg.scan_depth,
    )

    def on_new_image(img_path: Path) -> None:
        from facevault.db.models import Photo
        from datetime import datetime
        persons = load_persons()
        progress = ScanProgress(total=1)
        result   = scanner.process_image(img_path, persons, progress)
        # Persist to DB
        photo = Photo(
            original_path=result.photo_path,
            current_path=result.dest_path,
            person_id=result.person_id,
            confidence=result.confidence,
            status=result.status,
            has_face=result.has_face,
            face_count=result.face_count,
            processed_at=datetime.utcnow(),
        )
        session.add(photo)
        session.commit()
        logger.info("Processed %s → %s", img_path.name, result.status)

    scan_rows    = session.query(ScanFolder).filter_by(enabled=True).all()
    exclude_rows = session.query(ExcludeFolder).all()
    watch_paths   = [Path(r.path) for r in scan_rows]
    exclude_paths = [Path(r.path) for r in exclude_rows]

    watcher = FolderWatcher(
        watch_paths=watch_paths,
        exclude_paths=exclude_paths,
        on_new_image=on_new_image,
        delay=cfg.scan_delay,
    )
    watcher.start()

    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        watcher.stop()
        try:
            from facevault.audit import log_audit_event
            log_audit_event("service_stop", {})
        except Exception:
            pass
        session.close()


# ============================================================
# Windows Service wrapper (only active when pywin32 available)
# ============================================================

try:
    import win32service
    import win32serviceutil
    import win32event
    import servicemanager

    class FaceVaultService(win32serviceutil.ServiceFramework):
        _svc_name_         = SERVICE_NAME
        _svc_display_name_ = SERVICE_DISPLAY_NAME
        _svc_description_  = SERVICE_DESCRIPTION

        def __init__(self, args):
            win32serviceutil.ServiceFramework.__init__(self, args)
            self._stop_event = win32event.CreateEvent(None, 0, 0, None)

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            win32event.SetEvent(self._stop_event)

        def SvcDoRun(self):
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                (self._svc_name_, ""),
            )
            import threading
            t = threading.Thread(target=_run_watcher, daemon=True)
            t.start()
            win32event.WaitForSingleObject(self._stop_event, win32event.INFINITE)

    _HAS_WIN32 = True

except ImportError:
    _HAS_WIN32 = False


def install_service() -> None:
    if not _HAS_WIN32:
        print("pywin32 not available. Run: conda install pywin32")
        return
    sys.argv = [sys.argv[0], "install"]
    win32serviceutil.HandleCommandLine(FaceVaultService)  # type: ignore[name-defined]


def start_service() -> None:
    if not _HAS_WIN32:
        print("pywin32 not available.")
        return
    import subprocess
    subprocess.run(["net", "start", SERVICE_NAME], check=True)


def stop_service() -> None:
    if not _HAS_WIN32:
        return
    import subprocess
    subprocess.run(["net", "stop", SERVICE_NAME], check=False)


def remove_service() -> None:
    if not _HAS_WIN32:
        return
    sys.argv = [sys.argv[0], "remove"]
    win32serviceutil.HandleCommandLine(FaceVaultService)  # type: ignore[name-defined]


def run_foreground() -> None:
    """Run watcher in the foreground (no service). Useful for testing."""
    _run_watcher()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "foreground":
        run_foreground()
    elif _HAS_WIN32:
        win32serviceutil.HandleCommandLine(FaceVaultService)  # type: ignore[name-defined]
    else:
        print("pywin32 not available. Use 'foreground' to run without service.")
