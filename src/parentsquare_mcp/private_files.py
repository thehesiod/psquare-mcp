"""Owner-only file writes for session cookies, MFA state and the audit log.

These files hold a reusable ParentSquare session, the login email and tool
arguments with student and parent details, so they must not be readable by
other local users. ``Path.write_text`` honours the umask (usually 0644), so
every writer goes through here instead.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import TextIO

_PRIVATE_MODE = 0o600


def write_private_text(path: Path, text: str) -> None:
    """Atomically replace ``path`` with ``text``, readable only by the owner.

    Writes a temp file created 0600 in the same directory, then renames it over
    the target, so an existing world-readable file is replaced rather than kept.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, _PRIVATE_MODE)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def open_private_append(path: Path) -> TextIO:
    """Open ``path`` for appending, creating it 0600 and tightening an existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, _PRIVATE_MODE)
    os.chmod(path, _PRIVATE_MODE)
    return os.fdopen(fd, "a", encoding="utf-8")
