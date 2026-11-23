"""Headless PySide6 smoke & interaction tests covering MainWindow and all 10 pages."""
from __future__ import annotations

from pathlib import Path
from PIL import Image
import pytest

from facevault_ui.main_window import MainWindow
from facevault_ui.services.backend_manager import BackendManager
from facevault_ui.widgets.media_preview import ImagePreviewDialog


@pytest.fixture
def live_window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo_root = Path(__file__).resolve().parents[2]
    manager = BackendManager(start_directory=repo_root)
    client = manager.start(timeout=15.0)
    client.update_config({"output_dir": str(tmp_path / "library"), "gpu_backend": "cpu"})

    window = MainWindow(
        manager,
        client,
        auto_benchmark_gpu=False,
        enable_heartbeat=False,
    )
    qtbot.addWidget(window)
    window.show()
    try:
        yield window, client, tmp_path
    finally:
        window.close()
        manager.shutdown()


def test_main_window_navigates_all_ten_pages(qtbot, live_window):
    window, _client, _tmp_path = live_window
    assert window.nav_list.count() == 10
    assert window.stack.count() == 10

    for idx in range(10):
        window.nav_list.setCurrentRow(idx)
        qtbot.wait(50)
        assert window.stack.currentIndex() == idx


def test_dashboard_and_settings_roundtrip(qtbot, live_window):
    window, client, tmp_path = live_window

    # Dashboard loads total photos = 0
    window.nav_list.setCurrentRow(0)
    dash = window.stack.widget(0)
    qtbot.waitUntil(lambda: dash.total_photos_label.text() == "0", timeout=3000)

    # Settings page loads and saves scan_depth + gpu_backend
    window.nav_list.setCurrentRow(9)
    settings_page = window.stack.widget(9)
    qtbot.waitUntil(lambda: settings_page.status_label.text() == "Settings loaded.", timeout=3000)

    new_out = str((tmp_path / "custom_out").resolve())
    settings_page.output_dir_input.setText(new_out)
    settings_page.scan_depth_combo.setCurrentText("2 subfolder levels")
    settings_page.gpu_backend_combo.setCurrentIndex(0)  # openvino
    settings_page.save_btn.click()

    qtbot.waitUntil(lambda: settings_page.status_label.text() == "Settings saved successfully.", timeout=3000)
    cfg = client.get_config()
    assert cfg.settings["output_dir"] == new_out
    assert cfg.settings["scan_depth"] == "2"
    assert cfg.settings["gpu_backend"] == "openvino"


def test_image_preview_dialog_loads_webp_and_toggles_crop(qtbot, tmp_path):
    orig = tmp_path / "full.webp"
    crop = tmp_path / "crop.jpg"
    Image.new("RGB", (320, 240), (120, 80, 200)).save(orig, format="WEBP")
    Image.new("RGB", (120, 120), (200, 140, 80)).save(crop, format="JPEG")

    dlg = ImagePreviewDialog("Preview Test", original_path=str(orig), crop_path=str(crop))
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg._image_label.pixmap() is not None
    assert not dlg._image_label.pixmap().isNull()
    dlg._crop_radio.setChecked(True)
    assert dlg._image_label.pixmap() is not None
    dlg.close()


def test_async_thumbnail_loader_non_blocking_lru_and_cancellation(qtbot, tmp_path):
    import io
    import time
    from facevault_ui.services.worker import AsyncThumbnailLoader

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (40, 180, 90)).save(buf, format="JPEG")
    jpeg_bytes = buf.getvalue()

    calls: list[str] = []

    class _SlowStubClient:
        def get_media_thumbnail(self, path: str, max_dim: int = 256) -> bytes:
            calls.append(path)
            time.sleep(0.08)
            return jpeg_bytes

    client = _SlowStubClient()
    loader = AsyncThumbnailLoader(max_workers=2)
    p1 = str(tmp_path / "nonblock_a.jpg")
    p2 = str(tmp_path / "nonblock_b.jpg")

    # Request returns immediately (does NOT block Qt main thread for 80ms)
    t0 = time.monotonic()
    stale_hits = []
    gen1 = loader.next_generation()
    loader.request(p1, 128, client=client, on_ready=lambda pix: stale_hits.append(pix), generation=gen1)
    assert (time.monotonic() - t0) < 0.05

    # Advance generation immediately -> stale callback must NOT fire
    gen2 = loader.next_generation()
    fresh_hits = []
    loader.request(p2, 128, client=client, on_ready=lambda pix: fresh_hits.append(pix), generation=gen2)
    qtbot.waitUntil(lambda: len(fresh_hits) == 1, timeout=3000)
    assert fresh_hits[0] is not None and not fresh_hits[0].isNull()
    assert stale_hits == []

    # Second request for p2 (as Path object) hits in-memory LRU cache synchronously without calling client again
    prev_calls = len(calls)
    cached_hits = []
    loader.request(tmp_path / "nonblock_b.jpg", 128, client=client, on_ready=lambda pix: cached_hits.append(pix), generation=gen2)
    assert len(cached_hits) == 1 and cached_hits[0] is not None
    assert len(calls) == prev_calls


def test_image_preview_dialog_async_when_client_provided(qtbot, tmp_path):
    import io
    import time

    buf = io.BytesIO()
    Image.new("RGB", (200, 100), (20, 90, 220)).save(buf, format="JPEG")
    jpeg_bytes = buf.getvalue()

    class _SlowThumbClient:
        def get_media_thumbnail(self, path: str, max_dim: int = 1800) -> bytes:
            time.sleep(0.06)
            return jpeg_bytes

    t0 = time.monotonic()
    dlg = ImagePreviewDialog(
        "Async Preview",
        original_path=str(tmp_path / "photo.heic"),
        client=_SlowThumbClient(),
    )
    elapsed = time.monotonic() - t0
    qtbot.addWidget(dlg)
    dlg.show()
    # Constructor must return immediately without waiting for the 60ms backend fetch
    assert elapsed < 0.05
    assert dlg._image_label.text() == "Loading image..."
    qtbot.waitUntil(
        lambda: dlg._image_label.pixmap() is not None and not dlg._image_label.pixmap().isNull(),
        timeout=3000,
    )
    dlg.close()
