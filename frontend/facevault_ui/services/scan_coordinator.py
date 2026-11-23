"""Qt-native scan session coordinator polling the backend scan operation."""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, Signal

from facevault_ui.services.contracts import OperationDto
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.policies import ScanProgressPresenter, ScanSessionSnapshot


class ScanSessionCoordinator(QObject):
    """Coordinates a single active folder scan session and broadcasts snapshots via Qt signals."""

    state_changed = Signal(object)  # ScanSessionSnapshot
    scan_completed = Signal()

    def __init__(
        self,
        client: HttpBackendClient,
        *,
        poll_interval_seconds: float = 0.75,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._poll_interval = poll_interval_seconds
        self._lock = threading.Lock()
        self._current = ScanSessionSnapshot.idle()
        self._active_thread: threading.Thread | None = None
        self._active_operation_id: str | None = None
        self._stop_polling = threading.Event()
        self._presenter = ScanProgressPresenter()
        self._completion_raised = False

    def set_client(self, client: HttpBackendClient) -> None:
        with self._lock:
            self._client = client

    @property
    def current(self) -> ScanSessionSnapshot:
        with self._lock:
            return self._current

    def start(self, path: str, *, force_reprocess: bool = False) -> bool:
        clean_path = (path or "").strip()
        if not clean_path:
            raise ValueError("Scan path must not be empty.")

        with self._lock:
            if self._active_thread is not None and self._active_thread.is_alive():
                return False
            self._stop_polling.clear()
            self._presenter = ScanProgressPresenter()
            self._completion_raised = False
            self._active_operation_id = None
            worker = threading.Thread(
                target=self._run_scan,
                args=(clean_path, force_reprocess),
                name="facevault-scan-coordinator",
                daemon=True,
            )
            self._active_thread = worker
            worker.start()
            return True

    def cancel(self) -> None:
        with self._lock:
            if not self._current.is_running or self._current.is_cancelling:
                return
            op_id = self._active_operation_id
            snapshot = ScanSessionSnapshot(
                is_running=True,
                is_cancelling=True,
                path=self._current.path,
                status="Cancelling...",
                latest_progress=self._current.latest_progress,
                log_text=self._current.log_text,
            )
            self._current = snapshot
        self.state_changed.emit(snapshot)

        if op_id:
            threading.Thread(
                target=self._send_cancel,
                args=(op_id,),
                name="facevault-scan-cancel",
                daemon=True,
            ).start()

    def refresh_progress(self) -> None:
        with self._lock:
            op_id = self._active_operation_id
            client = self._client
        if not op_id:
            return

        def _fetch() -> None:
            try:
                progress = client.get_operation(op_id)
            except Exception:
                return
            with self._lock:
                if not self._current.is_running:
                    return
                latest = self._current.latest_progress
                if latest is not None and (progress.processed < latest.processed or progress.total < latest.total):
                    return
                snapshot = ScanSessionSnapshot(
                    is_running=self._current.is_running,
                    is_cancelling=self._current.is_cancelling,
                    path=self._current.path,
                    status=self._current.status,
                    latest_progress=progress,
                    log_text=self._current.log_text,
                )
                self._current = snapshot
            self.state_changed.emit(snapshot)

        threading.Thread(target=_fetch, name="facevault-scan-refresh", daemon=True).start()

    def _send_cancel(self, op_id: str) -> None:
        try:
            with self._lock:
                client = self._client
            response = client.cancel_operation(op_id)
            if not response.success:
                self._publish_cancel_error()
        except Exception:
            self._publish_cancel_error()

    def _publish_cancel_error(self) -> None:
        with self._lock:
            if not self._current.is_running:
                return
            snapshot = ScanSessionSnapshot(
                is_running=True,
                is_cancelling=False,
                path=self._current.path,
                status="Error",
                latest_progress=self._current.latest_progress,
                log_text=self._current.log_text,
            )
            self._current = snapshot
        self.state_changed.emit(snapshot)

    def _publish(self, snapshot: ScanSessionSnapshot) -> None:
        with self._lock:
            self._current = snapshot
        self.state_changed.emit(snapshot)

    def _run_scan(self, path: str, force_reprocess: bool) -> None:
        self._publish(ScanSessionSnapshot(True, False, path, "Scanning...", None, ""))
        op_id = ""
        try:
            with self._lock:
                client = self._client
            start_resp = client.start_scan([path], force_reprocess=force_reprocess)
            op_id = start_resp.id
            with self._lock:
                self._active_operation_id = op_id

            if self._process_update(path, start_resp):
                return

            while not self._stop_polling.wait(self._poll_interval):
                try:
                    update = client.get_operation(op_id)
                except Exception as exc:  # noqa: BLE001
                    failure = OperationDto(
                        id=op_id,
                        kind="scan",
                        running=False,
                        finished=True,
                        cancelled=False,
                        total=0,
                        processed=0,
                        ingested=0,
                        skipped=0,
                        moved=0,
                        errors=1,
                        current_file="",
                        status_message=f"Scan failed: {exc}",
                    )
                    self._publish(
                        ScanSessionSnapshot(False, False, path, "Error", failure, self._presenter.log_text)
                    )
                    return

                if self._process_update(path, update):
                    return
        except Exception as exc:  # noqa: BLE001
            failure = OperationDto(
                id=op_id,
                kind="scan",
                running=False,
                finished=True,
                cancelled=False,
                total=0,
                processed=0,
                ingested=0,
                skipped=0,
                moved=0,
                errors=1,
                current_file="",
                status_message=f"Scan failed: {exc}",
            )
            self._publish(
                ScanSessionSnapshot(False, False, path, "Error", failure, self._presenter.log_text)
            )
        finally:
            with self._lock:
                self._active_operation_id = None

    def _process_update(self, path: str, update: OperationDto) -> bool:
        if update.file_logs:
            self._presenter = ScanProgressPresenter()
            for line in update.file_logs:
                self._presenter.append_log(line)
        elif update.status_message or update.current_file:
            self._presenter.append_log(f"{update.status_message} - File: {update.current_file}")

        cancelled = update.cancelled or (
            update.finished and update.status_message.lower().startswith("scan cancelled")
        )
        if not update.finished:
            status = (
                "Discovering files..."
                if update.status_message.lower().startswith("discovering")
                else "Scanning..."
            )
        elif cancelled:
            status = "Cancelled"
        elif update.errors > 0:
            status = "Completed with errors"
        else:
            status = "Completed"

        terminal = update.finished or update.cancelled
        with self._lock:
            cancelling = self._current.is_cancelling and not terminal
            snapshot = ScanSessionSnapshot(
                is_running=not terminal,
                is_cancelling=cancelling,
                path=path,
                status=status,
                latest_progress=update,
                log_text=self._presenter.log_text,
            )
            self._current = snapshot

        self.state_changed.emit(snapshot)
        if terminal and not cancelled and not self._completion_raised:
            self._completion_raised = True
            self.scan_completed.emit()
        return terminal
