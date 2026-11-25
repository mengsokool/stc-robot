"""Local signage playlist: every image/video in the media folder, in name order.

Prefix files with numbers (01-open-house.jpg, 02-scholarship.mp4) to set the order.
A file named like "poster.15s.jpg" is shown for 15 seconds instead of the default.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}
_DURATION_RE = re.compile(r"\.(\d+(?:\.\d+)?)s$", re.IGNORECASE)


def scan_playlist(media_dir: Path, image_seconds: float) -> list[dict]:
    if not media_dir.is_dir():
        return []
    items: list[dict] = []
    for path in sorted(media_dir.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file() or path.name.startswith("."):
            continue
        ext = path.suffix.lower()
        if ext not in IMAGE_EXTS | VIDEO_EXTS:
            continue
        stat = path.stat()
        item = {
            "id": f"{path.name}:{stat.st_size}:{int(stat.st_mtime)}",
            "name": path.name,
            "type": "video" if ext in VIDEO_EXTS else "image",
            "url": f"/media/{quote(path.name)}",
        }
        if item["type"] == "image":
            match = _DURATION_RE.search(path.stem)
            item["durationSeconds"] = float(match.group(1)) if match else image_seconds
        items.append(item)
    return items
