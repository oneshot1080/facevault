"""Staging Area Review page with filters, batch selection, media preview, and all resolution workflows."""
from __future__ import annotations

import json
from pathlib import Path
import time
import uuid

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import (
    ActionResult,
    AutoClassifyResult,
    PersonDto,
    StagingItemDto,
    StagingListResponse,
)
from facevault_ui.services.desktop_utils import pick_image_file
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.policies import (
    KNOWN_SYSTEM_TAGS,
    LocalMediaUriPolicy,
    StagingFilterPolicy,
    StagingPreview,
    StagingResolutionPolicy,
)
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator
from facevault_ui.services.worker import AsyncTaskRunner, AsyncThumbnailLoader
from facevault_ui.widgets.media_preview import ImagePreviewDialog, VideoPreviewDialog


class _StagingCardModel:
    def __init__(self, item: StagingItemDto) -> None:
        self.item = item
        self.is_selected = False
        try:
            self.payload = json.loads(item.payload_json or "{}")
            if not isinstance(self.payload, dict):
                self.payload = {}
        except ValueError:
            self.payload = {}

        item_type = item.item_type
        reason = self.get_str("review_reason")
        if item_type == "uncertain_face":
            if reason == "low_quality_face":
                self.title = "Low-quality face needs a person"
                self.description = (
                    "A face was detected, but it is excluded from automatic recognition and cluster weighting."
                )
            else:
                self.title = "Face match needs review"
                self.description = "The match is too close to auto-assign safely."
            self.primary_action = "Assign person"
            self.secondary_action = "Create person"
        elif item_type == "suggested_person_merge":
            self.title = "Possible duplicate people"
            self.description = "Refinement found one visual cluster spanning two people."
            self.primary_action = "Review merge"
            self.secondary_action = ""
        elif item_type == "suggested_split":
            self.title = "One person may contain two identities"
            self.description = "Choose a destination for each proposed face group."
            self.primary_action = "Split into people"
            self.secondary_action = ""
        elif item_type == "body_hint":
            self.title = "Body-context identity hint"
            self.description = "This suggestion is based on nearby photos and co-occurrence, not a face match."
            self.primary_action = "Accept hint"
            self.secondary_action = ""
        elif item_type == "bulk_import_onboarding":
            self.title = "Imported face cluster needs a person"
            self.description = "Assign this imported cluster or create a new person."
            self.primary_action = "Assign person"
            self.secondary_action = "Create person"
        elif item_type == "unidentified_group":
            self.title = "Unidentified face group"
            self.description = (
                f"{self.get_int('member_count')} photos appear to be the same new person. "
                "Assign them together or create one person."
            )
            self.primary_action = "Assign person"
            self.secondary_action = "Create person"
        elif item_type == "merge_suggestion":
            target_name = self.get_str("target_person_name")
            self.title = f"Smart merge suggestion: {target_name}" if target_name else "Smart merge suggestion"
            self.description = (
                f"Cluster with {self.get_int('member_count')} photo(s) matches {target_name}. Merge into person?"
            )
            self.primary_action = "Gộp ngay"
            self.secondary_action = ""
        else:
            self.title = "Review item"
            self.description = "This item requires a manual decision."
            self.primary_action = "Accept"
            self.secondary_action = ""

        if item.source_state in {"missing", "replacement_pending"}:
            self.primary_action = "Provide source"
            self.description = (
                "The original file is unavailable. Choose a replacement image to continue this identity decision."
            )

        metrics = []
        for key in (
            "target_person_name",
            "similarity_percentage",
            "member_count",
            "quality_score",
            "detection_confidence",
            "distance",
            "confidence",
            "signal",
            "occurrence_count",
        ):
            if key in self.payload:
                metrics.append(f"{key.replace('_', ' ')}: {self.payload[key]}")
        self.metrics = " • ".join(metrics)

        self.original_path = self.get_str("original_path")
        self.has_original_file = LocalMediaUriPolicy.resolve_existing_file(self.original_path) is not None
        self.is_video = (
            bool(self.payload.get("is_video"))
            or LocalMediaUriPolicy.is_video_path(self.original_path)
            or LocalMediaUriPolicy.is_video_path(item.preview_path)
            or ("video" in item.tags)
        )
        preview = StagingPreview.get_image_path(item)
        if preview is None and not self.is_video and self.has_original_file:
            preview = StagingPreview.get_image_path(self.original_path)
        self.preview_file = preview
        known_set = {t.lower() for t in KNOWN_SYSTEM_TAGS}
        self.system_tags = ", ".join(sorted((t for t in item.tags if t.lower() in known_set), key=str.lower))

    def get_str(self, key: str) -> str:
        val = self.payload.get(key)
        return "" if val is None else str(val)

    def get_int(self, key: str) -> int:
        try:
            return int(self.payload.get(key, 0))
        except (TypeError, ValueError):
            return 0


