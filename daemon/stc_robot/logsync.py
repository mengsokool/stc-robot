"""Sends the conversation log (logs/conversations-YYYY-MM-DD.jsonl, see convlog.py) to STC
Link, where it shows on the dashboard's Logs page. Remembers how far each file was sent in
logs/.uploaded.json, so a network outage only delays entries (files are kept 14 days).
STC Link ignores entries it already has, so sending a batch twice is harmless.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import httpx

log = logging.getLogger(__name__)
ENDPOINT = "/api/agent/live-log"
BATCH = 200
EVERY_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 300.0


class ConversationUploader:
    def __init__(self, folder: Path, client: httpx.AsyncClient):
        self.folder = folder
        self.client = client
        self.state_path = folder / ".uploaded.json"
        self.wake = asyncio.Event()

    def _load(self) -> dict[str, int]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return {k: int(v) for k, v in state.items()} if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict[str, int]) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(self.state_path)

    async def upload_once(self) -> int:
        """Sends everything not sent yet. Returns how many entries were sent; raises on a
        network or server error after saving the progress made so far."""
        state = self._load()
        files = sorted(self.folder.glob("conversations-*.jsonl"))
        # Forget files the conversation log has pruned.
        state = {name: offset for name, offset in state.items() if any(p.name == name for p in files)}
        sent = 0
        for path in files:
            offset = state.get(path.name, 0)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size < offset:  # file was replaced: start over
                offset = 0
            if size == offset:
                continue
            with open(path, "rb") as f:
                f.seek(offset)
                data = f.read(size - offset)
            # Only complete lines: the last one may still be being written.
            end = data.rfind(b"\n") + 1
            if end == 0:
                continue
            batch: list[dict] = []
            consumed = 0  # bytes of the lines in `batch`
            position = 0
            for raw in data[:end].splitlines(keepends=True):
                position += len(raw)
                try:
                    entry = json.loads(raw)
                    if isinstance(entry, dict):
                        batch.append(entry)
                except ValueError:
                    pass  # a broken line is skipped, not retried forever
                if len(batch) >= BATCH:
                    await self._post(batch)
                    sent += len(batch)
                    batch, consumed = [], position
                    state[path.name] = offset + consumed
                    self._save(state)
            if batch:
                await self._post(batch)
                sent += len(batch)
            state[path.name] = offset + end
            self._save(state)
        return sent

    async def _post(self, entries: list[dict]) -> None:
        response = await self.client.post(ENDPOINT, json={"entries": entries})
        response.raise_for_status()

    async def run(self) -> None:
        """Uploads every EVERY_SECONDS, or as soon as `wake` is set (a conversation ended).
        Backs off while STC Link cannot be reached."""
        delay = EVERY_SECONDS
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            try:
                sent = await self.upload_once()
                if sent:
                    log.info("conversation log: sent %d entries to STC Link", sent)
                delay = EVERY_SECONDS
            except (httpx.HTTPError, OSError) as err:
                delay = min(delay * 2, MAX_BACKOFF_SECONDS)
                log.warning("conversation log upload failed (%s), retry in %.0fs", err, delay)
