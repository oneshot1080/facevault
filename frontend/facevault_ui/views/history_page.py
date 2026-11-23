"""Event Log History & Undo page."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import ActionResult, EventLogEntryDto, EventLogListResponse
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator
from facevault_ui.services.worker import AsyncTaskRunner


class HistoryPage(QWidget):
    def __init__(
        self,
        client: HttpBackendClient,
        scan_coordinator: ScanSessionCoordinator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)
        self._all_events: list[EventLogEntryDto] = []
        self._filtered_events: list[EventLogEntryDto] = []
        scan_coordinator.scan_completed.connect(self.load_history)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(14)

        title = QLabel("Event Log History")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(12)

        self.actor_combo = QComboBox()
        self.actor_combo.addItem("All Actors", "all")
        self.actor_combo.addItem("System Only", "system")
        self.actor_combo.addItem("User Only", "user")
        self.actor_combo.setFixedWidth(160)
        self.actor_combo.currentIndexChanged.connect(lambda _: self.load_history())

        self.target_filter = QLineEdit()
        self.target_filter.setPlaceholderText("Filter by target type...")
        self.target_filter.setFixedWidth(220)
        self.target_filter.textChanged.connect(lambda _: self._apply_local_filters())

        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.load_history)

        self.undo_btn = QPushButton("↩ Undo Selected")
        self.undo_btn.setProperty("class", "Primary")
        self.undo_btn.clicked.connect(self._on_undo)

        self.status_label = QLabel("")
        self.status_label.setProperty("class", "Muted")

        toolbar.addWidget(self.actor_combo)
        toolbar.addWidget(self.target_filter)
        toolbar.addWidget(self.refresh_btn)
        toolbar.addWidget(self.undo_btn)
        toolbar.addWidget(self.status_label, 1)
        root.addLayout(toolbar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "Event ID",
            "Timestamp",
            "Event Type",
            "Actor",
            "Target Type",
            "Trigger Reason",
            "Before / After State",
        ])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.load_history()

    def load_history(self) -> None:
        actor = str(self.actor_combo.currentData() or "all")
        self.status_label.setText("Loading logs...")
        self._runner.submit(
            lambda: self._client.get_event_log(filter_actor=actor),
            on_success=self._on_loaded,
            on_error=lambda exc: self.status_label.setText(f"Error: {exc}"),
        )

    def _on_loaded(self, resp: EventLogListResponse) -> None:
        self._all_events = list(resp.items)
        self._apply_local_filters()
        self.status_label.setText(f"Loaded {len(self._all_events)} log entries.")

    def _apply_local_filters(self) -> None:
        q = self.target_filter.text().strip().lower()
        self._filtered_events = [
            ev for ev in self._all_events if not q or q in ev.target_type.lower()
        ]
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self._filtered_events))
            for row, ev in enumerate(self._filtered_events):
                state_summary = f"Before: {ev.before_state}\nAfter: {ev.after_state}"
                values = [
                    str(ev.event_id),
                    ev.timestamp,
                    ev.event_type,
                    ev.actor,
                    ev.target_type,
                    ev.trigger_reason,
                    state_summary,
                ]
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    if col == 0:
                        item.setData(Qt.ItemDataRole.UserRole, ev.event_id)
                    self.table.setItem(row, col, item)
        finally:
            self.table.setUpdatesEnabled(True)

    def _on_undo(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._filtered_events):
            self.status_label.setText("Please select an event to undo.")
            return
        ev = self._filtered_events[row]
        self.status_label.setText(f"Undoing event ID {ev.event_id}...")
        self.undo_btn.setEnabled(False)

        def _done(res: ActionResult) -> None:
            if res.success:
                self.status_label.setText(f"Successfully undid event ID {ev.event_id}.")
                self.load_history()
            else:
                detail = res.message
                low = detail.lower()
                if "filesystem_conflict" in low:
                    detail = "Undo blocked: the file was changed or moved outside FaceVault. " + detail
                elif "already_reverted" in low:
                    detail = "Undo skipped: this event was already reverted. " + detail
                elif "not_found" in low:
                    detail = "Undo failed: event no longer exists. " + detail
                self.status_label.setText(f"Undo failed: {detail}")

        self._runner.submit(
            lambda: self._client.undo(ev.event_id),
            on_success=_done,
            on_error=lambda exc: self.status_label.setText(f"Error: {exc}"),
            on_finally=lambda: self.undo_btn.setEnabled(True),
        )
