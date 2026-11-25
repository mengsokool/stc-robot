"""Poster sync from STC Link: GET /api/v1/robot/manifest -> files in the media cache dir.

Used only when stc_link.robot_token is set (otherwise media.scan_playlist plays the local
folder as before).

- The manifest is polled with If-None-Match, so an unchanged playlist costs a 304.
- Files are downloaded to a hidden temp name, size-checked against sizeBytes and then
  renamed, so the UI never sees a half-written poster.
- The last good manifest and the files we own are saved in STATE_FILE inside the media dir.
  After a reboot without internet the robot keeps playing what it had. Only files listed
  there are ever deleted; anything else a person put in the folder is left alone.
- When a download fails the previous version of that poster (if any) keeps playing and the
  error is reported in the heartbeat; the next poll retries.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from .media import IMAGE_EXTS, VIDEO_EXTS
from .remote_config import RemoteConfig, parse_remote_config

log = logging.getLogger(__name__)

STATE_FILE = ".stc-manifest.json"
MANAGED_PREFIX = "stc-"
TEMP_SUFFIX = ".part"
KINDS = ("image", "video")
# Some servers send generic types; fall back to these when the URL has no usable extension.
_CONTENT_TYPE_EXTS = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
    "image/svg+xml": ".svg", "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
}


class ManifestAuthError(Exception):
    """STC Link rejected the robot token (401): it was revoked or mistyped."""


@dataclass
class FileRecord:
    """A file in the media dir that this module downloaded and therefore owns."""

    file: str
    version: str
    kind: str
    size_bytes: int

    def to_json(self) -> dict:
        return {"file": self.file, "version": self.version, "kind": self.kind, "sizeBytes": self.size_bytes}

    @staticmethod
    def from_json(data: dict) -> FileRecord | None:
        try:
            record = FileRecord(str(data["file"]), str(data["version"]), str(data["kind"]), int(data["sizeBytes"]))
        except (KeyError, TypeError, ValueError):
            return None
        # Never trust a path from disk blindly: a managed file is a plain name with our prefix.
        if not _is_managed_name(record.file) or record.kind not in KINDS:
            return None
        return record


def _is_managed_name(name: str) -> bool:
    return name.startswith(MANAGED_PREFIX) and "/" not in name and "\\" not in name and ".." not in name


def _parse_items(raw: object) -> list[dict]:
    """Keep only well-formed media entries, de-duplicated by id, in manifest order."""
    if not isinstance(raw, list):
        return []
    items: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        media_id, url, kind = entry.get("id"), entry.get("url"), entry.get("kind")
        size = entry.get("sizeBytes")
        if (
            not isinstance(media_id, str) or not media_id or media_id in seen
            or kind not in KINDS
            or not isinstance(url, str) or urlsplit(url).scheme not in ("https", "http")
            or isinstance(size, bool) or not isinstance(size, int) or size < 0
        ):
            log.warning("manifest: skipping malformed media entry %r", entry.get("id"))
            continue
        seen.add(media_id)
        items.append(entry)
    return items


def file_name_for(item: dict) -> str:
    """Stable, filesystem-safe name per (id, version) so a new version never overwrites a
    file the browser may still be showing, and caches can't serve the old poster."""
    media_id = str(item["id"])
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", media_id)[:48] or hashlib.sha1(media_id.encode()).hexdigest()[:12]
    version = hashlib.sha1(f"{media_id}\0{item.get('version', '')}".encode()).hexdigest()[:10]
    ext = Path(urlsplit(str(item["url"])).path).suffix.lower()
    if ext not in IMAGE_EXTS | VIDEO_EXTS:
        content_type = str(item.get("contentType") or "").split(";")[0].strip().lower()
        ext = _CONTENT_TYPE_EXTS.get(content_type) or mimetypes.guess_extension(content_type) or ""
    return f"{MANAGED_PREFIX}{safe_id}-{version}{ext}"


