"""GPU usage widget for Intel Arc A370M on Windows."""
from __future__ import annotations

import logging
import subprocess
from typing import Optional

from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Label

logger = logging.getLogger(__name__)


def _get_dgpu_luid() -> Optional[int]:
    """Find the dGPU (the one with the largest DedicatedVideoMemory) in the registry
    and return its LUID as an integer.
    """
    import winreg
    try:
        key_path = r"SOFTWARE\Microsoft\DirectX"
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path)
        best_luid = None
        max_vram = -1
        i = 0
        while True:
            try:
                subkey_name = winreg.EnumKey(key, i)
                subkey_path = key_path + "\\" + subkey_name
                subkey = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey_path)
                desc = ""
                luid = None
                vram = 0
                j = 0
                while True:
                    try:
                        name, val, type_ = winreg.EnumValue(subkey, j)
                        if name == "Description":
                            desc = str(val)
                        elif name == "AdapterLuid":
                            luid = int(val)
                        elif name == "DedicatedVideoMemory":
                            vram = int(val)
                        j += 1
                    except OSError:
                        break
                if "basic render" not in desc.lower() and luid is not None:
                    if vram > max_vram:
                        max_vram = vram
                        best_luid = luid
                i += 1
            except OSError:
                break
        return best_luid
    except Exception:
        return None


def _query_intel_gpu_percent() -> Optional[float]:
    """Query 3D and Compute engine utilisation for the dGPU from Windows Performance Counters.
    Returns a float in [0, 100] or None on failure.
    """
    luid = _get_dgpu_luid()
    luid_str = f"0x{0:08x}_0x{luid:08x}" if luid is not None else ""
    luid_filter = f"_luid_{luid_str}_" if luid is not None else ""

    ps_cmd = (
        f'(Get-Counter "\\GPU Engine(*{luid_filter}*engtype_3D*)\\Utilization Percentage",'
        f' "\\GPU Engine(*{luid_filter}*engtype_compute*)\\Utilization Percentage"'
        " -ErrorAction SilentlyContinue).CounterSamples"
        " | Measure-Object -Property CookedValue -Sum"
        " | Select-Object -ExpandProperty Sum"
    )
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        
        # 0x08000000 is CREATE_NO_WINDOW on Windows, preventing terminal rendering locks
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=0x08000000,
            startupinfo=startupinfo,
        )
        raw = result.stdout.strip()
        if not raw:
            return 0.0
        # Defensive conversion in case of localized decimal separator
        return min(100.0, float(raw.replace(",", ".")))
    except Exception as exc:
        logger.debug("GPU query failed: %s", exc)
        return None


class GpuMonitorWidget(Label):
    """Compact label showing GPU % updated every 5 seconds."""

    gpu_pct: reactive[Optional[float]] = reactive(None)
    _query_running = False

    def on_mount(self) -> None:
        self._refresh_gpu()
        self.set_interval(10, self._refresh_gpu)

    def _refresh_gpu(self) -> None:
        if self._query_running:
            return  # Skip if previous query is still running to avoid stacking processes
        self._query_running = True

        import threading
        def worker():
            try:
                pct = _query_intel_gpu_percent()
                self.app.call_from_thread(self._set_gpu_pct, pct)
            except Exception:
                pass
            finally:
                self._query_running = False

        threading.Thread(target=worker, daemon=True).start()

    def _set_gpu_pct(self, pct: Optional[float]) -> None:
        self.gpu_pct = pct

    def watch_gpu_pct(self, value: Optional[float]) -> None:
        if value is None:
            self.update("GPU: N/A")
        else:
            bar_len = int(value / 10)  # 0-10 chars
            bar = "\u2588" * bar_len + "\u2591" * (10 - bar_len)
            self.update(f"GPU [{bar}] {value:5.1f}%")
