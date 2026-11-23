"""Tests for Linux backend runtime resolution, readiness parsing, and live lifecycle."""
from __future__ import annotations

import os
from pathlib import Path
import stat

from facevault_ui.services.backend_manager import (
    BackendManager,
    BackendRuntimeResolution,
    generate_launch_token,
    parse_readiness_line,
)


def test_parse_readiness_line_valid_and_invalid():
    assert parse_readiness_line('{"status":"ready","port":51234}\n') == 51234
    assert parse_readiness_line('{"status":"starting","port":51234}') is None
    assert parse_readiness_line('{"status":"ready","port":0}') is None
    assert parse_readiness_line('{"status":"ready","port":70000}') is None
    assert parse_readiness_line('{"status":"ready","port":true}') is None
    assert parse_readiness_line("not-json") is None
    assert parse_readiness_line("") is None


def test_generate_launch_token_is_unique_hex():
    t1 = generate_launch_token()
    t2 = generate_launch_token()
    assert len(t1) == 64
    assert t1 != t2


def test_runtime_resolution_prefers_packaged_executable(tmp_path, monkeypatch):
    monkeypatch.delenv("FACEVAULT_PACKAGED_BACKEND", raising=False)
    packaged = tmp_path / "backend" / "facevault-backend"
    packaged.parent.mkdir(parents=True)
    packaged.write_text("#!/bin/sh\n", encoding="utf-8")
    packaged.chmod(packaged.stat().st_mode | stat.S_IXUSR)

    runtime = BackendRuntimeResolution.resolve(tmp_path)
    assert runtime.is_packaged is True
    assert runtime.executable == str(packaged.resolve())


def test_runtime_resolution_finds_source_backend(tmp_path, monkeypatch):
    monkeypatch.delenv("FACEVAULT_PACKAGED_BACKEND", raising=False)
    monkeypatch.delenv("FACEVAULT_PYTHON_PATH", raising=False)
    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "backend" / "pyproject.toml").write_text("[project]\nname='facevault'\n", encoding="utf-8")
    venv_py = repo / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    venv_py.chmod(venv_py.stat().st_mode | stat.S_IXUSR)

    runtime = BackendRuntimeResolution.resolve(repo / "frontend")
    assert runtime.is_packaged is False
    assert runtime.executable == str(venv_py.resolve())
    assert runtime.working_directory == str((repo / "backend").resolve())


def test_live_backend_manager_start_ping_and_shutdown(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo_root = Path(__file__).resolve().parents[2]
    runtime = BackendRuntimeResolution.resolve(repo_root)
    assert runtime.is_packaged is True
    assert runtime.executable.endswith("facevault-backend")
    manager = BackendManager(start_directory=repo_root)
    try:
        client = manager.start(timeout=15.0)
        assert manager.is_healthy() is True
        dashboard = client.get_dashboard()
        assert dashboard.total_photos >= 0
    finally:
        manager.shutdown()
    assert manager.is_healthy() is False
