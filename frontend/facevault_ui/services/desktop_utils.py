"""Linux desktop integration utilities (KDE Plasma / FreeDesktop dialogs and backend-backed thumbnails)."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import QFileDialog, QWidget

if TYPE_CHECKING:
    from facevault_ui.services.http_client import HttpBackendClient


IMAGE_FILE_DIALOG_FILTER = (
    "Images (*.jpg *.jpeg *.png *.webp *.bmp *.tiff *.tif *.heic *.heif);;All Files (*)"
)


def open_in_default_app(path: str | Path) -> bool:
    """Open a file or folder with the user's default Linux desktop application."""
    target = Path(path)
    if not target.exists():
        return False
    if QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve()))):
        return True
    try:
        subprocess.Popen(["xdg-open", str(target.resolve())])
        return True
    except OSError:
        return False


def reveal_in_file_manager(path: str | Path) -> bool:
    """Highlight *path* in KDE Dolphin / FreeDesktop file manager without blocking the UI thread."""
    target = Path(path).resolve()
    if not target.exists():
        return False

    file_uri = QUrl.fromLocalFile(str(target)).toString()
    dbus_bin = shutil.which("dbus-send")
    dolphin_bin = shutil.which("dolphin")

    def _launch() -> None:
        # 1. FreeDesktop org.freedesktop.FileManager1 (KDE Dolphin, Nautilus, Nemo, Thunar)
        if dbus_bin:
            try:
                result = subprocess.run(
                    [
                        dbus_bin,
                        "--session",
                        "--dest=org.freedesktop.FileManager1",
                        "--type=method_call",
                        "/org/freedesktop/FileManager1",
                        "org.freedesktop.FileManager1.ShowItems",
                        f"array:string:{file_uri}",
                        "string:",
                    ],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass

        # 2. Direct KDE Dolphin --select
        if dolphin_bin:
            try:
                subprocess.Popen([dolphin_bin, "--select", str(target)])
                return
            except OSError:
                pass

        # 3. Fallback: open parent directory
        try:
            subprocess.Popen(["xdg-open", str(target.parent)])
        except OSError:
            pass

    threading.Thread(target=_launch, name="facevault-reveal-file", daemon=True).start()
    return True


def pick_folder(parent: QWidget | None, title: str = "Select Folder", start_dir: str = "") -> str | None:
    initial = start_dir or str(Path.home() / "Pictures")
    if not Path(initial).exists():
        initial = str(Path.home())
    selected = QFileDialog.getExistingDirectory(parent, title, initial)
    return selected.strip() or None


def pick_image_file(parent: QWidget | None, title: str = "Select Image") -> str | None:
    initial = str(Path.home() / "Pictures")
    if not Path(initial).exists():
        initial = str(Path.home())
    path, _ = QFileDialog.getOpenFileName(parent, title, initial, IMAGE_FILE_DIALOG_FILTER)
    return path.strip() or None


def pick_image_files(parent: QWidget | None, title: str = "Select Sample Images") -> list[str]:
    initial = str(Path.home() / "Pictures")
    if not Path(initial).exists():
        initial = str(Path.home())
    paths, _ = QFileDialog.getOpenFileNames(parent, title, initial, IMAGE_FILE_DIALOG_FILTER)
    return [p for p in paths if p and p.strip()]


def load_qimage(
    path: str | Path,
    max_dimension: int = 1600,
    *,
    client: HttpBackendClient | None = None,
) -> QImage | None:
    """Thread-safe image loader returning a QImage (safe to call from worker threads).

    Delegates decoding/scaling (including HEIC/WebP/TIFF/video frames) to the Rust backend
    whenever *client* is provided.
    """
    raw_path = str(path).strip()
    if not raw_path:
        return None
    target = Path(raw_path)

    # Preferred thin-UI path: backend decodes, resizes, caches, and streams compact JPEG bytes
    if client is not None and hasattr(client, "get_media_thumbnail"):
        try:
            raw = client.get_media_thumbnail(str(target), max_dim=max(16, int(max_dimension or 1600)))
            img = QImage()
            if img.loadFromData(raw, "JPEG") and not img.isNull():
                return img
        except Exception:
            pass

    # Lightweight pure-Qt fallback (used in offline UI unit tests when no client is attached)
    if not target.is_file():
        return None
    img = QImage(str(target))
    if img.isNull():
        return None
    if max_dimension > 0 and (img.width() > max_dimension or img.height() > max_dimension):
        return img.scaled(
            max_dimension,
            max_dimension,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return img


def load_pixmap(
    path: str | Path,
    max_dimension: int = 1600,
    *,
    client: HttpBackendClient | None = None,
) -> QPixmap | None:
    """Load a display QPixmap on the GUI thread via ``load_qimage``."""
    img = load_qimage(path, max_dimension, client=client)
    if img is None or img.isNull():
        return None
    pix = QPixmap.fromImage(img)
    return None if pix.isNull() else pix
