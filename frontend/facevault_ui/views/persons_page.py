"""Identity Manager (Persons) page with multi-sample enrollment, inline rename, merge, and media preview."""
from __future__ import annotations

from pathlib import Path
import time
import uuid

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import ActionResult, PersonDto, PersonsList
from facevault_ui.services.desktop_utils import pick_folder, pick_image_files
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.policies import LocalMediaUriPolicy, paths_overlap
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator
from facevault_ui.services.worker import AsyncTaskRunner, AsyncThumbnailLoader
from facevault_ui.widgets.media_preview import ImagePreviewDialog, VideoPreviewDialog


def _circular_pixmap(pixmap: QPixmap, size: int = 80) -> QPixmap:
    scaled = pixmap.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (scaled.width() - size) // 2)
    y = max(0, (scaled.height() - size) // 2)
    cropped = scaled.copy(x, y, size, size)
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(0, 0, size, size)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


class _PersonRowWidget(QFrame):
    selected_clicked = Signal(int)
    merge_toggled = Signal(int, bool)
    rename_requested = Signal(int, str)

    def __init__(self, person: PersonDto, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.person = person
        self.setProperty("class", "Card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(checked)
        self.checkbox.toggled.connect(lambda state: self.merge_toggled.emit(self.person.id, state))
        layout.addWidget(self.checkbox)

        mid = QVBoxLayout()
        mid.setSpacing(4)
        self.name_edit = QLineEdit(person.name)
        self.name_edit.editingFinished.connect(self._on_edit_finished)
        meta = QLabel(
            f"ID: {person.id} | Samples: {person.sample_count} | "
            f"Threshold: {(person.dynamic_threshold or 0.0):.3f}"
        )
        meta.setProperty("class", "Caption")
        mid.addWidget(self.name_edit)
        mid.addWidget(meta)
        layout.addLayout(mid, 1)

        badge = QLabel("Active")
        badge.setProperty("class", "SuccessText")
        layout.addWidget(badge)

    def _on_edit_finished(self) -> None:
        new_name = self.name_edit.text().strip()
        if new_name and new_name != self.person.name:
            self.rename_requested.emit(self.person.id, new_name)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.selected_clicked.emit(self.person.id)
        super().mousePressEvent(event)


class PersonsPage(QWidget):
    def __init__(
        self,
        client: HttpBackendClient,
        scan_coordinator: ScanSessionCoordinator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)
        self._thumb_loader = AsyncThumbnailLoader(self)
        self._load_seq = 0
        self._all_persons: list[PersonDto] = []
        self._row_widgets: dict[int, _PersonRowWidget] = {}
        self._checked_ids: set[int] = set()
        self._selected_person_id: int | None = None
        scan_coordinator.scan_completed.connect(self.load_persons)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(14)

        title = QLabel("Identity Manager")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        # Toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.add_person_btn = QPushButton("+ Add Person")
        self.add_person_btn.setProperty("class", "Primary")
        self.add_person_btn.clicked.connect(self._on_add_person)

        self.delete_person_btn = QPushButton("🗑 Delete")
        self.delete_person_btn.setProperty("class", "Danger")
        self.delete_person_btn.setEnabled(False)
        self.delete_person_btn.clicked.connect(self._on_delete_person)

        self.add_sample_btn = QPushButton("+ Add Sample")
        self.add_sample_btn.setEnabled(False)
        self.add_sample_btn.clicked.connect(self._on_add_sample)

        self.sync_folders_btn = QPushButton("🔄 Scan & Retrain")
        self.sync_folders_btn.clicked.connect(self._on_sync_folder)

        self.sync_library_btn = QPushButton("✨ Sync Output Library")
        self.sync_library_btn.clicked.connect(self._on_sync_library)

        self.force_rescan_btn = QPushButton("Force Rescan (replace recognition)")
        self.force_rescan_btn.setProperty("class", "DangerOutline")
        self.force_rescan_btn.clicked.connect(self._on_force_rescan)

        for btn in (
            self.add_person_btn,
            self.delete_person_btn,
            self.add_sample_btn,
            self.sync_folders_btn,
            self.sync_library_btn,
            self.force_rescan_btn,
        ):
            toolbar.addWidget(btn)
        toolbar.addStretch()
        root.addLayout(toolbar)

        # Split content: Left person list | Right details + photos grid
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left column
        left_widget = QWidget()
        left_widget.setMinimumWidth(310)
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 12, 0)
        left_layout.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search by name...")
        self.search_input.textChanged.connect(lambda _: self._render_person_list())
        left_layout.addWidget(self.search_input)

        self.merge_btn = QPushButton("Merge Selected")
        self.merge_btn.setProperty("class", "Primary")
        self.merge_btn.setEnabled(False)
        self.merge_btn.clicked.connect(self._on_merge_selected)
        left_layout.addWidget(self.merge_btn)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setProperty("class", "SuccessText")
        left_layout.addWidget(self.status_label)

        self._list_scroll = QScrollArea()
        self._list_scroll.setWidgetResizable(True)
        self._list_container = QWidget()
        self._list_vbox = QVBoxLayout(self._list_container)
        self._list_vbox.setContentsMargins(0, 0, 0, 0)
        self._list_vbox.setSpacing(8)
        self._list_vbox.addStretch()
        self._list_scroll.setWidget(self._list_container)
        left_layout.addWidget(self._list_scroll, 1)
        splitter.addWidget(left_widget)

        # Right column
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(12, 0, 0, 0)
        right_layout.setSpacing(12)

        details_hdr = QLabel("Identity Details")
        details_hdr.setProperty("class", "SectionTitle")
        right_layout.addWidget(details_hdr)

        details_row = QHBoxLayout()
        details_row.setSpacing(16)

        # Info card
        info_card = QFrame()
        info_card.setProperty("class", "Panel")
        info_card.setFixedWidth(280)
        info_layout = QVBoxLayout(info_card)
        info_layout.setContentsMargins(20, 20, 20, 20)
        info_layout.setSpacing(12)

        self.avatar_label = QLabel("👤")
        self.avatar_label.setFixedSize(84, 84)
        self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_label.setStyleSheet(
            "border: 2px solid #7C3AED; border-radius: 42px; background-color: #1A1A2E; font-size: 32px;"
        )
        info_layout.addWidget(self.avatar_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.detail_name = QLabel("Select a person")
        self.detail_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_name.setStyleSheet("font-size: 18px; font-weight: 700;")
        info_layout.addWidget(self.detail_name)

        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        self.detail_id = QLabel("—")
        self.detail_samples = QLabel("—")
        self.detail_threshold = QLabel("—")
        for row_idx, (k, val_lbl) in enumerate([
            ("Database ID:", self.detail_id),
            ("Sample Count:", self.detail_samples),
            ("Dynamic Threshold:", self.detail_threshold),
        ]):
            k_lbl = QLabel(k)
            k_lbl.setProperty("class", "Muted")
            grid.addWidget(k_lbl, row_idx, 0)
            grid.addWidget(val_lbl, row_idx, 1)
        info_layout.addLayout(grid)
        info_layout.addStretch()
        details_row.addWidget(info_card)

        # Photos grid panel
        photos_panel = QFrame()
        photos_panel.setProperty("class", "Panel")
        p_layout = QVBoxLayout(photos_panel)
        p_layout.setContentsMargins(16, 16, 16, 16)
        p_layout.setSpacing(10)

        p_title = QLabel("Associated Photos & Samples (Double-click to preview)")
        p_title.setProperty("class", "SectionTitle")
        p_layout.addWidget(p_title)

        self.photos_grid = QListWidget()
        self.photos_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.photos_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.photos_grid.setUniformItemSizes(True)
        self.photos_grid.setIconSize(QSize(136, 116))
        self.photos_grid.setGridSize(QSize(156, 152))
        self.photos_grid.setSpacing(8)
        self.photos_grid.setWordWrap(False)
        self.photos_grid.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.photos_grid.setMovement(QListWidget.Movement.Static)
        self.photos_grid.itemDoubleClicked.connect(self._on_photo_double_clicked)
        p_layout.addWidget(self.photos_grid, 1)
        details_row.addWidget(photos_panel, 1)

        right_layout.addLayout(details_row, 1)
        splitter.addWidget(right_widget)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.load_persons()

    def _set_status(self, message: str, css_class: str = "SuccessText") -> None:
        self.status_label.setText(message)
        self.status_label.setProperty("class", css_class)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _selected_person(self) -> PersonDto | None:
        if self._selected_person_id is None:
            return None
        return next((p for p in self._all_persons if p.id == self._selected_person_id), None)

    def load_persons(self) -> None:
        self._load_seq += 1
        seq = self._load_seq

        def _done(plist: PersonsList) -> None:
            if seq != self._load_seq:
                return
            self._on_persons_loaded(plist)

        self._runner.submit(
            self._client.get_persons,
            on_success=_done,
            on_error=lambda exc: self._set_status(f"Error: {exc}", "ErrorText"),
        )

    def _on_persons_loaded(self, plist: PersonsList) -> None:
        new_items = list(plist.items)
        if new_items == self._all_persons and self._row_widgets:
            return
        prev_selected_paths = (
            self._selected_person().photo_paths if self._selected_person() is not None else None
        )
        self._all_persons = new_items
        valid_ids = {p.id for p in self._all_persons}
        self._checked_ids &= valid_ids
        if self._selected_person_id not in valid_ids:
            self._selected_person_id = None
        self._render_person_list()
        self._update_merge_button()
        cur_selected = self._selected_person()
        if cur_selected is not None and prev_selected_paths == cur_selected.photo_paths:
            self.detail_name.setText(cur_selected.name)
            self.detail_samples.setText(str(cur_selected.sample_count))
            self.detail_threshold.setText(f"{(cur_selected.dynamic_threshold or 0.0):.4f}")
        else:
            self._render_selected_details()

    def _apply_row_selection_styles(self) -> None:
        for pid, row in self._row_widgets.items():
            row.setObjectName("PersonCard")
            if pid == self._selected_person_id:
                row.setStyleSheet("#PersonCard { border: 1px solid #7C3AED; background-color: #1E1B4B; }")
            else:
                row.setStyleSheet("")

    def _render_person_list(self) -> None:
        self._list_container.setUpdatesEnabled(False)
        try:
            while self._list_vbox.count() > 0:
                item = self._list_vbox.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self._row_widgets.clear()

            query = self.search_input.text().strip().lower()
            for person in self._all_persons:
                if query and query not in person.name.lower():
                    continue
                row = _PersonRowWidget(person, checked=(person.id in self._checked_ids))
                row.setObjectName("PersonCard")
                if person.id == self._selected_person_id:
                    row.setStyleSheet("#PersonCard { border: 1px solid #7C3AED; background-color: #1E1B4B; }")
                row.selected_clicked.connect(self._select_person)
                row.merge_toggled.connect(self._on_merge_toggled)
                row.rename_requested.connect(self._on_rename_person)
                self._row_widgets[person.id] = row
                self._list_vbox.addWidget(row)
            self._list_vbox.addStretch()
        finally:
            self._list_container.setUpdatesEnabled(True)

    def _select_person(self, person_id: int) -> None:
        if self._selected_person_id == person_id:
            return
        self._selected_person_id = person_id
        self._apply_row_selection_styles()
        self._render_selected_details()

    def _on_merge_toggled(self, person_id: int, checked: bool) -> None:
        if checked:
            self._checked_ids.add(person_id)
        else:
            self._checked_ids.discard(person_id)
        self._update_merge_button()

    def _update_merge_button(self) -> None:
        self.merge_btn.setEnabled(len(self._checked_ids) == 2)

    def _render_selected_details(self) -> None:
        person = self._selected_person()
        self.delete_person_btn.setEnabled(person is not None)
        self.add_sample_btn.setEnabled(person is not None)
        gen = self._thumb_loader.next_generation()
        self.photos_grid.setUpdatesEnabled(False)
        try:
            self.photos_grid.clear()
        finally:
            self.photos_grid.setUpdatesEnabled(True)

        self.avatar_label.setPixmap(QPixmap())
        self.avatar_label.setText("👤")

        if person is None:
            self.detail_name.setText("Select a person")
            self.detail_id.setText("—")
            self.detail_samples.setText("—")
            self.detail_threshold.setText("—")
            return

        self.detail_name.setText(person.name)
        self.detail_id.setText(str(person.id))
        self.detail_samples.setText(str(person.sample_count))
        self.detail_threshold.setText(f"{(person.dynamic_threshold or 0.0):.4f}")

        avatar_state = {"set": False}
        photo_paths = list(person.photo_paths)
        chunk_size = 24
        placeholder_pix = QPixmap(136, 116)
        placeholder_pix.fill(QColor("#1A1A2E"))
        placeholder_icon = QIcon(placeholder_pix)
        tile_hint = QSize(148, 144)

        def _populate_chunk(start: int = 0) -> None:
            if gen != self._thumb_loader.current_generation():
                return
            end = min(len(photo_paths), start + chunk_size)
            image_requests: list[tuple[QListWidgetItem, str, str]] = []
            self.photos_grid.setUpdatesEnabled(False)
            try:
                for raw_path in photo_paths[start:end]:
                    clean_path = LocalMediaUriPolicy.normalize_path(raw_path)
                    is_video = LocalMediaUriPolicy.is_video_path(clean_path)
                    name = Path(clean_path).name if clean_path else "Unknown"
                    item = QListWidgetItem(placeholder_icon, f"🎬 {name}" if is_video else name)
                    item.setSizeHint(tile_hint)
                    item.setToolTip(clean_path)
                    item.setData(Qt.ItemDataRole.UserRole, clean_path)
                    self.photos_grid.addItem(item)
                    if not is_video and clean_path:
                        image_requests.append((item, clean_path, name))
            finally:
                self.photos_grid.setUpdatesEnabled(True)

            for item, clean_path, name in image_requests:
                def _apply(
                    pix: QPixmap | None,
                    *,
                    target_item: QListWidgetItem = item,
                    target_name: str = name,
                    req_gen: int = gen,
                ) -> None:
                    if req_gen != self._thumb_loader.current_generation():
                        return
                    if pix is not None and not pix.isNull():
                        target_item.setIcon(QIcon(pix))
                        if not avatar_state["set"]:
                            avatar_state["set"] = True
                            self.avatar_label.setText("")
                            self.avatar_label.setPixmap(_circular_pixmap(pix, 80))
                    else:
                        target_item.setText(f"⚠ {target_name}")

                self._thumb_loader.request(
                    clean_path,
                    220,
                    client=self._client,
                    on_ready=_apply,
                    generation=gen,
                )

            if end < len(photo_paths):
                QTimer.singleShot(0, lambda next_start=end: _populate_chunk(next_start))

        _populate_chunk(0)

    def _on_photo_double_clicked(self, item: QListWidgetItem) -> None:
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        resolved = LocalMediaUriPolicy.resolve_existing_file(path)
        if resolved is None:
            self._set_status(f"Media unavailable: file not found ({Path(path).name})", "ErrorText")
            return
        if LocalMediaUriPolicy.is_video_path(str(resolved)):
            dlg = VideoPreviewDialog(resolved.name, str(resolved), self)
            dlg.exec()
        else:
            dlg = ImagePreviewDialog(
                resolved.name,
                original_path=str(resolved),
                client=self._client,
                parent=self,
            )
            dlg.exec()

    def _on_add_person(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Add New Person")
        dlg.resize(500, 230)
        layout = QVBoxLayout(dlg)

        layout.addWidget(QLabel("Name"))
        name_input = QLineEdit()
        name_input.setPlaceholderText("Enter person name...")
        layout.addWidget(name_input)

        layout.addWidget(QLabel("Sample Photo(s) (1–5 multi-angle anchors recommended)"))
        selected_paths: list[str] = []
        path_row = QHBoxLayout()
        path_input = QLineEdit()
        path_input.setPlaceholderText("Sample photo path(s)...")
        browse_btn = QPushButton("📁 Browse")
        path_row.addWidget(path_input, 1)
        path_row.addWidget(browse_btn)
        layout.addLayout(path_row)

        count_label = QLabel("0 sample(s) selected (1–5 recommended)")
        count_label.setProperty("class", "Caption")
        layout.addWidget(count_label)

        def _browse() -> None:
            files = pick_image_files(dlg, "Select Sample Photo(s)")
            for f in files:
                if f not in selected_paths:
                    selected_paths.append(f)
            path_input.setText("; ".join(selected_paths))
            count_label.setText(f"{len(selected_paths)} sample(s) selected (1–5 recommended)")

        browse_btn.clicked.connect(_browse)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = name_input.text().strip()
        if not name:
            return
        extra = [p.strip() for p in path_input.text().replace(",", ";").split(";") if p.strip()]
        all_samples = list(dict.fromkeys(selected_paths + extra))

        self._set_status(f"Enrolling person '{name}' with {len(all_samples)} sample(s)...", "WarningText")

        def _call() -> ActionResult:
            if all_samples:
                return self._client.enroll_person(name=name, sample_paths=all_samples)
            return self._client.create_person(name, "")

        def _done(res: ActionResult) -> None:
            if res.success:
                self._set_status(f"Successfully enrolled person: {name}", "SuccessText")
                self.load_persons()
            else:
                self._set_status(f"Failed to enroll person: {res.message}", "ErrorText")

        self._runner.submit(_call, on_success=_done, on_error=lambda exc: self._set_status(f"Error: {exc}", "ErrorText"))

    def _on_delete_person(self) -> None:
        person = self._selected_person()
        if person is None:
            return
        reply = QMessageBox.question(
            self,
            "Delete Person",
            f"Are you sure you want to delete {person.name}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._set_status(f"Deleting person ID {person.id} ({person.name})...", "WarningText")

        def _done(res: ActionResult) -> None:
            if res.success:
                self._set_status(f"Successfully deleted person ID {person.id}", "SuccessText")
                self.load_persons()
            else:
                self._set_status(f"Failed to delete person: {res.message}", "ErrorText")

        self._runner.submit(
            lambda: self._client.delete_person(person.id),
            on_success=_done,
            on_error=lambda exc: self._set_status(f"Error: {exc}", "ErrorText"),
        )

    def _on_add_sample(self) -> None:
        person = self._selected_person()
        if person is None:
            return
        files = pick_image_files(self, f"Add Sample Photo(s) for {person.name}")
        if not files:
            return

        self._set_status(f"Adding {len(files)} sample(s) to {person.name}...", "WarningText")

        def _done(res: ActionResult) -> None:
            if res.success:
                self._set_status(f"Successfully added sample photo(s) to {person.name}", "SuccessText")
                self.load_persons()
            else:
                self._set_status(f"Failed to add sample photo(s): {res.message}", "ErrorText")

        self._runner.submit(
            lambda: self._client.enroll_person(name=None, sample_paths=files, person_id=person.id),
            on_success=_done,
            on_error=lambda exc: self._set_status(f"Error: {exc}", "ErrorText"),
        )

    def _on_rename_person(self, person_id: int, new_name: str) -> None:
        self._set_status(f"Renaming to {new_name}...", "WarningText")

        def _done(res: ActionResult) -> None:
            if res.success:
                self._set_status(f"Successfully renamed to {new_name}", "SuccessText")
                self.load_persons()
            else:
                self._set_status(f"Failed: {res.message}", "ErrorText")
                self.load_persons()

        self._runner.submit(
            lambda: self._client.rename_person(person_id, new_name),
            on_success=_done,
            on_error=lambda exc: (self._set_status(f"Error: {exc}", "ErrorText"), self.load_persons()),
        )

    def _on_merge_selected(self) -> None:
        selected = [p for p in self._all_persons if p.id in self._checked_ids]
        if len(selected) != 2:
            return

        # Step 1: Choose merge direction explicitly
        dir_dlg = QDialog(self)
        dir_dlg.setWindowTitle("Choose merge direction")
        dir_layout = QVBoxLayout(dir_dlg)
        dir_layout.addWidget(QLabel("Merge source (will be archived)"))
        src_combo = QComboBox()
        tgt_combo = QComboBox()
        for p in selected:
            src_combo.addItem(f"{p.name} (ID {p.id})", p.id)
            tgt_combo.addItem(f"{p.name} (ID {p.id})", p.id)
        src_combo.setCurrentIndex(0)
        tgt_combo.setCurrentIndex(1)
        dir_layout.addWidget(src_combo)
        dir_layout.addWidget(QLabel("Merge target (will survive)"))
        dir_layout.addWidget(tgt_combo)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dir_dlg.accept)
        btns.rejected.connect(dir_dlg.reject)
        dir_layout.addWidget(btns)

        if dir_dlg.exec() != QDialog.DialogCode.Accepted:
            return
        src_id = int(src_combo.currentData())
        tgt_id = int(tgt_combo.currentData())
        if src_id == tgt_id:
            self._set_status("Merge cancelled: choose two different source and target identities.", "WarningText")
            return

        source = next(p for p in selected if p.id == src_id)
        target = next(p for p in selected if p.id == tgt_id)
        self._set_status(f"Previewing merge {source.name} into {target.name}...", "WarningText")

        def _on_preview(preview) -> None:
            if not preview.allowed:
                self._set_status(f"Merge preview rejected: {preview.message}", "ErrorText")
                return
            prev_dlg = QDialog(self)
            prev_dlg.setWindowTitle("Review merge preview")
            prev_dlg.resize(580, 420)
            p_lay = QVBoxLayout(prev_dlg)
            text = QPlainTextEdit()
            text.setReadOnly(True)
            text.setPlainText(f"{preview.message}\n\n{preview.preview_json}")
            p_lay.addWidget(text, 1)
            p_btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            p_btns.button(QDialogButtonBox.StandardButton.Ok).setText("Apply: move subclusters → merge → audit")
            p_btns.accepted.connect(prev_dlg.accept)
            p_btns.rejected.connect(prev_dlg.reject)
            p_lay.addWidget(p_btns)

            if prev_dlg.exec() != QDialog.DialogCode.Accepted:
                self._set_status("Merge cancelled after preview.", "WarningText")
                return

            self._set_status(f"Applying merge {source.name} into {target.name}...", "WarningText")

            def _applied(res: ActionResult) -> None:
                if res.success:
                    self._set_status(f"Merged {source.name} -> {target.name} successfully.", "SuccessText")
                    self._checked_ids.clear()
                    self.load_persons()
                else:
                    self._set_status(f"Merge failed: {res.message}", "ErrorText")

            self._runner.submit(
                lambda: self._client.apply_composite_action(
                    "merge_persons",
                    source_person_id=source.id,
                    target_person_id=target.id,
                    request_id=uuid.uuid4().hex,
                ),
                on_success=_applied,
                on_error=lambda exc: self._set_status(f"Error: {exc}", "ErrorText"),
            )

        self._runner.submit(
            lambda: self._client.preview_composite_action("merge_persons", source.id, target.id),
            on_success=_on_preview,
            on_error=lambda exc: self._set_status(f"Error: {exc}", "ErrorText"),
        )

    def _on_sync_library(self) -> None:
        self.sync_library_btn.setEnabled(False)
        self._set_status("Syncing & training identities from output folder...", "WarningText")

        def _done(res: ActionResult) -> None:
            self._set_status(res.message or "Output library synced.", "SuccessText")
            self.load_persons()

        self._runner.submit(
            self._client.sync_library,
            on_success=_done,
            on_error=lambda exc: self._set_status(f"Sync library error: {exc}", "ErrorText"),
            on_finally=lambda: self.sync_library_btn.setEnabled(True),
        )

    def _on_sync_folder(self) -> None:
        folder = pick_folder(self, "Select Folder to Scan & Retrain")
        if not folder:
            return
        self._run_blocking_folder_scan(folder, force_reprocess=False, label="Sync")

    def _on_force_rescan(self) -> None:
        folder = pick_folder(self, "Select Folder to Force Rescan")
        if not folder:
            return

        def _after_config(cfg) -> None:
            output_dir = cfg.settings.get("output_dir", "")
            if output_dir and paths_overlap(folder, output_dir):
                self._set_status(
                    "Force rescan cancelled: the selected folder overlaps the configured output directory.",
                    "WarningText",
                )
                return
            reply = QMessageBox.warning(
                self,
                "Force Rescan (replace recognition)",
                "Old recognition results for files in this folder will be deleted and rebuilt. "
                "This cannot be undone. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._run_blocking_folder_scan(folder, force_reprocess=True, label="Force rescan")

        self._runner.submit(
            self._client.get_config,
            on_success=_after_config,
            on_error=lambda exc: self._set_status(f"Force rescan error: {exc}", "ErrorText"),
        )

    def _run_blocking_folder_scan(self, folder: str, *, force_reprocess: bool, label: str) -> None:
        self._set_status(f"Starting {label.lower()} for folder: {folder}...", "WarningText")

        def _poll():
            op = self._client.start_scan([folder], force_reprocess=force_reprocess)
            while True:
                progress = self._client.get_operation(op.id)
                if progress.finished or progress.cancelled:
                    return progress
                time.sleep(0.75)

        def _done(final_op) -> None:
            self._set_status(
                f"{label} completed ({final_op.processed}/{final_op.total}, errors: {final_op.errors}).",
                "SuccessText" if final_op.errors == 0 else "WarningText",
            )
            self.load_persons()

        self._runner.submit(
            _poll,
            on_success=_done,
            on_error=lambda exc: self._set_status(f"{label} error: {exc}", "ErrorText"),
        )
