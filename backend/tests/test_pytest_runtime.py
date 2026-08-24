from pathlib import Path

from facevault.config import Config


def test_tmp_path_is_writable_and_outside_repository(tmp_path):
    marker = tmp_path / "pytest-runtime.txt"
    marker.write_text("ok", encoding="utf-8")
    assert marker.read_text(encoding="utf-8") == "ok"
    repo_root = Path(__file__).resolve().parents[1]
    assert repo_root not in tmp_path.parents


def test_backend_fixture_never_uses_real_library(session, tmp_path):
    assert Config(session).output_dir.is_relative_to(tmp_path)
