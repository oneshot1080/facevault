"""Contract tests for HttpBackendClient against the live Rust loopback HTTP server."""
from __future__ import annotations

from pathlib import Path
import pytest

from facevault_ui.services.backend_manager import BackendManager
from facevault_ui.services.contracts import BackendException
from facevault_ui.services.http_client import HttpBackendClient


@pytest.fixture
def live_client(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo_root = Path(__file__).resolve().parents[2]
    manager = BackendManager(start_directory=repo_root)
    client = manager.start(timeout=15.0)
    client.update_config({"output_dir": str(tmp_path / "output"), "gpu_backend": "cpu"})
    try:
        yield client, tmp_path
    finally:
        manager.shutdown()


def test_client_health_config_folders_and_dashboard(live_client):
    client, tmp_path = live_client

    health = client.ping()
    assert health.status == "ok"

    dash = client.get_dashboard()
    assert dash.total_photos == 0
    assert dash.active_persons == 0

    cfg = client.get_config()
    assert cfg.settings["gpu_backend"] == "cpu"

    updated = client.update_config({"scan_depth": "2", "gpu_backend": "openvino"})
    assert updated.settings["scan_depth"] == "2"
    assert updated.settings["gpu_backend"] == "openvino"

    watched = tmp_path / "pictures"
    watched.mkdir()
    res = client.update_folders([str(watched)], [])
    assert res.success is True
    folders = client.get_folders()
    assert str(watched.resolve()) in folders.watched_folders


def test_client_unauthorized_raises_backend_exception(live_client):
    client, _tmp_path = live_client
    bad_client = HttpBackendClient(client.base_url, "wrong-token")
    try:
        with pytest.raises(BackendException) as exc_info:
            bad_client.ping()
        assert exc_info.value.code == "unauthorized"
    finally:
        bad_client.close()


def test_client_persons_staging_and_events_queries(live_client):
    client, _tmp_path = live_client
    persons = client.get_persons()
    assert persons.items == ()

    staging = client.get_staging_items(filter_type="all", tags=["unidentified"], tag_mode="any")
    assert staging.items == ()
    assert staging.total == 0

    events = client.get_event_log("all", limit=10, offset=0)
    assert events.limit == 10
    assert isinstance(events.items, tuple)
