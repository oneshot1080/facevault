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

    def set(self, key: str, value: Any) -> None:
        from facevault.db.models import AppConfig
        row = self._session.get(AppConfig, key)
        if row is None:
            row = AppConfig(key=key, value=str(value))
            self._session.add(row)
        else:
            row.value = str(value)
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
