"""POST /api/v1/robot/heartbeat: lets STC Link's dashboard show which robots are online
and what they are doing. Fire-and-forget; failures never affect the robot itself."""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


def build_payload(
    version: str,
    state: dict,
    playlist_count: int,
    media_sync_error: str | None,
    uptime_seconds: float,
) -> dict:
    return {
        "version": version,
        "state": {
            "mode": state.get("mode"),
            "personPresent": bool(state.get("personPresent")),
            "sessionActive": bool(state.get("sessionActive")),
            "presenceError": state.get("presenceError"),
        },
        "playlistCount": playlist_count,
        "mediaSyncError": media_sync_error,
        "uptimeSeconds": int(uptime_seconds),
    }


async def send_heartbeat(api: httpx.AsyncClient, payload: dict) -> bool:
    """`api` carries base_url and X-Robot-Token. Returns True when STC Link accepted it."""
    try:
        response = await api.post("/api/v1/robot/heartbeat", json=payload)
    except httpx.HTTPError as err:
        log.warning("heartbeat failed: %s", err)
        return False
    if response.status_code == 401:
        log.error("heartbeat rejected (401): STC Link revoked or does not know this robot token")
        return False
    if response.status_code >= 400:
        log.warning("heartbeat failed: HTTP %d", response.status_code)
        return False
    return True
