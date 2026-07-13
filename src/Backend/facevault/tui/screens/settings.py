"""Settings screen."""
from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, VerticalScroll
from textual.widgets import Button, Input, Label, Rule, Select


class SettingsScreen(Container):
    """App settings: threshold, output dir, GPU backend, watch mode."""

    TITLE = "Settings"

    def compose(self) -> ComposeResult:
        yield Label("Settings", classes="section-title")
        yield Label("Configure FaceVault behaviour.", classes="section-subtitle")
        yield Rule()

        with VerticalScroll(id="settings-form"):
            # --- Output directory ---
            yield Label("Output Directory", classes="section-title")
            yield Label("Where organised photos are moved to.", classes="section-subtitle")
            from facevault.tui.widgets.path_suggester import PathSuggester
            yield Input(id="input-output-dir", placeholder="C:\\Users\\...\\Downloads\\TONG_HOP_ANH", suggester=PathSuggester(only_dirs=True))
            yield Rule()

            # --- Threshold ---
            yield Label("Recognition Threshold", classes="section-title")
            yield Label("Higher = stricter match required.", classes="section-subtitle")
            yield Select(
                [
                    ("Strict (0.65) — fewer false positives",  "strict"),
                    ("Normal (0.50) — recommended",            "normal"),
                    ("Loose  (0.40) — more matches, less precise", "loose"),
                ],
                id="select-threshold",
                prompt="Select threshold",
            )
            yield Rule()

            # --- GPU Backend ---
            yield Label("GPU Backend", classes="section-title")
            yield Label(
                "DirectML = Intel Arc A370M on Windows. OpenVINO = alternative.",
                classes="section-subtitle",
            )
            yield Select(
                [
                    ("DirectML (Intel Arc / Windows default)", "directml"),
                    ("OpenVINO (requires openvino package)",   "openvino"),
                    ("CPU only",                              "cpu"),
                ],
                id="select-backend",
                prompt="Select backend",
            )
            yield Rule()

            # --- GPU Device ---
            yield Label("GPU Device (DirectML only)", classes="section-title")
            yield Label(
                "Select which GPU device to run on. Integrated GPU is usually 0, discrete Intel Arc is usually 1.",
                classes="section-subtitle",
            )
            yield Select(
                [
                    ("Device 0 (Integrated / Default)", "0"),
                    ("Device 1 (Discrete / Intel Arc)", "1"),
                ],
                id="select-gpu-device",
                prompt="Select GPU device",
            )
            yield Rule()

            # --- Watch mode ---
            yield Label("Watch Mode Delay (seconds)", classes="section-title")
            yield Label("How long to wait after detecting a new file.",
                        classes="section-subtitle")
            yield Input(id="input-scan-delay", placeholder="2")
            yield Rule()

            # --- Scan Depth ---
            yield Label("Scan Depth", classes="section-title")
            yield Label("0 to scan current directory only, 1 for 1 level deep, etc. * for recursive.",
                        classes="section-subtitle")
            yield Input(id="input-scan-depth", placeholder="0")
            yield Rule()

            # --- History ---
            yield Label("Max Undo History", classes="section-title")
            yield Input(id="input-max-history", placeholder="50")
            yield Rule()

            # --- Subdirectory names ---
            yield Label("Sub-directory Names", classes="section-title")
            with Horizontal():
                yield Label("No-face:",   classes="setting-label")
                yield Input(id="input-noface",   placeholder="No_Face")
            with Horizontal():
                yield Label("New faces:", classes="setting-label")
                yield Input(id="input-newface",  placeholder="New_Faces")
            with Horizontal():
                yield Label("Unknown:",  classes="setting-label")
                yield Input(id="input-unknown",  placeholder="Unknown")
            yield Rule()

        with Horizontal(id="settings-footer"):
            yield Button("💾 Save Settings", variant="primary", id="btn-save")
            yield Button("↺ Reset Defaults",                   id="btn-reset")

    def on_mount(self) -> None:
        self._load_settings()

    def _load_settings(self) -> None:
        from facevault.db.database import get_session
        from facevault.config import Config

        session = get_session()
        try:
            cfg = Config(session)
            self.query_one("#input-output-dir",  Input).value = str(cfg.output_dir)
            self.query_one("#input-scan-delay",  Input).value = str(cfg.scan_delay)
            self.query_one("#input-scan-depth",  Input).value = str(cfg.scan_depth)
            self.query_one("#input-max-history", Input).value = str(cfg.max_history)
            self.query_one("#input-noface",       Input).value = cfg.no_face_subdir
            self.query_one("#input-newface",       Input).value = cfg.new_faces_subdir
            self.query_one("#input-unknown",       Input).value = cfg.unknown_subdir

            sel_t = self.query_one("#select-threshold", Select)
            sel_t.value = cfg.threshold_preset

            sel_b = self.query_one("#select-backend", Select)
            sel_b.value = cfg.gpu_backend

            sel_d = self.query_one("#select-gpu-device", Select)
            sel_d.value = str(cfg.gpu_device_id)
        except Exception:
            pass
        finally:
            session.close()

    @on(Button.Pressed, "#btn-save")
    def save_settings(self) -> None:
        from facevault.db.database import get_session
        from facevault.config import Config

        session = get_session()
        try:
            cfg = Config(session)
            cfg.set("output_dir",       self.query_one("#input-output-dir",  Input).value.strip())
            cfg.set("scan_delay_secs",  self.query_one("#input-scan-delay",  Input).value.strip())
            cfg.set("scan_depth",       self.query_one("#input-scan-depth",  Input).value.strip())
            cfg.set("max_history",      self.query_one("#input-max-history", Input).value.strip())
            cfg.set("no_face_subdir",   self.query_one("#input-noface",       Input).value.strip())
            cfg.set("new_faces_subdir", self.query_one("#input-newface",       Input).value.strip())
            cfg.set("unknown_subdir",   self.query_one("#input-unknown",       Input).value.strip())

            sel_t = self.query_one("#select-threshold", Select)
            if sel_t.value != Select.BLANK:
                cfg.set("threshold_preset", sel_t.value)

            sel_b = self.query_one("#select-backend", Select)
            if sel_b.value != Select.BLANK:
                cfg.set("gpu_backend", sel_b.value)

            sel_d = self.query_one("#select-gpu-device", Select)
            if sel_d.value != Select.BLANK:
                cfg.set("gpu_device_id", sel_d.value)

            from facevault.audit import log_audit_event
            log_audit_event("settings_saved", {
                "output_dir": self.query_one("#input-output-dir",  Input).value.strip(),
                "scan_delay_secs": self.query_one("#input-scan-delay",  Input).value.strip(),
                "scan_depth": self.query_one("#input-scan-depth",  Input).value.strip(),
                "max_history": self.query_one("#input-max-history", Input).value.strip(),
                "no_face_subdir": self.query_one("#input-noface",       Input).value.strip(),
                "new_faces_subdir": self.query_one("#input-newface",       Input).value.strip(),
                "unknown_subdir": self.query_one("#input-unknown",       Input).value.strip(),
                "threshold_preset": sel_t.value if sel_t.value != Select.BLANK else None,
                "gpu_backend": sel_b.value if sel_b.value != Select.BLANK else None,
                "gpu_device_id": sel_d.value if sel_d.value != Select.BLANK else None,
            })

            self.app.notify("Settings saved ✔", severity="information")
        except Exception as e:
            self.app.notify(f"Save failed: {e}", severity="error")
        finally:
            session.close()

    @on(Button.Pressed, "#btn-reset")
    def reset_defaults(self) -> None:
        from facevault.db.database import get_session
        from facevault.config import Config, DEFAULTS

        session = get_session()
        try:
            cfg = Config(session)
            for k, v in DEFAULTS.items():
                cfg.set(k, v)
            from facevault.audit import log_audit_event
            log_audit_event("settings_reset", {})
            self.app.notify("Defaults restored")
        finally:
            session.close()

        self._load_settings()
