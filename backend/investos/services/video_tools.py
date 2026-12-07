"""How Prophet runs the video downloader.

yt-dlp is one of Prophet's Python dependencies. It runs through Prophet's own
interpreter (``python -m yt_dlp``), so nothing has to be installed or put on
the PATH, and no separate launcher executable is involved. A different
downloader named in ``YOUTUBE_DOWNLOADER_BIN`` is looked up on the PATH.
"""

import importlib.util
import shutil
import sys

DEFAULT_DOWNLOADER = "yt-dlp"


def downloader_command(configured: str | None) -> list[str] | None:
    """The command that starts the downloader, or None when there is none."""
    name = (configured or "").strip() or DEFAULT_DOWNLOADER
    if name == DEFAULT_DOWNLOADER and importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    path = shutil.which(name)
    return [path] if path else None
