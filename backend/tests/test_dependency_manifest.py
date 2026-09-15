"""Release dependency-manifest contracts."""
from __future__ import annotations

import re
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]
RUNTIME_PACKAGES = {
    "click",
    "insightface",
    "numpy",
    "onnxruntime-directml",
    "opencv-python",
    "pillow",
    "rich",
    "scikit-learn",
    "sqlalchemy",
    "sqlite-vec",
    "textual",
}


def _package_name(requirement: str) -> str:
    return re.split(r"[<>=!~; ]", requirement, maxsplit=1)[0].lower()


def test_supported_backend_dependencies_install_from_project_metadata():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    declared = {_package_name(requirement) for requirement in project["dependencies"]}
    assert RUNTIME_PACKAGES <= declared
    assert "ultralytics" not in declared

    dev = {_package_name(requirement) for requirement in project["optional-dependencies"]["dev"]}
    assert {"pyinstaller", "pytest"} <= dev


def test_lock_file_pins_every_declared_runtime_package():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {_package_name(requirement) for requirement in project["dependencies"]}
    lock_lines = [
        line.strip()
        for line in (BACKEND / "requirements.lock").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]

    package_lines = [line for line in lock_lines if not line.startswith("--")]

    assert lock_lines
    assert "--extra-index-url https://download.pytorch.org/whl/xpu" in lock_lines
    assert all(re.match(r"^[A-Za-z0-9_.-]+==[^=\s]+(?:\s*;.+)?$", line) for line in package_lines)
    assert declared <= {_package_name(requirement) for requirement in package_lines}
    assert "ultralytics" not in {_package_name(requirement) for requirement in package_lines}


def test_opencv_pin_remains_compatible_with_the_numpy_runtime():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert "numpy==1.26.4" in project["dependencies"]
    assert "opencv-python==4.11.0.86" in project["dependencies"]


def test_release_build_does_not_mutate_the_selected_python_environment():
    build_script = (BACKEND.parent / "build.ps1").read_text(encoding="utf-8")

    assert "-m pip install" not in build_script
    assert '$env:YOLO_AUTOINSTALL = "False"' in build_script
    assert 'Join-Path "C:\\fv"' in build_script
    assert "GetTempPath" not in build_script


def test_release_build_contains_the_exported_yolo_model_and_self_contained_frontend():
    build_script = (BACKEND.parent / "build.ps1").read_text(encoding="utf-8")

    assert "yolov8n.onnx" in build_script
    assert "--add-data" in build_script
    assert "dotnet publish" in build_script
    assert "--self-contained" in build_script
    assert "true" in build_script
    assert '"--collect-all", "insightface"' not in build_script
    assert '"--collect-all", "onnxruntime"' not in build_script
    assert '"--collect-all", "ultralytics"' not in build_script
    assert '"--exclude-module", "torch"' in build_script


def test_release_build_places_insightface_pose_data_at_its_frozen_lookup_path():
    build_script = (BACKEND.parent / "build.ps1").read_text(encoding="utf-8")

    assert 'meanshape_68.pkl"' in build_script
    assert '$InsightFacePoseData;objects' in build_script