def build_playlist(items: list[dict], files: dict[str, FileRecord], image_seconds: float) -> list[dict]:
    """Same item shape as media.scan_playlist, in manifest order, downloaded files only."""
    playlist: list[dict] = []
    for item in items:
        record = files.get(item["id"])
        if record is None:
            continue
        entry = {
            "id": f"{item['id']}:{record.version}",
            "name": str(item.get("title") or item["id"]),
            "type": record.kind,
            "url": f"/media/{quote(record.file)}",
        }
        if record.kind == "image":
            duration = item.get("durationSeconds")
            valid = isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 < duration <= 3600
            entry["durationSeconds"] = float(duration) if valid else image_seconds
        playlist.append(entry)
    return playlist


class MediaSync:
    def __init__(
        self,
        media_dir: Path,
        api: httpx.AsyncClient,
        downloads: httpx.AsyncClient,
        max_concurrent_downloads: int = 2,
    ):
        """`api` must carry base_url and the X-Robot-Token header; `downloads` must NOT carry
        the token, since file URLs point at public storage outside STC Link."""
        self.media_dir = media_dir
        self.api = api
        self.downloads = downloads
        self.items: list[dict] = []
        self.files: dict[str, FileRecord] = {}
        self.remote = RemoteConfig()
        self.robot: dict = {}
        # The manifest's config object as received, saved so an offline start re-applies it.
        self._raw_config: dict = {}
        self.error: str | None = None
        self._etag: str | None = None
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent_downloads))

    @property
    def state_path(self) -> Path:
        return self.media_dir / STATE_FILE

    def playlist(self, image_seconds: float) -> list[dict]:
        return build_playlist(self.items, self.files, image_seconds)

    # --- persistence --------------------------------------------------------------

    def load_saved(self) -> bool:
        """Restore the last good manifest so the robot can play offline. True if found."""
        self._remove_stale_temp_files()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as err:
            log.warning("cannot read saved manifest %s: %s", self.state_path, err)
            return False
        if not isinstance(data, dict):
            return False
        manifest = data.get("manifest") if isinstance(data.get("manifest"), dict) else {}
        self.items = _parse_items(manifest.get("media"))
        self._raw_config = manifest.get("config") if isinstance(manifest.get("config"), dict) else {}
        self.remote = parse_remote_config(self._raw_config)
        self.robot = manifest.get("robot") if isinstance(manifest.get("robot"), dict) else {}
        files = data.get("files") if isinstance(data.get("files"), dict) else {}
        self.files = {}
        for media_id, raw in files.items():
            record = FileRecord.from_json(raw) if isinstance(raw, dict) else None
            if record and self._file_ok(record):
                self.files[media_id] = record
        etag = data.get("etag")
        self._etag = etag if isinstance(etag, str) and self._complete() else None
        log.info("loaded saved manifest: %d item(s), %d cached file(s)", len(self.items), len(self.files))
        return True

    def _save(self) -> None:
        data = {
            "etag": self._etag,
            "manifest": {
                "robot": self.robot,
                "config": self._raw_config,
                "media": self.items,
            },
            "files": {media_id: record.to_json() for media_id, record in self.files.items()},
        }
        tmp = self.media_dir / f".{STATE_FILE}{TEMP_SUFFIX}"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _file_ok(self, record: FileRecord) -> bool:
        path = self.media_dir / record.file
        try:
            return path.is_file() and (record.size_bytes == 0 or path.stat().st_size == record.size_bytes)
        except OSError:
            return False

    def _complete(self) -> bool:
        """Every manifest item has its current version on disk."""
        return all(
            (rec := self.files.get(item["id"])) is not None and rec.version == str(item.get("version", ""))
            for item in self.items
        )

    def _remove_stale_temp_files(self) -> None:
        # Leftovers from a download interrupted by a crash or power cut.
        if not self.media_dir.is_dir():
            return
        for path in self.media_dir.glob(f".{MANAGED_PREFIX}*{TEMP_SUFFIX}"):
            path.unlink(missing_ok=True)

    # --- sync ---------------------------------------------------------------------

    async def sync_once(self) -> bool:
        """One poll. Returns True when the playlist or remote config may have changed.
        Never raises (except cancellation): failures land in self.error."""
        try:
            changed = await self._sync()
        except ManifestAuthError:
            self._set_error("STC Link rejected the robot token (401): it was revoked or is wrong")
            return False
        except (httpx.HTTPError, ValueError, OSError) as err:
            self._set_error(f"manifest sync failed: {err}")
            return False
        return changed

    def _set_error(self, message: str | None) -> None:
        if message != self.error:
            if message:
                log.error("%s", message)
            elif self.error:
                log.info("media sync recovered")
        self.error = message

    async def _sync(self) -> bool:
        headers = {"If-None-Match": self._etag} if self._etag and self._complete() else {}
        response = await self.api.get("/api/v1/robot/manifest", headers=headers)
        if response.status_code == 401:
            raise ManifestAuthError()
        if response.status_code == 304:
            self._set_error(None)
            return False
        response.raise_for_status()
        manifest = response.json()
        if not isinstance(manifest, dict) or not isinstance(manifest.get("media"), list):
            raise ValueError("manifest has no media list")

        items = _parse_items(manifest["media"])
        raw_config = manifest.get("config") if isinstance(manifest.get("config"), dict) else {}
        old_files = self.files

        # Download what's new or changed; keep the old version if the download fails.
        wanted = [
            item for item in items
            if (rec := old_files.get(item["id"])) is None
            or rec.version != str(item.get("version", ""))
            or not self._file_ok(rec)
        ]
        self.media_dir.mkdir(parents=True, exist_ok=True)
        results = await asyncio.gather(*(self._download(item) for item in wanted))
        new_files: dict[str, FileRecord] = {}
        failures: list[str] = []
        fetched = {item["id"]: record for item, record in zip(wanted, results)}
        for item in items:
            media_id = item["id"]
            if media_id in fetched:
                record = fetched[media_id]
                if isinstance(record, FileRecord):
                    new_files[media_id] = record
                    continue
                failures.append(f"{item.get('title') or media_id}: {record}")
            if (old := old_files.get(media_id)) is not None and self._file_ok(old):
                new_files[media_id] = old

        # Delete files we own that nothing references any more (removed or replaced posters).
        keep = {record.file for record in new_files.values()}
        for record in old_files.values():
            if record.file not in keep:
                (self.media_dir / record.file).unlink(missing_ok=True)

        self.items = items
        self.files = new_files
        self._raw_config = raw_config
        self.remote = parse_remote_config(raw_config)
        self.robot = manifest.get("robot") if isinstance(manifest.get("robot"), dict) else {}
        # Without every file in place, poll the full manifest again next time so we retry.
        self._etag = response.headers.get("etag") if not failures else None
        self._save()
        log.info(
            "manifest synced: %d item(s), %d downloaded, %d failed",
            len(items), len(wanted) - len(failures), len(failures),
        )
        self._set_error(f"{len(failures)} download(s) failed: " + "; ".join(failures[:3]) if failures else None)
        return True

    async def _download(self, item: dict) -> FileRecord | str:
        """Returns the new record, or an error message."""
        name = file_name_for(item)
        expected = int(item["sizeBytes"])
        target = self.media_dir / name
        tmp = self.media_dir / f".{name}{TEMP_SUFFIX}"
        async with self._semaphore:
            try:
                received = 0
                async with self.downloads.stream("GET", item["url"]) as response:
                    response.raise_for_status()
                    with tmp.open("wb") as out:
                        async for chunk in response.aiter_bytes():
                            received += len(chunk)
                            if expected and received > expected:
                                raise ValueError(f"larger than the {expected} bytes announced")
                            out.write(chunk)
                if expected and received != expected:
                    raise ValueError(f"got {received} of {expected} bytes")
                os.replace(tmp, target)
            except (httpx.HTTPError, ValueError, OSError) as err:
                tmp.unlink(missing_ok=True)
                log.warning("download failed for media %s: %s", item["id"], err)
                return str(err) or type(err).__name__
        return FileRecord(name, str(item.get("version", "")), item["kind"], received)
