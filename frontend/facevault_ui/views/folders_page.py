"""Scan Sources & Excluded Folders management page."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import ActionResult, FoldersResponse
from facevault_ui.services.desktop_utils import pick_folder
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.worker import AsyncTaskRunner


class FoldersPage(QWidget):
    def __init__(self, client: HttpBackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)
        self._watched: list[str] = []
        self._excluded: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Scan Sources")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        columns = QHBoxLayout()
        columns.setSpacing(20)

        # Source folders column
        src_panel = QFrame()
        src_panel.setProperty("class", "Panel")
        src_layout = QVBoxLayout(src_panel)
        src_layout.setContentsMargins(16, 16, 16, 16)
        src_layout.setSpacing(10)

        src_title = QLabel("📂 Source Folders")
        src_title.setProperty("class", "SectionTitle")
        src_desc = QLabel("Folders used as inputs when Repair Scan checks staging paths.")
        src_desc.setProperty("class", "Caption")
        self.watched_list = QListWidget()
        src_btns = QHBoxLayout()
        self.add_watched_btn = QPushButton("+ Add Source")
        self.add_watched_btn.setProperty("class", "Primary")
        self.add_watched_btn.clicked.connect(self._add_watched)
        self.remove_watched_btn = QPushButton("Remove Selected")
        self.remove_watched_btn.setProperty("class", "Danger")
        self.remove_watched_btn.clicked.connect(self._remove_watched)
        src_btns.addWidget(self.add_watched_btn)
        src_btns.addWidget(self.remove_watched_btn)
        src_btns.addStretch()

        src_layout.addWidget(src_title)
        src_layout.addWidget(src_desc)
        src_layout.addWidget(self.watched_list, 1)
        src_layout.addLayout(src_btns)
        columns.addWidget(src_panel, 1)

        # Excluded folders column
        exc_panel = QFrame()
        exc_panel.setProperty("class", "Panel")
        exc_layout = QVBoxLayout(exc_panel)
        exc_layout.setContentsMargins(16, 16, 16, 16)
        exc_layout.setSpacing(10)

        exc_title = QLabel("🚫 Excluded Folders")
        exc_title.setProperty("class", "SectionTitle")
        exc_desc = QLabel("Sub-directories skipped during photo scans.")
        exc_desc.setProperty("class", "Caption")
        self.excluded_list = QListWidget()
        exc_btns = QHBoxLayout()
        self.add_excluded_btn = QPushButton("+ Add Folder")
        self.add_excluded_btn.setProperty("class", "Primary")
        self.add_excluded_btn.clicked.connect(self._add_excluded)
        self.remove_excluded_btn = QPushButton("Remove Selected")
        self.remove_excluded_btn.setProperty("class", "Danger")
        self.remove_excluded_btn.clicked.connect(self._remove_excluded)
        exc_btns.addWidget(self.add_excluded_btn)
        exc_btns.addWidget(self.remove_excluded_btn)
        exc_btns.addStretch()

        exc_layout.addWidget(exc_title)
        exc_layout.addWidget(exc_desc)
        exc_layout.addWidget(self.excluded_list, 1)
        exc_layout.addLayout(exc_btns)
        columns.addWidget(exc_panel, 1)

        root.addLayout(columns, 1)

        self.status_label = QLabel("Ready")
        self.status_label.setProperty("class", "Muted")
        root.addWidget(self.status_label)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.load_folders()

    def load_folders(self) -> None:
        self.status_label.setText("Loading folders configuration...")
        self._runner.submit(
            self._client.get_folders,
            on_success=self._apply_folders,
            on_error=lambda exc: self.status_label.setText(f"Error loading folders: {exc}"),
        )

    def _apply_folders(self, resp: FoldersResponse) -> None:
        self._watched = list(resp.watched_folders)
        self._excluded = list(resp.exclude_folders)
        self._render_lists()
        self.status_label.setText(
            f"Loaded {len(self._watched)} source and {len(self._excluded)} excluded directories."
        )

    def _render_lists(self) -> None:
        self.watched_list.clear()
        self.watched_list.addItems(self._watched)
        self.excluded_list.clear()
        self.excluded_list.addItems(self._excluded)

    def _add_watched(self) -> None:
        folder = pick_folder(self, "Add Source Folder")
        if folder and folder not in self._watched:
            self._watched.append(folder)
            self._render_lists()
            self._save_folders()

    def _remove_watched(self) -> None:
        item = self.watched_list.currentItem()
        if item and item.text() in self._watched:
            self._watched.remove(item.text())
            self._render_lists()
            self._save_folders()

    def _add_excluded(self) -> None:
        folder = pick_folder(self, "Add Excluded Folder")
        if folder and folder not in self._excluded:
            self._excluded.append(folder)
            self._render_lists()
            self._save_folders()

    def _remove_excluded(self) -> None:
        item = self.excluded_list.currentItem()
        if item and item.text() in self._excluded:
            self._excluded.remove(item.text())
            self._render_lists()
            self._save_folders()

    def _save_folders(self) -> None:
        self.status_label.setText("Saving folders configuration...")
        watched = list(self._watched)
        excluded = list(self._excluded)

        def _on_saved(res: ActionResult) -> None:
            if res.success:
                self.status_label.setText("Configuration saved successfully.")
            else:
                self.status_label.setText(f"Failed to save: {res.message}")
                self.load_folders()

        def _on_err(exc: Exception) -> None:
            self.status_label.setText(f"Error saving: {exc}")
            self.load_folders()

        self._runner.submit(
            lambda: self._client.update_folders(watched, excluded),
            on_success=_on_saved,
            on_error=_on_err,
        )
