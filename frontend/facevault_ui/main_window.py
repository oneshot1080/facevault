"""Main FaceVault desktop window with 10-page navigation rail and GPU status footer."""
from __future__ import annotations

import logging

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.backend_manager import BackendManager
from facevault_ui.services.contracts import ConfigResponse
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.policies import BackendLifecyclePolicy
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator
from facevault_ui.services.worker import AsyncTaskRunner
from facevault_ui.views.audit_log_page import AuditLogPage
from facevault_ui.views.dashboard_page import DashboardPage
from facevault_ui.views.data_page import DataPage
from facevault_ui.views.folders_page import FoldersPage
from facevault_ui.views.gpu_test_page import GpuTestPage
from facevault_ui.views.history_page import HistoryPage
from facevault_ui.views.persons_page import PersonsPage
from facevault_ui.views.scan_page import ScanPage
from facevault_ui.views.settings_page import SettingsPage
from facevault_ui.views.staging_page import StagingPage

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def __init__(
        self,
        backend_manager: BackendManager,
        client: HttpBackendClient,
        *,
        auto_benchmark_gpu: bool = True,
        enable_heartbeat: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("FaceVault Offline Manager (Linux)")
        self.resize(1320, 840)

        self._backend_manager = backend_manager
        self._client = client
        self._runner = AsyncTaskRunner(self)
        self.scan_coordinator = ScanSessionCoordinator(client, parent=self)

        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Left Navigation Rail
        nav_rail = QFrame()
        nav_rail.setObjectName("NavRail")
        nav_rail.setFixedWidth(244)
        nav_layout = QVBoxLayout(nav_rail)
        nav_layout.setContentsMargins(0, 8, 0, 0)
        nav_layout.setSpacing(6)

        brand = QLabel("✦ FaceVault")
        brand.setObjectName("AppBrand")
        nav_layout.addWidget(brand)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("NavList")
        nav_layout.addWidget(self.nav_list, 1)

        # GPU Footer
        gpu_footer = QFrame()
        gpu_footer.setObjectName("GpuFooter")
        gf_layout = QVBoxLayout(gpu_footer)
        gf_layout.setContentsMargins(12, 10, 12, 10)
        gf_layout.setSpacing(4)
        lbl_gpu_hdr = QLabel("COMPUTE / GPU")
        lbl_gpu_hdr.setProperty("class", "Caption")
        self.gpu_name_label = QLabel("—")
        self.gpu_name_label.setWordWrap(True)
        self.gpu_bar = QProgressBar()
        self.gpu_bar.setRange(0, 100)
        self.gpu_bar.setValue(0)
        self.gpu_bar.setFixedHeight(5)
        self.gpu_bar.setTextVisible(False)
        self.gpu_detail_label = QLabel("")
        self.gpu_detail_label.setProperty("class", "Caption")
        gf_layout.addWidget(lbl_gpu_hdr)
        gf_layout.addWidget(self.gpu_name_label)
        gf_layout.addWidget(self.gpu_bar)
        gf_layout.addWidget(self.gpu_detail_label)
        nav_layout.addWidget(gpu_footer)

        root.addWidget(nav_rail)

        # Content stack
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        self.pages: list[tuple[str, QWidget]] = [
            ("🏠  Dashboard", DashboardPage(client, self.scan_coordinator)),
            ("👥  Staging Area", StagingPage(client, self.scan_coordinator)),
            ("🧑  Identity Manager", PersonsPage(client, self.scan_coordinator)),
            ("🔍  Folder Scanner", ScanPage(self.scan_coordinator)),
            ("📂  Scan Sources", FoldersPage(client)),
            ("📜  Event Logs", HistoryPage(client, self.scan_coordinator)),
            ("📋  System Audit Logs", AuditLogPage(client)),
            ("⚡  GPU Hardware & Benchmark", GpuTestPage(client)),
            ("📊  Data Analytics", DataPage(client)),
            ("⚙  Settings", SettingsPage(client)),
        ]

        for label, widget in self.pages:
            self.nav_list.addItem(label)
            self.stack.addWidget(widget)

        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        self.nav_list.setCurrentRow(0)

        # Heartbeat timer
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setInterval(BackendLifecyclePolicy.HEARTBEAT_INTERVAL_MS)
        self._heartbeat_timer.timeout.connect(self._check_backend_heartbeat)
        if enable_heartbeat:
            self._heartbeat_timer.start()

        if auto_benchmark_gpu:
            QTimer.singleShot(250, self._refresh_gpu_info)

    def _on_nav_changed(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            page = self.stack.widget(index)
            if hasattr(page, "on_activated"):
                page.on_activated()

    def _refresh_gpu_info(self) -> None:
        """Read configured compute backend without triggering a heavy ONNX startup benchmark."""
        def _done(cfg: ConfigResponse) -> None:
            backend = str(cfg.settings.get("gpu_backend", "openvino")).upper()
            self.gpu_name_label.setText(f"{backend} Backend")
            self.gpu_detail_label.setText("Ready (use GPU page to benchmark)")
            self.gpu_bar.setValue(100)

        def _err(_exc: Exception) -> None:
            self.gpu_name_label.setText("Compute info unavailable")

        self._runner.submit(self._client.get_config, on_success=_done, on_error=_err)

    def _check_backend_heartbeat(self) -> None:
        def _check():
            if self._backend_manager.is_healthy():
                return None
            logger.warning("Backend heartbeat failed; attempting controlled restart...")
            return self._backend_manager.restart_if_allowed()

        def _after(new_client: HttpBackendClient | None) -> None:
            if new_client is None:
                return
            self._client = new_client
            self.scan_coordinator.set_client(new_client)
            for _label, page in self.pages:
                if hasattr(page, "set_client"):
                    page.set_client(new_client)

        self._runner.submit(_check, on_success=_after)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._heartbeat_timer.stop()
        try:
            self._backend_manager.shutdown()
        except Exception:
            logger.exception("Error while shutting down backend")
        super().closeEvent(event)
