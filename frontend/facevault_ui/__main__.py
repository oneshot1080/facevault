"""Entry point for the FaceVault Linux PySide6 desktop application."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from facevault_ui.main_window import MainWindow
from facevault_ui.services.backend_manager import BackendManager
from facevault_ui.theme import APP_STYLESHEET

SINGLE_INSTANCE_KEY = "facevault-desktop-instance"


def _configure_logging() -> Path:
    log_dir = Path.home() / ".facevault"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "frontend_startup.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8")],
    )
    return log_path


def _notify_existing_instance(key: str) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(key)
    if socket.waitForConnected(400):
        socket.write(b"RAISE\n")
        socket.flush()
        socket.waitForBytesWritten(400)
        socket.disconnectFromServer()
        return True
    return False


def main() -> int:
    log_path = _configure_logging()
    logger = logging.getLogger(__name__)
    logger.info("Launching FaceVault Linux desktop UI (PID=%d)", os.getpid())

    app = QApplication(sys.argv)
    app.setApplicationName("FaceVault")
    app.setOrganizationName("FaceVault")
    app.setStyleSheet(APP_STYLESHEET)

    if _notify_existing_instance(SINGLE_INSTANCE_KEY):
        logger.info("Activated existing FaceVault instance; exiting duplicate launch.")
        return 0

    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    instance_server = QLocalServer()
    instance_server.listen(SINGLE_INSTANCE_KEY)

    start_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    backend_manager = BackendManager(start_directory=start_dir)
    try:
        client = backend_manager.start(timeout=60.0)
    except Exception as exc:
        logger.exception("Failed to start FaceVault backend")
        QMessageBox.critical(
            None,
            "FaceVault — Startup Error",
            "FaceVault could not start or connect to the local backend service.\n\n"
            f"Details: {exc}\n\n"
            f"Check {log_path} for full diagnostics.",
        )
        instance_server.close()
        return 1

    window = MainWindow(backend_manager, client)

    def _on_new_connection() -> None:
        conn = instance_server.nextPendingConnection()
        if conn is not None:
            conn.readAll()
            conn.close()
            conn.deleteLater()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    instance_server.newConnection.connect(_on_new_connection)
    window.show()

    try:
        return app.exec()
    finally:
        instance_server.close()
        backend_manager.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
