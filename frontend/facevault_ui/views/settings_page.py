"""System Settings page."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import ConfigResponse
from facevault_ui.services.desktop_utils import pick_folder
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.policies import ScanDepthPolicy
from facevault_ui.services.worker import AsyncTaskRunner


class SettingsPage(QWidget):
    def __init__(self, client: HttpBackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("System Settings")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        form_container = QWidget()
        form_container.setMaximumWidth(680)
        form = QVBoxLayout(form_container)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(14)

        # Output Directory card
        out_card = QFrame()
        out_card.setProperty("class", "Panel")
        out_layout = QVBoxLayout(out_card)
        out_layout.setContentsMargins(16, 14, 16, 14)
        out_layout.setSpacing(8)
        out_title = QLabel("Output Directory")
        out_title.setProperty("class", "SectionTitle")
        out_desc = QLabel("The base directory where sorted photos are organized.")
        out_desc.setProperty("class", "Caption")
        out_row = QHBoxLayout()
        self.output_dir_input = QLineEdit()
        btn_browse = QPushButton("Browse")
        btn_browse.clicked.connect(self._browse_output_dir)
        out_row.addWidget(self.output_dir_input, 1)
        out_row.addWidget(btn_browse)
        out_layout.addWidget(out_title)
        out_layout.addWidget(out_desc)
        out_layout.addLayout(out_row)
        form.addWidget(out_card)

        # Scan Depth card
        depth_card = QFrame()
        depth_card.setProperty("class", "Panel")
        depth_layout = QVBoxLayout(depth_card)
        depth_layout.setContentsMargins(16, 14, 16, 14)
        depth_layout.setSpacing(8)
        depth_title = QLabel("Scan Depth")
        depth_title.setProperty("class", "SectionTitle")
        depth_desc = QLabel(
            "How many subfolder levels are included when scanning a selected folder. "
            "Choose Unlimited to scan the whole tree."
        )
        depth_desc.setProperty("class", "Caption")
        depth_desc.setWordWrap(True)
        self.scan_depth_combo = QComboBox()
        self.scan_depth_combo.addItems(list(ScanDepthPolicy.OPTIONS))
        self.scan_depth_combo.setFixedWidth(260)
        depth_layout.addWidget(depth_title)
        depth_layout.addWidget(depth_desc)
        depth_layout.addWidget(self.scan_depth_combo)
        form.addWidget(depth_card)

        # GPU Backend card (Linux OpenVINO / CPU)
        gpu_card = QFrame()
        gpu_card.setProperty("class", "Panel")
        gpu_layout = QVBoxLayout(gpu_card)
        gpu_layout.setContentsMargins(16, 14, 16, 14)
        gpu_layout.setSpacing(8)
        gpu_title = QLabel("Inference Backend")
        gpu_title.setProperty("class", "SectionTitle")
        gpu_desc = QLabel(
            "Select OpenVINO (Intel Arc GPU / Intel CPU optimization) or standard ONNX CPU."
        )
        gpu_desc.setProperty("class", "Caption")
        gpu_desc.setWordWrap(True)
        self.gpu_backend_combo = QComboBox()
        self.gpu_backend_combo.addItem("OpenVINO (Recommended — Intel Arc / CPU)", "openvino")
        self.gpu_backend_combo.addItem("CPU (ONNX Runtime Standard)", "cpu")
        self.gpu_backend_combo.setFixedWidth(340)
        gpu_layout.addWidget(gpu_title)
        gpu_layout.addWidget(gpu_desc)
        gpu_layout.addWidget(self.gpu_backend_combo)
        form.addWidget(gpu_card)

        root.addWidget(form_container)
        root.addStretch(1)

        footer = QHBoxLayout()
        self.save_btn = QPushButton("Save Settings")
        self.save_btn.setProperty("class", "Primary")
        self.save_btn.clicked.connect(self._on_save)
        self.status_label = QLabel("")
        self.status_label.setProperty("class", "SuccessText")
        footer.addWidget(self.save_btn)
        footer.addWidget(self.status_label, 1)
        root.addLayout(footer)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.load_settings()

    def _set_status(self, text: str, css_class: str) -> None:
        self.status_label.setText(text)
        self.status_label.setProperty("class", css_class)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _browse_output_dir(self) -> None:
        folder = pick_folder(self, "Select Output Directory", self.output_dir_input.text().strip())
        if folder:
            self.output_dir_input.setText(folder)

    def load_settings(self) -> None:
        self._set_status("Loading settings...", "WarningText")
        self._runner.submit(
            self._client.get_config,
            on_success=self._apply_config,
            on_error=lambda exc: self._set_status(f"Error loading settings: {exc}", "ErrorText"),
        )

    def _apply_config(self, cfg: ConfigResponse) -> None:
        settings = cfg.settings
        self.output_dir_input.setText(settings.get("output_dir", ""))
        display_depth = ScanDepthPolicy.to_display_value(settings.get("scan_depth", "all"))
        idx = self.scan_depth_combo.findText(display_depth)
        if idx >= 0:
            self.scan_depth_combo.setCurrentIndex(idx)
        backend = settings.get("gpu_backend", "openvino").lower()
        b_idx = self.gpu_backend_combo.findData(backend)
        self.gpu_backend_combo.setCurrentIndex(b_idx if b_idx >= 0 else 0)
        self._set_status("Settings loaded.", "SuccessText")

    def _on_save(self) -> None:
        self._set_status("Saving settings...", "WarningText")
        self.save_btn.setEnabled(False)
        payload = {
            "output_dir": self.output_dir_input.text().strip(),
            "scan_depth": ScanDepthPolicy.to_stored_value(self.scan_depth_combo.currentText()),
            "gpu_backend": str(self.gpu_backend_combo.currentData() or "openvino"),
        }
        self._runner.submit(
            lambda: self._client.update_config(payload),
            on_success=lambda _: self._set_status("Settings saved successfully.", "SuccessText"),
            on_error=lambda exc: self._set_status(f"Error saving settings: {exc}", "ErrorText"),
            on_finally=lambda: self.save_btn.setEnabled(True),
        )
