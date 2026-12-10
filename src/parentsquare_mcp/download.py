from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from parentsquare_mcp.client import PSClient


def download_file(client: PSClient, url: str, download_dir: Path, filename: str | None = None) -> Path:
    """Download a file from URL to local disk.

    Returns the saved file path.
    """
    download_dir.mkdir(parents=True, exist_ok=True)

    if not filename:
        parsed = urlparse(url)
        filename = Path(parsed.path).name or "download"

    # The name may come from the model or from post text: keep only its last
    # component and refuse anything that would land outside download_dir.
    name = Path(filename.replace("\\", "/")).name
    if name in ("", ".", ".."):
        raise ValueError(f"Invalid filename: {filename!r}")

    dest = download_dir / name
    if dest.resolve().parent != download_dir.resolve():
        raise ValueError(f"Filename escapes the download folder: {filename!r}")

    resp = client.get_raw(url, stream=True)
    fd, dest = _create_new(download_dir, name)
    with os.fdopen(fd, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)

    return dest


# O_EXCL refuses any existing entry, including a dangling symlink, so the write can never follow a
# link out of the folder; O_NOFOLLOW (where the OS has it) is a second guard.
_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _create_new(download_dir: Path, name: str) -> tuple[int, Path]:
    """Create `name` in download_dir, or `stem_N.suffix` if taken; return (fd, path)."""
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, counter = name, 0
    while True:
        dest = download_dir / candidate
        try:
            return os.open(dest, _CREATE_FLAGS, 0o644), dest
        except FileExistsError:
            counter += 1
            candidate = f"{stem}_{counter}{suffix}"
