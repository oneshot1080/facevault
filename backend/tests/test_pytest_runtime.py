from pathlib import Path


def test_tmp_path_is_writable_and_outside_repository(tmp_path):
    marker = tmp_path / "pytest-runtime.txt"
    marker.write_text("ok", encoding="utf-8")
    assert marker.read_text(encoding="utf-8") == "ok"
    repo_root = Path(__file__).resolve().parents[1]
    assert repo_root not in tmp_path.parents
