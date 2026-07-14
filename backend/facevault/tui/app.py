"""Small Textual integration hooks used by the desktop diagnostics UI."""

import logging

from rich.text import Text
from textual.widgets import RichLog


_logger = logging.getLogger("facevault.tui")


if not getattr(RichLog, "_facevault_write_patched", False):
    _original_write = RichLog.write

    def _write_and_log(self, content, *args, **kwargs):
        plain = content.plain if isinstance(content, Text) else Text.from_markup(str(content)).plain
        widget_id = self.id or "rich-log"
        _logger.info(f"[{widget_id}] {plain}")
        return _original_write(self, content, *args, **kwargs)

    RichLog.write = _write_and_log
    RichLog._facevault_write_patched = True
