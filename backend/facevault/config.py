"""Application configuration management."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_OUTPUT_DIR: str = str(Path.home() / "Downloads" / "TONG_HOP_ANH")
DEFAULT_STAGING_PREVIEW_DIR: Path = Path.home() / ".facevault" / "staging-previews"

THRESHOLD_PRESETS: dict[str, float] = {
    "strict": 0.65,
    "normal": 0.50,
    "loose":  0.40,
}

GPU_BACKENDS: list[str] = ["directml", "openvino", "cpu"]

IMAGE_EXTENSIONS: set[str] = {
    ".jpg", ".jpeg", ".png", ".bmp",
    ".webp", ".tiff", ".tif",
    ".heic", ".heif",
}

VIDEO_EXTENSIONS: set[str] = {
    ".mp4", ".avi", ".mov", ".mkv", ".flv",
}

DEFAULTS: dict[str, str] = {
    "output_dir":         DEFAULT_OUTPUT_DIR,
    "threshold_preset":   "normal",
    "gpu_backend":        "directml",
    "gpu_device_id":      "0",
    "max_history":        "50",
    "scan_delay_secs":    "2",
    "watch_enabled":      "false",
    "unknown_subdir":     "Unknown",
    "new_faces_subdir":   "New_Faces",
    "no_face_subdir":     "No_Face",
    "scan_depth":         "all",
}

SETTING_KEYS = set(DEFAULTS) | {
    "k_factor", "review_margin", "gpu_execution", "staging_preview_dir",
    "watched_folders", "exclude_folders", "gpu_device_id", "scan_delay_secs",
}


def normalized_path(value: str | os.PathLike[str]) -> Path:
    """Return a comparable absolute path without requiring it to exist."""
    return Path(value).expanduser().resolve(strict=False)


def paths_overlap(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    a, b = normalized_path(left), normalized_path(right)
    # Path.is_relative_to performs a component-aware comparison and is
    # case-insensitive on Windows through pathlib's WindowsPath implementation.
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def validate_setting(key: str, value: Any) -> str:
    """Validate and normalize one externally supplied setting."""
    if key not in SETTING_KEYS:
        raise ValueError(f"Unsupported setting: {key}")
    text = str(value).strip()
    if key in {"output_dir", "staging_preview_dir"}:
        if not text:
            raise ValueError(f"{key} must not be empty")
        return str(normalized_path(text))
    if key in {"threshold_preset"} and text not in THRESHOLD_PRESETS:
        raise ValueError(f"threshold_preset must be one of: {', '.join(THRESHOLD_PRESETS)}")
    if key == "gpu_backend" and text not in GPU_BACKENDS:
        raise ValueError(f"gpu_backend must be one of: {', '.join(GPU_BACKENDS)}")
    if key in {"max_history"}:
        try:
            if int(text) < 1: raise ValueError
        except ValueError:
            raise ValueError("max_history must be a positive integer") from None
    if key == "gpu_device_id":
        try:
            if int(text) < 0: raise ValueError
        except ValueError:
            raise ValueError("gpu_device_id must be a non-negative integer") from None
    if key == "scan_delay_secs":
        try:
            if float(text) < 0: raise ValueError
        except ValueError:
            raise ValueError("scan_delay_secs must be non-negative") from None
    if key in {"scan_depth"} and text not in {"all", "top", "1", "2", "3"}:
        raise ValueError("scan_depth must be all, top, or an integer from 1 to 3")
    if key in {"k_factor", "review_margin"}:
        try:
            number = float(text)
        except ValueError:
            raise ValueError(f"{key} must be numeric") from None
        if not 0 <= number <= 1:
            raise ValueError(f"{key} must be between 0 and 1")
    if key in {"watched_folders", "exclude_folders"}:
        paths = [p.strip() for p in text.split(",") if p.strip()]
        return ",".join(str(normalized_path(p)) for p in paths)
    return text


def validate_folder_sets(watched: list[str], excluded: list[str], output_dir: str | None = None) -> None:
    watched_paths = [normalized_path(p) for p in watched if str(p).strip()]
    excluded_paths = [normalized_path(p) for p in excluded if str(p).strip()]
    for watch in watched_paths:
        for exclude in excluded_paths:
            if paths_overlap(watch, exclude):
                raise ValueError(f"watched and excluded folders overlap: {watch} / {exclude}")
    if output_dir:
        output = normalized_path(output_dir)
        if any(paths_overlap(output, watch) for watch in watched_paths):
            raise ValueError("output directory must not overlap a watched folder")


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

class Config:
    """Thin wrapper around the AppConfig DB table."""

    def __init__(self, session: Session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        from facevault.db.models import AppConfig
        row = self._session.get(AppConfig, key)
        if row is None:
            return DEFAULTS.get(key, default)
        return row.value

    def set(self, key: str, value: Any, *, commit: bool = True) -> None:
        from facevault.db.models import AppConfig
        row = self._session.get(AppConfig, key)
        if row is None:
            row = AppConfig(key=key, value=str(value))
            self._session.add(row)
        else:
            row.value = str(value)
        if commit:
            self._session.commit()

    # ------------------------------------------------------------------
    # Typed helpers
    # ------------------------------------------------------------------
    @property
    def output_dir(self) -> Path:
        return Path(self.get("output_dir") or DEFAULT_OUTPUT_DIR)

    @property
    def staging_preview_dir(self) -> Path:
        return Path(self.get("staging_preview_dir") or DEFAULT_STAGING_PREVIEW_DIR)

    @property
    def threshold(self) -> float:
        preset = self.get("threshold_preset", "normal")
        return THRESHOLD_PRESETS.get(preset or "normal", 0.50)

    @property
    def threshold_preset(self) -> str:
        return self.get("threshold_preset", "normal") or "normal"

    @property
    def gpu_backend(self) -> str:
        return self.get("gpu_backend", "directml") or "directml"

    @property
    def gpu_device_id(self) -> int:
        val = self.get("gpu_device_id", "0")
        try:
            device_id = int(val or 0)
        except Exception:
            device_id = 0
            
        # If it is set to default 0, check if we have multiple GPUs and one is Intel Arc.
        # Intel Arc is typically device 1 in DirectML if Iris Xe is present.
        if device_id == 0:
            try:
                import subprocess
                cmd = "powershell.exe -Command \"Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name\""
                res = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=False)
                devices = [line.strip().lower() for line in res.stdout.splitlines() if line.strip()]
                if len(devices) >= 2:
                    if any("arc" in dev for dev in devices):
                        return 1
            except Exception:
                pass
        return device_id

    @property
    def max_history(self) -> int:
        return int(self.get("max_history", "50") or 50)

    @property
    def scan_delay(self) -> float:
        return float(self.get("scan_delay_secs", "2") or 2)

    @property
    def unknown_subdir(self) -> str:
        return self.get("unknown_subdir", "Unknown") or "Unknown"

    @property
    def new_faces_subdir(self) -> str:
        return self.get("new_faces_subdir", "New_Faces") or "New_Faces"

    @property
    def no_face_subdir(self) -> str:
        return self.get("no_face_subdir", "No_Face") or "No_Face"

    @property
    def scan_depth(self) -> str:
        return self.get("scan_depth", "all") or "all"

    def ensure_output_dirs(self) -> None:
        """Create all output sub-directories."""
        base = self.output_dir
        for sub in [self.no_face_subdir, "Others"]:
            (base / sub).mkdir(parents=True, exist_ok=True)
