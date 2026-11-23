"""System Audit Logs page."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import EventLogListResponse
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.worker import AsyncTaskRunner


class AuditLogPage(QWidget):
    def __init__(self, client: HttpBackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(14)

        title = QLabel("System Audit Logs")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        bar = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh Logs")
        self.refresh_btn.setProperty("class", "Primary")
        self.refresh_btn.clicked.connect(self.load_logs)
        self.count_label = QLabel("Showing 0 recent entries")
        self.count_label.setProperty("class", "Muted")
        bar.addWidget(self.refresh_btn)
        bar.addWidget(self.count_label)
        bar.addStretch()
        root.addLayout(bar)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["ID", "Timestamp", "Event Type", "Actor", "Details / Reason"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        self.status_label = QLabel("Ready")
        self.status_label.setProperty("class", "Muted")
        root.addWidget(self.status_label)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.load_logs()

    def load_logs(self) -> None:
        self.status_label.setText("Loading audit logs...")
        self.refresh_btn.setEnabled(False)
        self._runner.submit(
            self._client.get_audit_logs,
            on_success=self._on_loaded,
            on_error=lambda exc: self.status_label.setText(f"Error loading logs: {exc}"),
            on_finally=lambda: self.refresh_btn.setEnabled(True),
        )

    def _on_loaded(self, resp: EventLogListResponse) -> None:
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(resp.items))
            for row, log in enumerate(resp.items):
                for col, text in enumerate([
                    str(log.event_id),
                    log.timestamp,
                    log.event_type,
                    log.actor,
                    log.trigger_reason,
                ]):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    self.table.setItem(row, col, item)
        finally:
            self.table.setUpdatesEnabled(True)
        self.count_label.setText(f"Showing {len(resp.items)} recent entries")
        self.status_label.setText("Audit logs loaded successfully.")
