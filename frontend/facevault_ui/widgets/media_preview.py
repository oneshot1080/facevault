"""Native Qt6 image zoom viewer and QtMultimedia video preview dialogs."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.desktop_utils import (
    load_pixmap,
    load_qimage,
    open_in_default_app,
    reveal_in_file_manager,
)
from facevault_ui.services.worker import AsyncTaskRunner


class ImagePreviewDialog(QDialog):
    """Full-resolution image viewer with zoom controls and optional Full/Face-crop toggle."""

    def __init__(
        self,
        title: str,
        *,
        original_path: str | None = None,
        crop_path: str | None = None,
        client: object | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(980, 740)

        self._original_path = original_path
        self._crop_path = crop_path
        self._runner = AsyncTaskRunner(self)
        self._loading = False
        self._full_pixmap: QPixmap | None = None
        self._crop_pixmap: QPixmap | None = None
        self._active_pixmap: QPixmap | None = None
        self._zoom = 1.0

        # When backed by the HTTP client, load asynchronously so the dialog opens immediately.
        # When no client is attached (offline unit tests), load local files immediately.
        if client is None:
            self._full_pixmap = load_pixmap(original_path, 1800) if original_path else None
            self._crop_pixmap = load_pixmap(crop_path, 800) if crop_path else None
            self._active_pixmap = self._full_pixmap or self._crop_pixmap
        else:
            self._loading = bool(original_path or crop_path)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        # Optional Full Photo vs Face Crop switch
        self._mode_widget = QWidget()
        mode_bar = QHBoxLayout(self._mode_widget)
        mode_bar.setContentsMargins(0, 0, 0, 0)
        self._full_radio = QRadioButton("Full photo (Original)")
        self._crop_radio = QRadioButton("Face crop")
        self._full_radio.setChecked(True)
        group = QButtonGroup(self)
        group.addButton(self._full_radio)
        group.addButton(self._crop_radio)
        self._full_radio.toggled.connect(self._on_mode_changed)
        mode_bar.addWidget(self._full_radio)
        mode_bar.addWidget(self._crop_radio)
        mode_bar.addStretch()
        self._mode_widget.setVisible(
            self._full_pixmap is not None and self._crop_pixmap is not None
        )
        layout.addWidget(self._mode_widget)

        # Zoom controls
        zoom_bar = QHBoxLayout()
        btn_zoom_out = QPushButton("− Zoom Out")
        btn_zoom_fit = QPushButton("Fit")
        btn_zoom_in = QPushButton("+ Zoom In")
        self._zoom_label = QLabel("100%")
        self._zoom_label.setProperty("class", "Muted")
        btn_zoom_out.clicked.connect(lambda: self._adjust_zoom(0.8))
        btn_zoom_fit.clicked.connect(self._reset_zoom)
        btn_zoom_in.clicked.connect(lambda: self._adjust_zoom(1.25))
        zoom_bar.addWidget(btn_zoom_out)
        zoom_bar.addWidget(btn_zoom_fit)
        zoom_bar.addWidget(btn_zoom_in)
        zoom_bar.addWidget(self._zoom_label)
        zoom_bar.addStretch()
        layout.addLayout(zoom_bar)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image_label = QLabel()
        self._image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll.setWidget(self._image_label)
        layout.addWidget(self._scroll, 1)

        if original_path:
            path_lbl = QLabel(original_path)
            path_lbl.setWordWrap(True)
            path_lbl.setProperty("class", "Caption")
            layout.addWidget(path_lbl)

        footer = QHBoxLayout()
        if original_path and Path(original_path).is_file():
            btn_open = QPushButton("Open in Default Viewer")
            btn_open.clicked.connect(lambda: open_in_default_app(original_path))
            btn_reveal = QPushButton("Open File Location")
            btn_reveal.clicked.connect(lambda: reveal_in_file_manager(original_path))
            footer.addWidget(btn_open)
            footer.addWidget(btn_reveal)
        footer.addStretch()
        btn_close = QPushButton("Close")
        btn_close.setProperty("class", "Primary")
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        layout.addLayout(footer)

        if self._loading:
            self._image_label.setText("Loading image...")
            self._load_async(client)
        else:
            self._render_pixmap()

    def _load_async(self, client: object) -> None:
        orig_path = self._original_path
        crop_path = self._crop_path

        def _fetch() -> tuple[QImage | None, QImage | None]:
            full_img = load_qimage(orig_path, 1800, client=client) if orig_path else None
            crop_img = load_qimage(crop_path, 800, client=client) if crop_path else None
            return full_img, crop_img

        def _done(result: tuple[QImage | None, QImage | None]) -> None:
            full_img, crop_img = result
            self._loading = False
            self._full_pixmap = (
                QPixmap.fromImage(full_img) if (full_img is not None and not full_img.isNull()) else None
            )
            self._crop_pixmap = (
                QPixmap.fromImage(crop_img) if (crop_img is not None and not crop_img.isNull()) else None
            )
            self._mode_widget.setVisible(
                self._full_pixmap is not None and self._crop_pixmap is not None
            )
            if self._crop_radio.isChecked() and self._crop_pixmap is not None:
                self._active_pixmap = self._crop_pixmap
            else:
                self._active_pixmap = self._full_pixmap or self._crop_pixmap
            self._render_pixmap()

        def _err(_exc: Exception) -> None:
            self._loading = False
            self._render_pixmap()

        self._runner.submit(_fetch, on_success=_done, on_error=_err)

    def _on_mode_changed(self, checked: bool) -> None:
        self._active_pixmap = self._full_pixmap if checked else self._crop_pixmap
        self._zoom = 1.0
        self._render_pixmap()

    def _adjust_zoom(self, factor: float) -> None:
        self._zoom = max(0.25, min(4.0, self._zoom * factor))
        self._render_pixmap()

    def _reset_zoom(self) -> None:
        self._zoom = 1.0
        self._render_pixmap()

    def _render_pixmap(self) -> None:
        if self._active_pixmap is None or self._active_pixmap.isNull():
            self._image_label.setText("Image unavailable")
            return
        self._zoom_label.setText(f"{int(self._zoom * 100)}%")
        base_w = min(self._active_pixmap.width(), 920)
        base_h = min(self._active_pixmap.height(), 560)
        target_w = max(1, int(base_w * self._zoom))
        target_h = max(1, int(base_h * self._zoom))
        scaled = self._active_pixmap.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._image_label.setPixmap(scaled)


class VideoPreviewDialog(QDialog):
    """Native QtMultimedia video player dialog with fallback to system media player."""

    def __init__(self, title: str, video_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(960, 680)
        self._video_path = video_path
        self._seeking = False

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        self._error_banner = QLabel()
        self._error_banner.setWordWrap(True)
        self._error_banner.setProperty("class", "ErrorText")
        self._error_banner.hide()
        layout.addWidget(self._error_banner)

        self._video_widget = QVideoWidget()
        self._video_widget.setMinimumSize(640, 400)
        layout.addWidget(self._video_widget, 1)

        self._audio_output = QAudioOutput(self)
        self._audio_output.setVolume(0.8)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio_output)
        self._player.setVideoOutput(self._video_widget)

        # Seek slider + timestamps
        seek_row = QHBoxLayout()
        self._pos_label = QLabel("00:00")
        self._pos_label.setProperty("class", "Caption")
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, 0)
        self._slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self._slider.sliderReleased.connect(self._on_slider_released)
        self._dur_label = QLabel("00:00")
        self._dur_label.setProperty("class", "Caption")
        seek_row.addWidget(self._pos_label)
        seek_row.addWidget(self._slider, 1)
        seek_row.addWidget(self._dur_label)
        layout.addLayout(seek_row)

        # Controls toolbar
        controls = QHBoxLayout()
        btn_play = QPushButton("▶ Play")
        btn_pause = QPushButton("⏸ Pause")
        btn_external = QPushButton("Open in Default Media Player")
        btn_reveal = QPushButton("Open File Location")
        btn_close = QPushButton("Close")
        btn_close.setProperty("class", "Primary")

        btn_play.clicked.connect(self._player.play)
        btn_pause.clicked.connect(self._player.pause)
        btn_external.clicked.connect(lambda: open_in_default_app(self._video_path))
        btn_reveal.clicked.connect(lambda: reveal_in_file_manager(self._video_path))
        btn_close.clicked.connect(self.accept)

        controls.addWidget(btn_play)
        controls.addWidget(btn_pause)
        controls.addWidget(btn_external)
        controls.addWidget(btn_reveal)
        controls.addStretch()
        controls.addWidget(btn_close)
        layout.addLayout(controls)

        path_lbl = QLabel(video_path)
        path_lbl.setWordWrap(True)
        path_lbl.setProperty("class", "Caption")
        layout.addWidget(path_lbl)

        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.errorOccurred.connect(self._on_error)

        self._player.setSource(QUrl.fromLocalFile(str(Path(video_path).resolve())))
        self._player.play()

    @staticmethod
    def _fmt_ms(ms: int) -> str:
        secs = max(0, ms // 1000)
        return f"{secs // 60:02d}:{secs % 60:02d}"

    def _on_position_changed(self, pos: int) -> None:
        self._pos_label.setText(self._fmt_ms(pos))
        if not self._seeking:
            self._slider.setValue(pos)

    def _on_duration_changed(self, dur: int) -> None:
        self._slider.setRange(0, max(0, dur))
        self._dur_label.setText(self._fmt_ms(dur))

    def _on_slider_released(self) -> None:
        self._seeking = False
        self._player.setPosition(self._slider.value())

    def _on_error(self, _error: QMediaPlayer.Error, error_string: str) -> None:
        self._error_banner.setText(
            f"Playback issue: {error_string or 'Unsupported codec'}. "
            "Click 'Open in Default Media Player' to play externally."
        )
        self._error_banner.show()

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self._player.stop()
            self._player.setSource(QUrl())
        except Exception:
            pass
        super().closeEvent(event)

    def done(self, result: int) -> None:
        try:
            self._player.stop()
            self._player.setSource(QUrl())
        except Exception:
            pass
        super().done(result)
