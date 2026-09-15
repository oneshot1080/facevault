"""Content-addressing helpers shared by ingestion and person samples."""
from __future__ import annotations

import hashlib
from pathlib import Path


from facevault.core.library_paths import to_extended_path


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with to_extended_path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()
