"""Metadata and AI analysis details widget for photo previewing."""
from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
from typing import Optional

from PIL import Image
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual.widgets import Static

logger = logging.getLogger(__name__)


class ImagePreviewWidget(Static):
    """Displays photo metadata, AI face analysis, and system preview instructions."""

    DEFAULT_CSS = """
    ImagePreviewWidget {
        width: 1fr;
        height: 1fr;
        border: solid #2d2d44;
        background: #0a0a12;
        padding: 1 2;
    }
    """

    _current_load_id = 0

    def __init__(self, **kw) -> None:
        super().__init__("[dim]No image selected[/dim]", **kw)

    def update_image(self, path_str: str) -> None:
        """Load metadata and run face analysis in a background thread."""
        if not path_str:
            self.update("[dim]No image selected[/dim]")
            return

        p = Path(path_str)
        if not p.exists() or not p.is_file():
            self.update("[yellow]File not found[/yellow]")
            return

        # Check supported image types
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
            self.update("[red]Unsupported image format[/red]")
            return

        # Increment load ID to invalidate previous pending threads
        self._current_load_id += 1
        load_id = self._current_load_id

        # Show immediate loading status
        self.update("[dim]Loading photo details...[/dim]")

        engine = getattr(self.app, "face_engine", None)

        import threading
        def worker():
            try:
                # 1. Quick Metadata Extraction (fast because PIL only reads headers)
                img = Image.open(p)
                width, height = img.size
                size_bytes = p.stat().st_size
                
                if size_bytes >= 1024 * 1024:
                    size_str = f"{size_bytes / (1024 * 1024):.2f} MB"
                else:
                    size_str = f"{size_bytes / 1024:.2f} KB"
                    
                mod_time = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")

                details = {
                    "filename": p.name,
                    "size": size_str,
                    "resolution": f"{width} x {height} px",
                    "modified": mod_time,
                    "ai_status": "Analyzing faces...",
                    "ai_faces": "",
                }

                # Update UI with metadata first so it feels instant
                self.app.call_from_thread(self._safe_update_details, load_id, details)

                # 2. Run Face Detection
                if engine is not None:
                    try:
                        res = engine.analyze_image(p)
                        if res.has_face:
                            details["ai_status"] = "[green]Analysis Completed[/green]"
                            details["ai_faces"] = f"{res.face_count} face(s) detected"
                        else:
                            details["ai_status"] = "[yellow]Analysis Completed[/yellow]"
                            details["ai_faces"] = "No faces detected"
                    except Exception as e:
                        details["ai_status"] = f"[red]AI Error: {e}[/red]"
                else:
                    details["ai_status"] = "[dim]AI Engine offline[/dim]"

                # Update UI with final AI results
                self.app.call_from_thread(self._safe_update_details, load_id, details)

            except Exception as exc:
                logger.error("Failed to load photo metadata: %s", exc)
                self.app.call_from_thread(self._safe_update_error, load_id, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _safe_update_details(self, load_id: int, details: dict) -> None:
        """Update widget with rendered metadata panel."""
        if load_id != self._current_load_id:
            return

        # Build a beautiful Rich table
        table = Table.grid(padding=(0, 1))
        table.add_column(style="dim purple", justify="right", width=12)
        table.add_column(style="bold white")

        table.add_row("File:", details["filename"])
        table.add_row("Size:", details["size"])
        table.add_row("Resolution:", details["resolution"])
        table.add_row("Modified:", details["modified"])
        
        # Spacer row
        table.add_row("", "")
        
        # Use Text.from_markup for AI Status because it contains styles like [green]
        table.add_row("AI Status:", Text.from_markup(details["ai_status"]))
        if details["ai_faces"]:
            table.add_row("Faces:", details["ai_faces"])

        # Construct full display with header and space preview instructions using Group
        from rich.console import Group
        
        title = Text("📄 PHOTO DETAILS\n\n", style="bold purple")
        
        instruction = Text()
        instruction.append("\n\n💡 Press ", style="dim")
        instruction.append("Space", style="bold magenta")
        instruction.append(" to open in default system photo viewer.", style="dim")

        group = Group(title, table, instruction)
        self.update(Panel(group, border_style="purple", expand=True))

    def _safe_update_error(self, load_id: int, error_str: str) -> None:
        if load_id == self._current_load_id:
            self.update(f"[red]Error loading metadata:\n{error_str}[/red]")
