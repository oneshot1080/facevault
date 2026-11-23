"""GPU Hardware & OpenVINO Inference Benchmark page."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from facevault_ui.services.contracts import ConfigResponse, GpuBenchmarkResponse
from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.worker import AsyncTaskRunner


class GpuTestPage(QWidget):
    def __init__(self, client: HttpBackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._runner = AsyncTaskRunner(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("GPU Hardware & Benchmark")
        title.setProperty("class", "PageTitle")
        root.addWidget(title)

        cards = QHBoxLayout()
        cards.setSpacing(16)

        gpu_card = QFrame()
        gpu_card.setProperty("class", "Panel")
        gpu_layout = QVBoxLayout(gpu_card)
        gpu_layout.setContentsMargins(16, 14, 16, 14)
        lbl1 = QLabel("Detected Compute / Graphics Device")
        lbl1.setProperty("class", "Muted")
        self.gpu_name_label = QLabel("Intel Arc / OpenVINO Device")
        self.gpu_name_label.setProperty("class", "SectionTitle")
        self.gpu_name_label.setWordWrap(True)
        gpu_layout.addWidget(lbl1)
        gpu_layout.addWidget(self.gpu_name_label)
        cards.addWidget(gpu_card, 1)

        backend_card = QFrame()
        backend_card.setProperty("class", "Panel")
        backend_layout = QVBoxLayout(backend_card)
        backend_layout.setContentsMargins(16, 14, 16, 14)
        lbl2 = QLabel("Active Execution Backend")
        lbl2.setProperty("class", "Muted")
        self.backend_label = QLabel("OPENVINO")
        self.backend_label.setProperty("class", "SuccessText")
        backend_layout.addWidget(lbl2)
        backend_layout.addWidget(self.backend_label)
        cards.addWidget(backend_card, 1)
        root.addLayout(cards)

        bench_panel = QFrame()
        bench_panel.setProperty("class", "Panel")
        bench_layout = QVBoxLayout(bench_panel)
        bench_layout.setContentsMargins(16, 16, 16, 16)
        bench_layout.setSpacing(10)

        b_title = QLabel("ONNX Inference Benchmark (10 Iterations)")
        b_title.setProperty("class", "SectionTitle")
        b_desc = QLabel("Validate face detection inference throughput using OpenVINO / ONNX Runtime on Linux.")
        b_desc.setProperty("class", "Caption")

        self.run_btn = QPushButton("🚀 Run Performance Benchmark")
        self.run_btn.setProperty("class", "Primary")
        self.run_btn.clicked.connect(self._on_run_benchmark)

        self.result_console = QPlainTextEdit()
        self.result_console.setObjectName("BenchmarkLog")
        self.result_console.setReadOnly(True)
        self.result_console.setPlainText("Click button above to start the benchmark run...")

        bench_layout.addWidget(b_title)
        bench_layout.addWidget(b_desc)
        bench_layout.addWidget(self.run_btn)
        bench_layout.addWidget(self.result_console, 1)
        root.addWidget(bench_panel, 1)

        self.status_label = QLabel("Ready")
        self.status_label.setProperty("class", "Muted")
        root.addWidget(self.status_label)

    def set_client(self, client: HttpBackendClient) -> None:
        self._client = client

    def on_activated(self) -> None:
        self._runner.submit(
            self._client.get_config,
            on_success=self._on_config_loaded,
        )

    def _on_config_loaded(self, cfg: ConfigResponse) -> None:
        backend = cfg.settings.get("gpu_backend", "openvino")
        self.backend_label.setText(backend.upper())

    def _on_run_benchmark(self) -> None:
        self.run_btn.setEnabled(False)
        self.status_label.setText("Running benchmark...")
        self.result_console.setPlainText(
            "Initializing ONNX Runtime session...\n"
            "Loading Face Identification engine components...\n"
            "Warming up execution pipeline...\n"
        )

        def _done(res: GpuBenchmarkResponse) -> None:
            self.gpu_name_label.setText(res.device_name)
            self.backend_label.setText(res.backend_used.upper())
            provider_label = (
                "OpenVINO Execution Provider (Intel Linux)"
                if "openvino" in res.backend_used.lower()
                else "CPU Execution Provider (ONNX Runtime)"
            )
            self.result_console.appendPlainText(
                f"Session initialized on backend: {res.backend_used}\n"
                f"Executed 10 inference iterations\n"
                f"-------------------------------------------\n"
                f"Success: Benchmark complete.\n"
                f"Device Name: {res.device_name}\n"
                f"Execution Speed: {res.iterations_per_second:.2f} FPS / iterations per second\n"
                f"ONNX Execution Provider: {provider_label}\n"
                f"-------------------------------------------\n"
                f"Status: OK."
            )
            self.status_label.setText("Benchmark complete.")

        def _err(exc: Exception) -> None:
            self.result_console.appendPlainText(f"\nError running benchmark: {exc}")
            self.status_label.setText("Benchmark failed.")

        self._runner.submit(
            self._client.run_gpu_benchmark,
            on_success=_done,
            on_error=_err,
            on_finally=lambda: self.run_btn.setEnabled(True),
        )
