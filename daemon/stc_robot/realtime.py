"""Instant updates from STC Link.

The daemon keeps a Server-Sent Events stream open to STC Link's
GET /api/v1/robot/events (authenticated with the robot token, like every other
STC Link call). STC Link relays a "something changed" signal whenever settings,
posters or this robot's token change; on each signal we re-fetch the manifest right
away instead of waiting for the next poll. The signal carries no data.

STC Link closes the stream every ~30 minutes so the token is re-checked; we reconnect
at once, and back off on errors. The minute-by-minute manifest poll stays as the
fallback, so losing this stream only makes updates slower, never wrong.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

EVENTS_PATH = "/api/v1/robot/events"
# STC Link sends a keep-alive comment every ~25s; a longer silence means a dead stream.
READ_TIMEOUT_SECONDS = 75


@dataclass
class SseEvent:
    event: str
    data: str


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[SseEvent]:
    """Minimal Server-Sent Events parser (event/data fields, blank line = dispatch)."""
    event = "message"
    data: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r")
        if line == "":
            if data or event != "message":
                yield SseEvent(event, "\n".join(data))
            event, data = "message", []
        elif line.startswith(":"):
            continue  # comments: keep-alive / connected
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


class RealtimeListener:
    def __init__(self, robot_api: httpx.AsyncClient, on_signal: Callable[[], Awaitable[None] | None]):
        # robot_api carries base_url and the X-Robot-Token header.
        self._robot_api = robot_api
        self._on_signal = on_signal
        self.connected = False
        self.error: str | None = None

    async def run(self) -> None:
        backoff = 2.0
        while True:
            try:
                await self._stream()
                backoff = 2.0  # server closed it on schedule: reconnect right away
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - network/server errors: back off and retry
                self.connected = False
                self.error = _describe(err)
                wait = 60.0 if "401" in self.error else backoff
                log.warning("realtime updates unavailable (%s); retrying in %.0fs", self.error, wait)
                await asyncio.sleep(wait)
                backoff = min(backoff * 2, 60)

    async def _stream(self) -> None:
        timeout = httpx.Timeout(10, read=READ_TIMEOUT_SECONDS)
        async with self._robot_api.stream(
            "GET", EVENTS_PATH, headers={"Accept": "text/event-stream"}, timeout=timeout,
        ) as response:
            response.raise_for_status()
            if not self.connected:
                log.info("realtime updates connected")
            self.connected, self.error = True, None
            async for event in parse_sse(response.aiter_lines()):
                if event.event == "signal":
                    result = self._on_signal()
                    if asyncio.iscoroutine(result):
                        await result
        self.connected = False


def _describe(err: Exception) -> str:
    if isinstance(err, httpx.HTTPStatusError):
        if err.response.status_code == 401:
            return "HTTP 401: STC Link revoked or does not know this robot token"
        return f"HTTP {err.response.status_code}"
    if isinstance(err, httpx.RequestError):
        return type(err).__name__
    return str(err) or type(err).__name__
