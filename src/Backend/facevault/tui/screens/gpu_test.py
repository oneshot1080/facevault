"""Screen for testing GPU utilization and benchmarking FaceEngine."""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Label, RichLog, Rule

from facevault.db.database import get_session
from facevault.config import Config
from facevault.engine.face_engine import FaceEngine

logger = logging.getLogger(__name__)


class GpuTestScreen(Container):
    """GPU Diagnostic and Benchmark tab."""

    TITLE = "GPU Test"

    def compose(self) -> ComposeResult:
        yield Label("GPU Diagnostics & Benchmark", classes="section-title")
        yield Label("Verify hardware acceleration and measure inference latency.", classes="section-subtitle")
        yield Rule()

        with VerticalScroll(id="gpu-test-container"):
            yield Label("System GPU Adapters:", classes="subsection-title")
            yield Label("Detecting GPUs...", id="lbl-gpus-list", classes="info-label")
            yield Rule()

            yield Label("Active FaceEngine Configuration:", classes="subsection-title")
            with Horizontal(classes="status-row"):
                yield Label("Engine Status: ", classes="lbl-bold")
                yield Label("Unknown", id="lbl-engine-status")
            with Horizontal(classes="status-row"):
                yield Label("Configured Backend: ", classes="lbl-bold")
                yield Label("Unknown", id="lbl-cfg-backend")
            with Horizontal(classes="status-row"):
                yield Label("Configured GPU Device ID: ", classes="lbl-bold")
                yield Label("Unknown", id="lbl-cfg-device")
            with Horizontal(classes="status-row"):
                yield Label("ONNX Runtime Providers: ", classes="lbl-bold")
                yield Label("Unknown", id="lbl-ort-providers")
            yield Rule()

            yield Label("Benchmark:", classes="subsection-title")
            yield Label("Run 10 iterations of face analysis on a 640x640 frame to measure performance.", classes="section-subtitle")
            with Horizontal(id="gpu-actions"):
                yield Button("⚡ Run GPU Inference Test", variant="primary", id="btn-run-benchmark")
                yield Button("🔄 Refresh Hardware Info", id="btn-refresh-gpu")
            yield Rule()

            yield Label("Inference Log:", classes="subsection-title")
            yield RichLog(id="gpu-bench-log", max_lines=100)

    def on_mount(self) -> None:
        self._load_config_info()
        threading.Thread(target=self._query_system_gpus, daemon=True).start()

    def _load_config_info(self) -> None:
        """Load engine information from database and active face engine."""
        session = get_session()
        try:
            cfg = Config(session)
            self.query_one("#lbl-cfg-backend", Label).update(cfg.gpu_backend.upper())
            self.query_one("#lbl-cfg-device", Label).update(str(cfg.gpu_device_id))

            engine = getattr(self.app, "face_engine", None)
            if engine is None:
                self.query_one("#lbl-engine-status", Label).update("[red]Not Initialised[/red]")
                self.query_one("#lbl-ort-providers", Label).update("None")
                self.query_one("#btn-run-benchmark", Button).disabled = True
            else:
                backend_str = f"[green]Ready ({engine._active_backend.upper()})[/green]"
                self.query_one("#lbl-engine-status", Label).update(backend_str)
                
                # Retrieve active providers
                providers = []
                try:
                    # Access standard providers from detection session
                    if engine._app and 'detection' in engine._app.models:
                        providers = engine._app.models['detection'].session.get_providers()
                except Exception:
                    pass

                prov_str = ", ".join(providers) if providers else "Unknown"
                self.query_one("#lbl-ort-providers", Label).update(prov_str)
                self.query_one("#btn-run-benchmark", Button).disabled = False
        except Exception as e:
            logger.error("Failed loading GPU config info: %s", e)
        finally:
            session.close()

    def _query_system_gpus(self) -> None:
        """Query GPU adapters via PowerShell in the background."""
        try:
            cmd = "powershell.exe -Command \"Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name\""
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=False)
            lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
            
            # Format display list
            if lines:
                formatted = ""
                for idx, name in enumerate(lines):
                    formatted += f"  • Device {idx}: [bold cyan]{name}[/bold cyan]\n"
                self.app.call_from_thread(self.query_one("#lbl-gpus-list", Label).update, formatted)
            else:
                self.app.call_from_thread(self.query_one("#lbl-gpus-list", Label).update, "No GPU adapter detected.")
        except Exception as e:
            self.app.call_from_thread(self.query_one("#lbl-gpus-list", Label).update, f"Error: {e}")

    @on(Button.Pressed, "#btn-refresh-gpu")
    def refresh_info(self) -> None:
        self._load_config_info()
        self.query_one("#lbl-gpus-list", Label).update("Detecting GPUs...")
        threading.Thread(target=self._query_system_gpus, daemon=True).start()
        self.app.notify("Info refreshed", severity="information")

    @on(Button.Pressed, "#btn-run-benchmark")
    def run_benchmark(self) -> None:
        self.query_one("#btn-run-benchmark", Button).disabled = True
        log = self.query_one("#gpu-bench-log", RichLog)
        log.clear()
        log.write("[bold yellow]Starting GPU Inference Benchmark...[/bold yellow]")

        # Run benchmark in a separate thread so UI stays responsive
        threading.Thread(target=self._execute_benchmark, daemon=True).start()

    def _execute_benchmark(self) -> None:
        log = self.query_one("#gpu-bench-log", RichLog)
        engine: Optional[FaceEngine] = getattr(self.app, "face_engine", None)
        
        if engine is None:
            self.app.call_from_thread(log.write, "[red]Error: FaceEngine is not initialised yet![/red]")
            self.app.call_from_thread(self._finish_benchmark)
            return

        try:
            self.app.call_from_thread(log.write, "• Initialising benchmark dataset...")
            # We will measure 10 runs of face detection
            import numpy as np
            dummy_img = np.zeros((640, 640, 3), dtype=np.uint8)

            self.app.call_from_thread(log.write, "• Warming up models (compiling shaders/kernels)...")
            # Warm up
            for w in range(3):
                t0 = time.perf_counter()
                engine._app.get(dummy_img)
                t1 = time.perf_counter()
                self.app.call_from_thread(log.write, f"  - Warm-up {w + 1}: {(t1 - t0)*1000.0:.2f} ms")

            self.app.call_from_thread(log.write, "• Starting iterations...")
            latencies = []
            for i in range(10):
                t0 = time.perf_counter()
                engine._app.get(dummy_img)
                t1 = time.perf_counter()
                dur = (t1 - t0) * 1000.0
                latencies.append(dur)
                self.app.call_from_thread(log.write, f"  - Iteration {i + 1}: {dur:.2f} ms")
                time.sleep(0.01) # Short sleep to avoid total CPU lock

            avg_lat = sum(latencies) / len(latencies)
            self.app.call_from_thread(log.write, f"[bold white]• Average Inference Latency: {avg_lat:.2f} ms[/bold white]")

            # Verdict
            # DirectML / GPU takes < 35ms. CPU takes > 75ms.
            if avg_lat < 35.0:
                self.app.call_from_thread(
                    log.write,
                    f"[bold green]✔ Verdict: GPU Hardware Acceleration is ACTIVE (Avg speed: {avg_lat:.2f} ms)[/bold green]"
                )
                self.app.call_from_thread(
                    self.app.notify,
                    "GPU Test Passed! Hardware acceleration is active.",
                    severity="information"
                )
            else:
                self.app.call_from_thread(
                    log.write,
                    f"[bold red]❌ Verdict: CPU FALLBACK DETECTED (Avg speed: {avg_lat:.2f} ms)[/bold red]\n"
                    f"[yellow]Suggestions:\n"
                    f"  1. Go to Settings tab and set GPU Device to 1 (Intel Arc).\n"
                    f"  2. Make sure backend is set to DirectML.\n"
                    f"  3. Check if onnxruntime-directml is working properly with your GPU drivers.[/yellow]"
                )
                self.app.call_from_thread(
                    self.app.notify,
                    "GPU Fallback detected! Scanning is running on CPU.",
                    severity="warning"
                )

        except Exception as exc:
            self.app.call_from_thread(log.write, f"[bold red]Benchmark failed: {exc}[/bold red]")
        finally:
            self.app.call_from_thread(self._finish_benchmark)

    def _finish_benchmark(self) -> None:
        self.query_one("#btn-run-benchmark", Button).disabled = False