class _ClickablePreviewLabel(QLabel):
    double_clicked = Signal()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class _StagingCardWidget(QFrame):
    selection_changed = Signal()
    action_triggered = Signal(object, str)  # (_StagingCardModel, action)
    preview_requested = Signal(object)

    def __init__(
        self,
        card: _StagingCardModel,
        *,
        thumb_loader: AsyncThumbnailLoader | None = None,
        client: HttpBackendClient | None = None,
        generation: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.card = card
        self.setProperty("class", "Panel")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(14)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(card.is_selected)
        self.checkbox.toggled.connect(self._on_toggled)
        layout.addWidget(self.checkbox, alignment=Qt.AlignmentFlag.AlignVCenter)

        # Preview thumbnail (rendered immediately with placeholder, decoded off the main thread)
        self._preview_lbl = _ClickablePreviewLabel()
        self._preview_lbl.setFixedSize(200, 200)
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._preview_lbl.setStyleSheet(
            "background-color: #1A1A2E; border: 1px solid #2D2D44; border-radius: 6px;"
        )
        self._preview_lbl.setToolTip(
            "Double-click to preview video"
            if card.is_video
            else ("Double-click to view full image" if (card.preview_file or card.has_original_file) else "Image unavailable")
        )
        self._preview_lbl.double_clicked.connect(lambda: self.preview_requested.emit(self.card))

        if card.preview_file and thumb_loader is not None:
            self._preview_lbl.setText("Loading...")
            thumb_loader.request(
                card.preview_file,
                320,
                client=client,
                on_ready=self._apply_preview_pixmap,
                generation=generation,
            )
        else:
            self._preview_lbl.setText("🎬 VIDEO" if card.is_video else "Image unavailable")
        layout.addWidget(self._preview_lbl)

        # Details & Actions
        body = QVBoxLayout()
        body.setSpacing(6)

        title_row = QHBoxLayout()
        lbl_title = QLabel(card.title)
        lbl_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        title_row.addWidget(lbl_title)
        if card.is_video:
            v_badge = QLabel("VIDEO")
            v_badge.setStyleSheet(
                "background-color: #1E293B; color: #38BDF8; padding: 2px 6px; "
                "border-radius: 4px; font-size: 10px; font-weight: 700;"
            )
            title_row.addWidget(v_badge)
        title_row.addStretch()
        body.addLayout(title_row)

        lbl_desc = QLabel(card.description)
        lbl_desc.setWordWrap(True)
        lbl_desc.setProperty("class", "Muted")
        body.addWidget(lbl_desc)

        if card.metrics:
            lbl_metrics = QLabel(card.metrics)
            lbl_metrics.setWordWrap(True)
            lbl_metrics.setProperty("class", "AccentText")
            body.addWidget(lbl_metrics)

        if card.system_tags:
            lbl_tags = QLabel(f"Tags: {card.system_tags}")
            lbl_tags.setProperty("class", "Caption")
            body.addWidget(lbl_tags)

        if card.item.source_state:
            lbl_state = QLabel(f"Source state: {card.item.source_state}")
            lbl_state.setProperty("class", "Caption")
            body.addWidget(lbl_state)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        if card.primary_action:
            btn_pri = QPushButton(card.primary_action)
            btn_pri.setProperty("class", "Primary")
            btn_pri.clicked.connect(lambda: self.action_triggered.emit(self.card, "primary"))
            btns.addWidget(btn_pri)
        if card.secondary_action:
            btn_sec = QPushButton(card.secondary_action)
            btn_sec.clicked.connect(lambda: self.action_triggered.emit(self.card, "secondary"))
            btns.addWidget(btn_sec)
        btn_dismiss = QPushButton("Dismiss (identity decision only)")
        btn_dismiss.clicked.connect(lambda: self.action_triggered.emit(self.card, "dismiss"))
        btns.addWidget(btn_dismiss)
        btns.addStretch()
        body.addLayout(btns)
        body.addStretch()
        layout.addLayout(body, 1)

    def _apply_preview_pixmap(self, pix: QPixmap | None) -> None:
        if pix is not None and not pix.isNull():
            scaled = pix.scaled(
                200,
                200,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._preview_lbl.setText("")
            self._preview_lbl.setPixmap(scaled)
        else:
            self._preview_lbl.setText("🎬 VIDEO" if self.card.is_video else "Image unavailable")

    def _on_toggled(self, state: bool) -> None:
        self.card.is_selected = state
        self.selection_changed.emit()


class StagingPage(QWidget):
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
        self._cards: list[_StagingCardModel] = []
        self._card_widgets: list[_StagingCardWidget] = []
        self._persons: list[PersonDto] = []
        self._page = 0
        self._batch_updating = False
        scan_coordinator.scan_completed.connect(self.load_items)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)

        # Header + action buttons
        header = QHBoxLayout()
        title = QLabel("Staging Area Review")
        title.setProperty("class", "PageTitle")
        header.addWidget(title)
        header.addStretch()

        self.reload_btn = QPushButton("↻ Reload")
        self.reload_btn.clicked.connect(self.load_items)
        self.auto_classify_btn = QPushButton("Auto-classify staging")
        self.auto_classify_btn.setProperty("class", "Primary")
        self.auto_classify_btn.clicked.connect(self._on_auto_classify)
        self.approve_all_btn = QPushButton("Approve all suggestions")
        self.approve_all_btn.clicked.connect(self._on_approve_all)
        self.repair_rescan_btn = QPushButton("Repair paths & rescan sources")
        self.repair_rescan_btn.clicked.connect(self._on_repair_rescan)

        for b in (self.reload_btn, self.auto_classify_btn, self.approve_all_btn, self.repair_rescan_btn):
            header.addWidget(b)
        root.addLayout(header)

        subtitle = QLabel("Review each suggestion with its image, reason, and safe next action.")
        subtitle.setProperty("class", "Muted")
        root.addWidget(subtitle)

        # Filter bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)

        self.item_type_combo = QComboBox()
        self.item_type_combo.addItems(list(StagingFilterPolicy.RECOGNIZED_FILTER_TYPES))
        self.item_type_combo.setFixedWidth(185)
        self.item_type_combo.currentIndexChanged.connect(lambda _: self.load_items())

        self.tag_list = QListWidget()
        self.tag_list.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.tag_list.addItems(list(KNOWN_SYSTEM_TAGS))
        self.tag_list.setFixedSize(210, 68)
        self.tag_list.itemSelectionChanged.connect(self.load_items)

        self.tag_mode_check = QCheckBox("Match ANY tag (OR)")
        self.tag_mode_check.toggled.connect(lambda _: self.load_items())

        self.source_state_combo = QComboBox()
        self.source_state_combo.addItems(["", "missing", "replacement_pending", "data_error", "scan_result_changed"])
        self.source_state_combo.setFixedWidth(180)
        self.source_state_combo.currentIndexChanged.connect(lambda _: self.load_items())

        self.load_more_btn = QPushButton("Load more")
        self.load_more_btn.clicked.connect(self._on_load_more)

        filter_row.addWidget(QLabel("Type:"))
        filter_row.addWidget(self.item_type_combo)
        filter_row.addWidget(QLabel("Tags:"))
        filter_row.addWidget(self.tag_list)
        filter_row.addWidget(self.tag_mode_check)
        filter_row.addWidget(QLabel("Source:"))
        filter_row.addWidget(self.source_state_combo)
        filter_row.addWidget(self.load_more_btn)
        filter_row.addStretch()
        root.addLayout(filter_row)

        # Batch action bar
        batch_bar = QFrame()
        batch_bar.setProperty("class", "Panel")
        b_layout = QHBoxLayout(batch_bar)
        b_layout.setContentsMargins(14, 10, 14, 10)
        b_layout.setSpacing(10)

        self.select_all_cb = QCheckBox("Select all")
        self.select_all_cb.setTristate(True)
        self.select_all_cb.clicked.connect(self._on_select_all_clicked)
        self.selected_count_label = QLabel("0 items selected")
        self.selected_count_label.setProperty("class", "Muted")

        self.batch_assign_btn = QPushButton("Assign selected to person...")
        self.batch_assign_btn.setProperty("class", "Primary")
        self.batch_assign_btn.setEnabled(False)
        self.batch_assign_btn.clicked.connect(self._on_batch_assign)

        self.batch_create_btn = QPushButton("Create person for selected...")
        self.batch_create_btn.setEnabled(False)
        self.batch_create_btn.clicked.connect(self._on_batch_create)

        self.batch_dismiss_btn = QPushButton("Dismiss selected")
        self.batch_dismiss_btn.setEnabled(False)
        self.batch_dismiss_btn.clicked.connect(self._on_batch_dismiss)

        self.deselect_all_btn = QPushButton("Clear selection")
        self.deselect_all_btn.setEnabled(False)
        self.deselect_all_btn.clicked.connect(self._on_deselect_all)

        b_layout.addWidget(self.select_all_cb)
        b_layout.addWidget(self.selected_count_label)
        b_layout.addStretch()
        b_layout.addWidget(self.batch_assign_btn)
        b_layout.addWidget(self.batch_create_btn)
        b_layout.addWidget(self.batch_dismiss_btn)
        b_layout.addWidget(self.deselect_all_btn)
        root.addWidget(batch_bar)

        # Cards scroll area
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._cards_container = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_container)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(10)
        self._cards_layout.addStretch()
        self._scroll.setWidget(self._cards_container)
        root.addWidget(self._scroll, 1)

        self.status_label = QLabel("")
        self.status_label.setProperty("class", "Caption")
        root.addWidget(self.status_label)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self.load_items()

    def _current_filter(self, page: int):
        tags = [item.text() for item in self.tag_list.selectedItems()]
        return StagingFilterPolicy.build(
            filter_type=self.item_type_combo.currentText(),
            tags=tags,
            source_state=self.source_state_combo.currentText(),
            any_tag=self.tag_mode_check.isChecked(),
            page=page,
        )

    def load_items(self) -> None:
        self._page = 0
        self._load_seq += 1
        seq = self._load_seq
        self.reload_btn.setEnabled(False)
        self.status_label.setText("Loading staging items...")
        req = self._current_filter(0)

        cached_persons = list(self._persons)

        def _fetch():
            persons = cached_persons if cached_persons else list(self._client.get_persons().items)
            staging = self._client.get_staging_items(
                filter_type=req.filter_type,
                tags=req.tags,
                tag_mode=req.tag_mode,
                source_state=req.source_state,
                limit=req.limit,
                offset=req.offset,
            )
            # Construct card models (which check file paths on disk) off the UI main thread
            cards = [_StagingCardModel(item) for item in staging.items]
            return persons, staging, cards

        def _done(result: tuple[list[PersonDto], StagingListResponse, list[_StagingCardModel]]) -> None:
            if seq != self._load_seq:
                return
            self._persons, resp, cards = result
            self._cards = cards
            self._rebuild_cards_ui()
            self.status_label.setText(f"Showing {len(self._cards)} of {resp.total} staging item(s).")

        self._runner.submit(
            _fetch,
            on_success=_done,
            on_error=lambda exc: self.status_label.setText(f"Failed to load staging items: {exc}"),
            on_finally=lambda: self.reload_btn.setEnabled(True) if seq == self._load_seq else None,
        )

    def _on_load_more(self) -> None:
        next_page = self._page + 1
        seq = self._load_seq
        req = self._current_filter(next_page)

        def _fetch():
            resp = self._client.get_staging_items(
                filter_type=req.filter_type,
                tags=req.tags,
                tag_mode=req.tag_mode,
                source_state=req.source_state,
                limit=req.limit,
                offset=req.offset,
            )
            new_cards = [_StagingCardModel(item) for item in resp.items]
            return resp, new_cards

        def _done(result: tuple[StagingListResponse, list[_StagingCardModel]]) -> None:
            if seq != self._load_seq:
                return
            resp, new_cards = result
            if new_cards:
                self._page = next_page
                was_empty = not self._cards
                self._cards.extend(new_cards)
                if was_empty:
                    self._rebuild_cards_ui()
                else:
                    self._append_cards_ui(new_cards)
            self.status_label.setText(f"Showing {len(self._cards)} of {resp.total} staging item(s).")

        self._runner.submit(
            _fetch,
            on_success=_done,
            on_error=lambda exc: self.status_label.setText(f"Failed to load more: {exc}"),
        )

    def _create_card_widget(self, card: _StagingCardModel, gen: int) -> _StagingCardWidget:
        widget = _StagingCardWidget(
            card,
            thumb_loader=self._thumb_loader,
            client=self._client,
            generation=gen,
        )
        widget.selection_changed.connect(self._update_batch_state)
        widget.action_triggered.connect(self._on_card_action)
        widget.preview_requested.connect(self._on_preview_card)
        return widget

    def _rebuild_cards_ui(self) -> None:
        gen = self._thumb_loader.next_generation()
        seq = self._load_seq
        self._cards_container.setUpdatesEnabled(False)
        try:
            while self._cards_layout.count() > 0:
                item = self._cards_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self._card_widgets.clear()

            if not self._cards:
                empty = QLabel("No staging items to review.\nAll detected faces have been classified or dismissed.")
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setProperty("class", "Muted")
                empty.setMinimumHeight(180)
                self._cards_layout.addWidget(empty)
                self._cards_layout.addStretch()
                return
        finally:
            self._cards_container.setUpdatesEnabled(True)

        self._update_batch_state()

        # Render the first batch immediately to fill the viewport, then trickle remaining cards
        # in small chunks so the Qt event loop stays 100% responsive to clicks and scrolling.
        cards_snapshot = list(self._cards)
        chunk_size = 8

        def _insert_chunk(start: int = 0) -> None:
            if seq != self._load_seq or gen != self._thumb_loader.current_generation():
                return
            end = min(len(cards_snapshot), start + chunk_size)
            self._cards_container.setUpdatesEnabled(False)
            try:
                count = self._cards_layout.count()
                if count > 0 and self._cards_layout.itemAt(count - 1).widget() is None:
                    self._cards_layout.takeAt(count - 1)
                for card in cards_snapshot[start:end]:
                    widget = self._create_card_widget(card, gen)
                    self._card_widgets.append(widget)
                    self._cards_layout.addWidget(widget)
                self._cards_layout.addStretch()
            finally:
                self._cards_container.setUpdatesEnabled(True)
            if end < len(cards_snapshot):
                QTimer.singleShot(0, lambda next_start=end: _insert_chunk(next_start))

        _insert_chunk(0)

    def _append_cards_ui(self, new_cards: list[_StagingCardModel]) -> None:
        """Append newly loaded cards without destroying or re-fetching existing cards."""
        gen = self._thumb_loader.current_generation()
        self._cards_container.setUpdatesEnabled(False)
        try:
            # Remove trailing stretch before inserting new cards
            count = self._cards_layout.count()
            if count > 0 and self._cards_layout.itemAt(count - 1).widget() is None:
                self._cards_layout.takeAt(count - 1)
            for card in new_cards:
                widget = self._create_card_widget(card, gen)
                self._card_widgets.append(widget)
                self._cards_layout.addWidget(widget)
            self._cards_layout.addStretch()
        finally:
            self._cards_container.setUpdatesEnabled(True)
        self._update_batch_state()

    def _update_batch_state(self) -> None:
        if self._batch_updating:
            return
        selected = sum(1 for c in self._cards if c.is_selected)
        total = len(self._cards)
        self.selected_count_label.setText(
            "1 item selected" if selected == 1 else f"{selected} items selected"
        )

        self.select_all_cb.blockSignals(True)
        if total == 0:
            self.select_all_cb.setEnabled(False)
            self.select_all_cb.setCheckState(Qt.CheckState.Unchecked)
        else:
            self.select_all_cb.setEnabled(True)
            if selected == 0:
                self.select_all_cb.setCheckState(Qt.CheckState.Unchecked)
            elif selected == total:
                self.select_all_cb.setCheckState(Qt.CheckState.Checked)
            else:
                self.select_all_cb.setCheckState(Qt.CheckState.PartiallyChecked)
        self.select_all_cb.blockSignals(False)

        has_sel = selected > 0
        self.batch_assign_btn.setEnabled(has_sel)
        self.batch_create_btn.setEnabled(has_sel)
        self.batch_dismiss_btn.setEnabled(has_sel)
        self.deselect_all_btn.setEnabled(has_sel)

    def _on_select_all_clicked(self) -> None:
        target = any(not c.is_selected for c in self._cards)
        self._batch_updating = True
        try:
            for widget in self._card_widgets:
                widget.card.is_selected = target
                widget.checkbox.setChecked(target)
        finally:
            self._batch_updating = False
        self._update_batch_state()

    def _on_deselect_all(self) -> None:
        self._batch_updating = True
        try:
            for widget in self._card_widgets:
                widget.card.is_selected = False
                widget.checkbox.setChecked(False)
        finally:
            self._batch_updating = False
        self._update_batch_state()

    def _on_preview_card(self, card: _StagingCardModel) -> None:
        if card.is_video:
            resolved = LocalMediaUriPolicy.resolve_existing_file(card.original_path)
            if resolved is None:
                QMessageBox.information(
                    self,
                    "Video preview unavailable",
                    f"Original video file could not be found on disk:\n\n{card.original_path}",
                )
                return
            dlg = VideoPreviewDialog(f"{card.title} — {resolved.name}", str(resolved), self)
            dlg.exec()
            return

        orig = str(LocalMediaUriPolicy.resolve_existing_file(card.original_path) or "")
        crop = str(card.preview_file) if card.preview_file else ""
        if not orig and not crop:
            QMessageBox.information(
                self,
                "Image unavailable",
                f"Original image cannot be found on disk:\n\n{card.original_path}",
            )
            return
        name = Path(orig).name if orig else "Preview"
        dlg = ImagePreviewDialog(
            f"{card.title} — {name}",
            original_path=orig or None,
            crop_path=crop or None,
            client=self._client,
            parent=self,
        )
        dlg.exec()

    def _prompt_select_person(self) -> PersonDto | None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Assign person")
        dlg.resize(440, 420)
        layout = QVBoxLayout(dlg)

        search = QLineEdit()
        search.setPlaceholderText("Search person by name...")
        layout.addWidget(search)

        plist = QListWidget()
        layout.addWidget(plist, 1)

        def _populate(text: str = "") -> None:
            q = text.strip().lower()
            plist.clear()
            for p in self._persons:
                if not q or q in p.name.lower():
                    it = QListWidgetItem(f"{p.name} (ID {p.id})")
                    it.setData(Qt.ItemDataRole.UserRole, p)
                    plist.addItem(it)

        _populate()
        search.textChanged.connect(_populate)
        plist.itemDoubleClicked.connect(lambda _: dlg.accept())

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        layout.addWidget(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        current = plist.currentItem()
        return current.data(Qt.ItemDataRole.UserRole) if current else None

    def _on_card_action(self, card: _StagingCardModel, action: str) -> None:
        if action == "dismiss":
            if card.item.item_type == "merge_suggestion":
                self._runner.submit(
                    lambda: self._client.dismiss_merge_suggestion(card.item.id),
                    on_success=lambda res: self._handle_simple_result(res, "Dismiss failed"),
                    on_error=lambda exc: QMessageBox.warning(self, "Dismiss failed", str(exc)),
                )
            else:
                self._resolve_single(card, "ignored")
            return

        if action == "primary" and card.item.item_type == "merge_suggestion":
            self._runner.submit(
                lambda: self._client.approve_merge_suggestion(card.item.id),
                on_success=lambda res: self._handle_simple_result(res, "Merge failed"),
                on_error=lambda exc: QMessageBox.warning(self, "Merge failed", str(exc)),
            )
            return

        if action == "primary" and card.primary_action == "Provide source":
            self._provide_source(card)
            return

        if action == "primary" and card.item.item_type == "suggested_split":
            self._show_split_dialog(card)
            return

        if action == "primary" and card.item.item_type == "suggested_person_merge":
            self._apply_suggested_merge(card)
            return

        if action in {"primary", "secondary"} and (
            card.primary_action == "Assign person" or card.secondary_action == "Create person"
        ):
            self._show_person_dialog(card, create=(action == "secondary"))
            return

        self._resolve_single(card, "accepted")

    def _handle_simple_result(self, res: ActionResult, error_title: str) -> None:
        if res.success:
            self.load_items()
        else:
            QMessageBox.warning(self, error_title, res.message or error_title)

    def _provide_source(self, card: _StagingCardModel) -> None:
        replacement = pick_image_file(self, "Select Replacement Source Image")
        if not replacement:
            return

        def _checked(check) -> None:
            if not check.accepted and not check.confirmation_required:
                QMessageBox.warning(
                    self,
                    "Replacement rejected",
                    StagingResolutionPolicy.replacement_rejected_message(check.message),
                )
                return
            if check.confirmation_required:
                reply = QMessageBox.question(
                    self,
                    "Confirm replacement",
                    f"Similarity distance: {check.distance:.3f}. Attach this source?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

            def _attached(resp: ActionResult) -> None:
                if not StagingResolutionPolicy.should_reload_after_replacement(resp):
                    QMessageBox.warning(
                        self,
                        "Source not attached",
                        StagingResolutionPolicy.replacement_failure_message(card.item.source_state),
                    )
                    return
                self.load_items()

            self._runner.submit(
                lambda: self._client.attach_staging_replacement(
                    card.item.id, replacement, check.confirmation_required
                ),
                on_success=_attached,
                on_error=lambda exc: QMessageBox.warning(self, "Operation failed", str(exc)),
            )

        self._runner.submit(
            lambda: self._client.check_staging_replacement(card.item.id, replacement),
            on_success=_checked,
            on_error=lambda exc: QMessageBox.warning(self, "Operation failed", str(exc)),
        )

    def _show_person_dialog(self, card: _StagingCardModel, *, create: bool) -> None:
        if create:
            name, ok = QInputDialog.getText(self, "Create person", "Person name:")
            if not ok:
                return
            valid, resolution, err = StagingResolutionPolicy.try_build_person_resolution(
                create=True, name=name, selected_person=None
            )
            if not valid:
                QMessageBox.warning(self, "Cannot confirm assignment", err)
                return
            self._resolve_single(card, resolution)
            return

        person = self._prompt_select_person()
        if person is None:
            return
        valid, resolution, err = StagingResolutionPolicy.try_build_person_resolution(
            create=False, name="", selected_person=person
        )
        if not valid:
            QMessageBox.warning(self, "Cannot confirm assignment", err)
            return

        if card.item.item_type == "bulk_import_onboarding":
            face_ids = [int(f) for f in card.payload.get("face_ids", []) if isinstance(f, int)]

            def _assigned(res: ActionResult) -> None:
                if not res.success:
                    QMessageBox.warning(self, "Assignment failed", StagingResolutionPolicy.failure_message(res))
                    return
                self._resolve_single(card, "accepted")

            self._runner.submit(
                lambda: self._client.assign_faces(face_ids, person_id=person.id),
                on_success=_assigned,
                on_error=lambda exc: QMessageBox.warning(self, "Assignment failed", str(exc)),
            )
            return

        self._resolve_single(card, resolution)

    def _apply_suggested_merge(self, card: _StagingCardModel) -> None:
        source_id = card.get_int("person_id_1")
        target_id = card.get_int("person_id_2")
        if not source_id or not target_id:
            return

        def _run():
            preview = self._client.preview_composite_action("merge_persons", source_id, target_id)
            if not preview.allowed:
                return ActionResult(False, preview.message)
            return self._client.apply_composite_action(
                "merge_persons",
                source_person_id=source_id,
                target_person_id=target_id,
                request_id=uuid.uuid4().hex,
            )

        def _done(res: ActionResult) -> None:
            if res.success:
                self._resolve_single(card, "accepted")
            else:
                QMessageBox.warning(self, "Merge failed", res.message or "Merge could not be applied.")

        self._runner.submit(_run, on_success=_done, on_error=lambda exc: QMessageBox.warning(self, "Error", str(exc)))

    def _show_split_dialog(self, card: _StagingCardModel) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Split into two people")
        dlg.resize(440, 260)
        layout = QVBoxLayout(dlg)

        c1 = QComboBox()
        c2 = QComboBox()
        c1.addItem("(Create new person)", None)
        c2.addItem("(Create new person)", None)
        for p in self._persons:
            c1.addItem(p.name, p.id)
            c2.addItem(p.name, p.id)
        n1 = QLineEdit()
        n1.setPlaceholderText("Group 1 new-person name")
        n2 = QLineEdit()
        n2.setPlaceholderText("Group 2 new-person name")

        layout.addWidget(QLabel("Group 1 destination:"))
        layout.addWidget(c1)
        layout.addWidget(n1)
        layout.addWidget(QLabel("Group 2 destination:"))
        layout.addWidget(c2)
        layout.addWidget(n2)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        layout.addWidget(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        def _dest(combo: QComboBox, edit: QLineEdit) -> dict:
            pid = combo.currentData()
            if pid is not None:
                return {"type": "existing", "person_id": int(pid)}
            return {"type": "new", "name": edit.text().strip()}

        resolution = "split:" + json.dumps({"destinations": [_dest(c1, n1), _dest(c2, n2)]})
        self._resolve_single(card, resolution)

    def _resolve_single(self, card: _StagingCardModel, resolution: str) -> None:
        def _done(res: ActionResult) -> None:
            if not StagingResolutionPolicy.should_remove_card(res):
                QMessageBox.warning(
                    self, "Could not resolve staging item", StagingResolutionPolicy.failure_message(res)
                )
                return
            self.load_items()

        self._runner.submit(
            lambda: self._client.resolve_staging_item(card.item.id, resolution),
            on_success=_done,
            on_error=lambda exc: QMessageBox.warning(self, "Error resolving staging item", str(exc)),
        )

    def _on_batch_assign(self) -> None:
        selected = [c for c in self._cards if c.is_selected]
        if not selected:
            return
        person = self._prompt_select_person()
        if person is None:
            return
        valid, resolution, err = StagingResolutionPolicy.try_build_person_resolution(
            create=False, name="", selected_person=person
        )
        if not valid:
            QMessageBox.warning(self, "Cannot confirm assignment", err)
            return
        self._resolve_batch(selected, resolution)

    def _on_batch_create(self) -> None:
        selected = [c for c in self._cards if c.is_selected]
        if not selected:
            return
        name, ok = QInputDialog.getText(
            self, f"Create person for {len(selected)} selected item(s)", "Person name:"
        )
        if not ok:
            return
        valid, resolution, err = StagingResolutionPolicy.try_build_person_resolution(
            create=True, name=name, selected_person=None
        )
        if not valid:
            QMessageBox.warning(self, "Cannot confirm assignment", err)
            return
        self._resolve_batch(selected, resolution)

    def _on_batch_dismiss(self) -> None:
        selected = [c for c in self._cards if c.is_selected]
        if not selected:
            return
        reply = QMessageBox.question(
            self,
            "Dismiss selected items",
            f"Are you sure you want to dismiss {len(selected)} staging item(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._resolve_batch(selected, "ignored")

    def _resolve_batch(self, cards: list[_StagingCardModel], resolution: str) -> None:
        ids = [c.item.id for c in cards]

        def _done(res: ActionResult) -> None:
            if not StagingResolutionPolicy.should_remove_card(res):
                QMessageBox.warning(
                    self, "Could not resolve staging items", StagingResolutionPolicy.failure_message(res)
                )
                return
            self.load_items()

        self._runner.submit(
            lambda: self._client.resolve_staging_items(ids, resolution),
            on_success=_done,
            on_error=lambda exc: QMessageBox.warning(self, "Error resolving staging items", str(exc)),
        )

    def _on_auto_classify(self) -> None:
        self.auto_classify_btn.setEnabled(False)
        self.auto_classify_btn.setText("Classifying...")

        def _done(res: AutoClassifyResult) -> None:
            self.load_items()
            if res.classified_count > 0:
                QMessageBox.information(
                    self,
                    "Auto-classification complete",
                    f"Successfully auto-classified {res.classified_count} item(s) to known persons.\n\n"
                    f"{res.remaining_count} item(s) remaining for manual review.",
                )
            else:
                QMessageBox.information(
                    self,
                    "Auto-classification complete",
                    "No staging items matched current persons closely enough. You can continue reviewing manually.",
                )

        self._runner.submit(
            self._client.auto_classify_staging,
            on_success=_done,
            on_error=lambda exc: QMessageBox.warning(self, "Auto-classify failed", str(exc)),
            on_finally=lambda: (
                self.auto_classify_btn.setText("Auto-classify staging"),
                self.auto_classify_btn.setEnabled(True),
            ),
        )

    def _on_approve_all(self) -> None:
        self.approve_all_btn.setEnabled(False)
        self.approve_all_btn.setText("Approving...")

        def _done(res: ActionResult) -> None:
            self.load_items()
            if res.success:
                QMessageBox.information(
                    self,
                    "Suggestions approved",
                    "All pending smart merge suggestions were successfully approved.",
                )
            else:
                QMessageBox.warning(self, "Operation failed", res.message)

        self._runner.submit(
            self._client.approve_all_merge_suggestions,
            on_success=_done,
            on_error=lambda exc: QMessageBox.warning(self, "Operation failed", str(exc)),
            on_finally=lambda: (
                self.approve_all_btn.setText("Approve all suggestions"),
                self.approve_all_btn.setEnabled(True),
            ),
        )

    def _on_repair_rescan(self) -> None:
        self.repair_rescan_btn.setEnabled(False)
        self.repair_rescan_btn.setText("Repairing...")

        def _run():
            folders = self._client.get_folders()
            cfg = self._client.get_config()
            output_dir = cfg.settings.get("output_dir", "")
            out_resolved = Path(output_dir).expanduser().resolve() if output_dir else None

            sources = []
            seen: set[str] = set()
            for raw in folders.watched_folders:
                if not raw:
                    continue
                p = Path(raw).expanduser()
                if not p.is_dir():
                    continue
                resolved = p.resolve()
                if out_resolved is not None and resolved == out_resolved:
                    continue
                key = str(resolved)
                if key not in seen:
                    seen.add(key)
                    sources.append(key)

            if not sources:
                return None

            op = self._client.start_scan(sources, force_reprocess=False)
            while True:
                progress = self._client.get_operation(op.id)
                if progress.finished or progress.cancelled:
                    return progress
                time.sleep(0.75)

        def _done(final_op) -> None:
            if final_op is None:
                QMessageBox.information(
                    self,
                    "No source folders to scan",
                    "Add an existing source folder in Scan Sources before repairing staging paths.",
                )
                return
            self.load_items()
            msg = (
                "Source paths were checked and the staging list was refreshed."
                if final_op.errors == 0
                else f"Source paths were checked. {final_op.errors} files could not be processed."
            )
            QMessageBox.information(self, "Repair & rescan complete", msg)

        self._runner.submit(
            _run,
            on_success=_done,
            on_error=lambda exc: QMessageBox.warning(self, "Repair & rescan failed", str(exc)),
            on_finally=lambda: (
                self.repair_rescan_btn.setText("Repair paths & rescan sources"),
                self.repair_rescan_btn.setEnabled(True),
            ),
        )
