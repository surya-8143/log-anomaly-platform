"""Write text files the same way on every OS: UTF-8 with LF line endings.

On Windows, ``Path.write_text`` turns each ``\\n`` into ``\\r\\n`` and uses the ANSI
code page. That breaks the repo's LF rule, and it changes the bytes DVC hashes, so
the same pipeline would record different hashes on Windows and on Linux.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def write_json(path: Path, data: object) -> None:
    """Indented JSON with a final newline (what the pre-commit file checks expect)."""
    write_text(path, json.dumps(data, indent=2) + "\n")


def sha256(path: Path) -> str:
    """The file's SHA-256, read in 1 MiB blocks (a model zip can be large)."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
