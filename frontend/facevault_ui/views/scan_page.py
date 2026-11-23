"""Folder Scanner page synced with ScanSessionCoordinator."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.desktop_utils import pick_folder
from facevault_ui.services.policies import ScanPageStateMapper, ScanSessionSnapshot
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator


class ScanPage(QWidget):
    def __init__(
        self,
        scan_coordinator: ScanSessionCoordinator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = scan_coordinator
        self._last_log_text = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Folder Scanner")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        # Target Path panel
        input_panel = QFrame()
        input_panel.setProperty("class", "Panel")
        in_layout = QVBoxLayout(input_panel)
        in_layout.setContentsMargins(16, 16, 16, 16)
        in_layout.setSpacing(10)

        lbl_path = QLabel("Target Path")
        lbl_path.setProperty("class", "SectionTitle")
        in_layout.addWidget(lbl_path)

        path_row = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText(str(Path.home() / "Pictures"))
        self.browse_button = QPushButton("Browse")
        self.browse_button.setProperty("class", "Primary")
        self.browse_button.clicked.connect(self._on_browse)
        path_row.addWidget(self.path_input, 1)
        path_row.addWidget(self.browse_button)
        in_layout.addLayout(path_row)

        btn_row = QHBoxLayout()
        self.start_button = QPushButton("Start Scan")
        self.start_button.setProperty("class", "Primary")
        self.start_button.clicked.connect(self._on_start)

        self.cancel_button = QPushButton("Cancel Scan")
        self.cancel_button.setProperty("class", "Danger")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._on_cancel)

        btn_row.addWidget(self.start_button)
        btn_row.addWidget(self.cancel_button)
        btn_row.addStretch()
        in_layout.addLayout(btn_row)
        root.addWidget(input_panel)

        # Progress panel
        progress_panel = QFrame()
        progress_panel.setProperty("class", "Panel")
        prog_layout = QVBoxLayout(progress_panel)
        prog_layout.setContentsMargins(16, 16, 16, 16)
        prog_layout.setSpacing(8)

        status_row = QHBoxLayout()
        self.status_label = QLabel("Idle")
        self.percent_label = QLabel("0%")
        self.percent_label.setProperty("class", "AccentText")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        status_row.addWidget(self.percent_label)
        prog_layout.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(10)
        prog_layout.addWidget(self.progress_bar)

        self.current_file_label = QLabel("No file in progress")
        self.current_file_label.setProperty("class", "Caption")
        prog_layout.addWidget(self.current_file_label)
        root.addWidget(progress_panel)

        # Log Console panel
        log_panel = QFrame()
        log_panel.setProperty("class", "Panel")
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(16, 16, 16, 16)
        log_layout.setSpacing(8)

        log_title = QLabel("Log Console Output")
        log_title.setProperty("class", "SectionTitle")
        log_layout.addWidget(log_title)

        self.log_console = QPlainTextEdit()
        self.log_console.setObjectName("ConsoleLog")
        self.log_console.setReadOnly(True)
        log_layout.addWidget(self.log_console, 1)
        root.addWidget(log_panel, 1)

        self.summary_label = QLabel("Processed: 0 | Moved: 0 | Errors: 0")
        self.summary_label.setProperty("class", "Muted")
        root.addWidget(self.summary_label)

        self._session.state_changed.connect(self._render)
        self._render(self._session.current)

    def on_activated(self) -> None:
        self._render(self._session.current)
        self._session.refresh_progress()

    def _render(self, snapshot: ScanSessionSnapshot) -> None:
        view = ScanPageStateMapper.map(snapshot)
        if view.path and self.path_input.text() != view.path:
            self.path_input.setText(view.path)
        self.status_label.setText(view.status)
        self.start_button.setEnabled(view.start_enabled)
        self.cancel_button.setEnabled(view.cancel_enabled)
        self.progress_bar.setRange(0, max(1, view.progress_maximum) if view.progress_maximum > 0 else 100)
        self.progress_bar.setValue(view.progress_value if view.progress_maximum > 0 else 0)
        self.percent_label.setText(view.percent_text)
        self.current_file_label.setText(view.current_file_text or "No file in progress")
        self.summary_label.setText(view.summary_text)
        if view.log_text != self._last_log_text:
            self._last_log_text = view.log_text
            self.log_console.setPlainText(view.log_text)
            sb = self.log_console.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_browse(self) -> None:
        folder = pick_folder(self, "Select Folder to Scan", self.path_input.text().strip())
        if folder:
            self.path_input.setText(folder)

    def _on_start(self) -> None:
        path = self.path_input.text().strip()
        if not path:
            self.log_console.appendPlainText("Error: Scan path cannot be empty.")
            return
        self._session.start(path)

    def _on_cancel(self) -> None:
        self._session.cancel()
