"""Dashboard Overview page."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import DashboardData
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator
from facevault_ui.services.worker import AsyncTaskRunner


def _make_stat_card(title: str) -> tuple[QFrame, QLabel]:
    card = QFrame()
    card.setProperty("class", "Card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(20, 16, 20, 16)
    layout.setSpacing(6)
    lbl_title = QLabel(title)
    lbl_title.setProperty("class", "Muted")
    lbl_value = QLabel("—")
    lbl_value.setProperty("class", "StatValue")
    layout.addWidget(lbl_title)
    layout.addWidget(lbl_value)
    return card, lbl_value


class DashboardPage(QWidget):
    def __init__(
        self,
        client: HttpBackendClient,
        scan_coordinator: ScanSessionCoordinator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)
        scan_coordinator.scan_completed.connect(self.refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(20)

        header_row = QHBoxLayout()
        title = QLabel("Dashboard Overview")
        title.setProperty("class", "PageTitle")
        header_row.addWidget(title)
        header_row.addStretch()
        self.refresh_button = QPushButton("↻ Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        header_row.addWidget(self.refresh_button)
        root.addLayout(header_row)

        cards_grid = QGridLayout()
        cards_grid.setSpacing(16)
        c1, self.total_photos_label = _make_stat_card("Total Photos")
        c2, self.active_persons_label = _make_stat_card("Active Persons")
        c3, self.new_faces_label = _make_stat_card("New Faces / Staging")
        c4, self.moved_today_label = _make_stat_card("Moved Today")
        for idx, card in enumerate((c1, c2, c3, c4)):
            cards_grid.addWidget(card, 0, idx)
        root.addLayout(cards_grid)

        self.db_size_label = QLabel("Database: —")
        self.db_size_label.setProperty("class", "Muted")
        root.addWidget(self.db_size_label)

        activity_card = QFrame()
        activity_card.setProperty("class", "Card")
        act_layout = QVBoxLayout(activity_card)
        act_layout.setContentsMargins(16, 16, 16, 16)
        act_layout.setSpacing(10)

        act_title = QLabel("Recent Activity")
        act_title.setProperty("class", "SectionTitle")
        act_layout.addWidget(act_title)

        self.activity_list = QListWidget()
        act_layout.addWidget(self.activity_list, 1)

        self.status_label = QLabel("")
        self.status_label.setProperty("class", "Caption")
        act_layout.addWidget(self.status_label)

        root.addWidget(activity_card, 1)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        self.status_label.setText("Loading dashboard data...")
        self.refresh_button.setEnabled(False)
        self._runner.submit(
            self._client.get_dashboard,
            on_success=self._apply_dashboard,
            on_error=self._on_error,
            on_finally=lambda: self.refresh_button.setEnabled(True),
        )

    def _apply_dashboard(self, data: DashboardData) -> None:
        self.total_photos_label.setText(f"{data.total_photos:,}")
        self.active_persons_label.setText(f"{data.active_persons:,}")
        self.new_faces_label.setText(f"{data.staging_items_count:,}")
        self.moved_today_label.setText(f"{data.moved_today:,}")
        self.db_size_label.setText(f"Database: {data.db_size_bytes}")

        self.activity_list.clear()
        for entry in data.recent_logs_summary:
            self.activity_list.addItem(entry)

        self.status_label.setText(
            f"Dashboard updated — {data.total_photos:,} photos, {data.db_size_bytes}"
        )

    def _on_error(self, exc: Exception) -> None:
        self.status_label.setText(f"Failed to load dashboard: {exc}")
