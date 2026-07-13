"""Custom Suggester for folder and file path auto-completion in Textual."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from textual.suggester import Suggester


class PathSuggester(Suggester):
    """Suggests directory or file paths as the user types."""

    def __init__(self, only_dirs: bool = False, **kw) -> None:
        super().__init__(**kw)
        self.only_dirs = only_dirs

    async def get_suggestion(self, value: str) -> Optional[str]:
        """Generate suggestion based on typed path prefix."""
        if not value:
            return None

        try:
            # 1. Handle drive letters on Windows (e.g., 'd:' -> 'D:\')
            if len(value) == 2 and value[1] == ":" and value[0].isalpha():
                drive = value[0].upper()
                drive_path = Path(f"{drive}:\\")
                if drive_path.exists():
                    return f"{drive}:\\"

            path = Path(value)

            # 2. Determine searching directory and search prefix name
            if value.endswith(("\\", "/")):
                search_dir = path
                prefix = ""
            else:
                search_dir = path.parent
                prefix = path.name.lower()

            if not search_dir.exists() or not search_dir.is_dir():
                return None

            # 3. Scan directory entries
            for entry in search_dir.iterdir():
                if self.only_dirs and not entry.is_dir():
                    continue

                entry_name = entry.name
                if entry_name.lower().startswith(prefix):
                    # Preserve separator style from user input
                    sep = "/" if "/" in value else "\\"
                    suffix = sep if entry.is_dir() else ""
                    
                    suggested_full = str(search_dir / entry_name)
                    if "/" in value:
                        suggested_full = suggested_full.replace("\\", "/")
                    else:
                        suggested_full = suggested_full.replace("/", "\\")

                    if not suggested_full.endswith(sep):
                        suggested_full += suffix

                    # Match case-insensitively and return with typed casing preserved
                    if suggested_full.lower().startswith(value.lower()):
                        return value + suggested_full[len(value):]
        except Exception:
            pass

        return None
