"""Data Analytics & Identity Threshold Metrics page."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import PersonsList
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.worker import AsyncTaskRunner


class DataPage(QWidget):
    def __init__(self, client: HttpBackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Data Analytics & Thresholds")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        metrics_card = QFrame()
        metrics_card.setProperty("class", "Panel")
        m_layout = QHBoxLayout(metrics_card)
        m_layout.setContentsMargins(16, 14, 16, 14)

        self.eer_value = self._metric_col(m_layout, "Optimal EER Threshold", "AccentText")
        self.far_value = self._metric_col(m_layout, "Target FAR", "SuccessText")
        self.frr_value = self._metric_col(m_layout, "Target FRR", "ErrorText")
        root.addWidget(metrics_card)

        panel = QFrame()
        panel.setProperty("class", "Panel")
        p_layout = QVBoxLayout(panel)
        p_layout.setContentsMargins(16, 16, 16, 16)
        p_layout.setSpacing(10)

        sec_title = QLabel("Identity Threshold Metrics")
        sec_title.setProperty("class", "SectionTitle")
        p_layout.addWidget(sec_title)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["ID", "Name", "Avg Similarity", "Dynamic Threshold"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        p_layout.addWidget(self.table, 1)
        root.addWidget(panel, 1)

        self.status_label = QLabel("Ready")
        self.status_label.setProperty("class", "Muted")
        root.addWidget(self.status_label)

    @staticmethod
    def _metric_col(parent_layout: QHBoxLayout, label: str, value_class: str) -> QLabel:
        col = QVBoxLayout()
        lbl = QLabel(label)
        lbl.setProperty("class", "Caption")
        val = QLabel("Not measured")
        val.setProperty("class", value_class)
        col.addWidget(lbl)
        col.addWidget(val)
        parent_layout.addLayout(col, 1)
        return val

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.eer_value.setText("Not measured")
        self.far_value.setText("Not measured")
        self.frr_value.setText("Not measured")
        self.load_persons()

    def load_persons(self) -> None:
        self.status_label.setText("Loading threshold metrics...")
        self._runner.submit(
            self._client.get_persons,
            on_success=self._on_loaded,
            on_error=lambda exc: self.status_label.setText(f"Error loading persons: {exc}"),
        )

    def _on_loaded(self, plist: PersonsList) -> None:
        self.table.setRowCount(len(plist.items))
        for row, p in enumerate(plist.items):
            self.table.setItem(row, 0, QTableWidgetItem(str(p.id)))
            self.table.setItem(row, 1, QTableWidgetItem(p.name))
            self.table.setItem(row, 2, QTableWidgetItem(f"{p.average_similarity:.4f}"))
            self.table.setItem(row, 3, QTableWidgetItem(f"{(p.dynamic_threshold or 0.0):.4f}"))
        self.status_label.setText(f"Loaded threshold metrics for {len(plist.items)} identities.")
