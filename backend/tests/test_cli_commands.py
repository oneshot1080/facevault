"""Public CLI surface contracts."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def test_cli_help_does_not_advertise_removed_watcher_commands(tmp_path):
    environment = os.environ.copy()
    environment["HOME"] = str(tmp_path)
    environment["USERPROFILE"] = str(tmp_path)

    result = subprocess.run(
        [sys.executable, "-m", "facevault.main", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "run-http" in result.stdout
    assert "install-service" not in result.stdout
    assert "start-service" not in result.stdout
    assert "stop-service" not in result.stdout
    assert "remove-service" not in result.stdout
