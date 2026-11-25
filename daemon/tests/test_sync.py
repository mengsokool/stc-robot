import asyncio
import json
from pathlib import Path

import httpx

from stc_robot.sync import STATE_FILE, MediaSync

BASE = "https://stc.test"
TOKEN = "rbt_" + "a" * 64
POSTER_A = b"A" * 100
POSTER_B = b"B" * 250


def item(media_id: str, body: bytes, version: str = "1", kind: str = "image", **extra) -> dict:
    return {
        "id": media_id, "title": f"Poster {media_id}", "kind": kind,
        "url": f"https://storage.test/{media_id}-{version}.{'mp4' if kind == 'video' else 'jpg'}",
        "contentType": "video/mp4" if kind == "video" else "image/jpeg",
        "sizeBytes": len(body), "durationSeconds": None, "version": version, **extra,
    }


class FakeStcLink:
    """Serves a manifest with an ETag and the file bodies; records what was requested."""

    def __init__(self):
        self.media: list[dict] = []
        self.config: dict = {}
        self.etag = '"v1"'
        self.files: dict[str, bytes] = {}
        self.fail_urls: set[str] = set()
        self.offline = False
        self.status = 200
        self.requests: list[httpx.Request] = []

    def publish(self, *entries: tuple[dict, bytes], etag: str) -> None:
        self.media = [e for e, _ in entries]
        self.files = {e["url"]: body for e, body in entries}
        self.etag = etag

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        url = str(request.url)
        if request.url.path == "/api/v1/robot/manifest":
            if self.status != 200:
                return httpx.Response(self.status, json={"error": "nope"})
            if request.headers.get("if-none-match") == self.etag:
                return httpx.Response(304)
            body = {"robot": {"id": "r1", "name": "Robot 1"}, "config": self.config, "media": self.media}
            return httpx.Response(200, json=body, headers={"ETag": self.etag})
        if url in self.fail_urls:
            return httpx.Response(500)
        if url in self.files:
            return httpx.Response(200, content=self.files[url])
        return httpx.Response(404)


def make_sync(server: FakeStcLink, media_dir: Path) -> MediaSync:
    transport = httpx.MockTransport(server.handler)
    api = httpx.AsyncClient(base_url=BASE, headers={"X-Robot-Token": TOKEN}, transport=transport)
    downloads = httpx.AsyncClient(transport=transport)
    return MediaSync(media_dir, api, downloads)


def run(coro):
    return asyncio.run(coro)


def managed_files(media_dir: Path) -> set[str]:
    return {p.name for p in media_dir.iterdir() if p.name.startswith("stc-")}


def test_200_downloads_files_in_manifest_order(tmp_path: Path):
    server = FakeStcLink()
    a, b = item("a", POSTER_A, durationSeconds=15), item("b", POSTER_B, kind="video")
    server.publish((b, POSTER_B), (a, POSTER_A), etag='"v1"')
    sync = make_sync(server, tmp_path)

    assert run(sync.sync_once()) is True
    playlist = sync.playlist(8.0)
    assert [p["name"] for p in playlist] == ["Poster b", "Poster a"]
    assert playlist[0]["type"] == "video" and "durationSeconds" not in playlist[0]
    assert playlist[1]["durationSeconds"] == 15.0
    for entry in playlist:
        assert entry["url"].startswith("/media/stc-")
        assert (tmp_path / entry["url"].removeprefix("/media/")).is_file()
    assert sync.error is None
    # Token goes to STC Link only, never to the storage host.
    for request in server.requests:
        expected = TOKEN if request.url.host == "stc.test" else None
        assert request.headers.get("x-robot-token") == expected
    # No temp files left behind.
    assert not list(tmp_path.glob("*.part"))


def test_image_seconds_default_for_images_without_duration(tmp_path: Path):
    server = FakeStcLink()
    server.publish((item("a", POSTER_A), POSTER_A), etag='"v1"')
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    assert sync.playlist(12.0)[0]["durationSeconds"] == 12.0


def test_304_is_a_no_op(tmp_path: Path):
    server = FakeStcLink()
    server.publish((item("a", POSTER_A), POSTER_A), etag='"v1"')
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    before = sync.playlist(8.0)
    server.requests.clear()

    assert run(sync.sync_once()) is False
    assert [r.url.path for r in server.requests] == ["/api/v1/robot/manifest"]
    assert server.requests[0].headers["if-none-match"] == '"v1"'
    assert sync.playlist(8.0) == before


def test_removed_item_is_deleted_but_other_files_are_kept(tmp_path: Path):
    (tmp_path / "my-own-poster.jpg").write_bytes(b"keep me")
    server = FakeStcLink()
    a, b = item("a", POSTER_A), item("b", POSTER_B)
    server.publish((a, POSTER_A), (b, POSTER_B), etag='"v1"')
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    assert len(managed_files(tmp_path)) == 2

    server.publish((a, POSTER_A), etag='"v2"')
    assert run(sync.sync_once()) is True
    assert [p["name"] for p in sync.playlist(8.0)] == ["Poster a"]
    assert len(managed_files(tmp_path)) == 1
    assert (tmp_path / "my-own-poster.jpg").read_bytes() == b"keep me"
    assert (tmp_path / STATE_FILE).is_file()


def test_new_version_replaces_old_file(tmp_path: Path):
    server = FakeStcLink()
    server.publish((item("a", POSTER_A), POSTER_A), etag='"v1"')
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    old = managed_files(tmp_path)

    server.publish((item("a", POSTER_B, version="2"), POSTER_B), etag='"v2"')
    run(sync.sync_once())
    new = managed_files(tmp_path)
    assert len(new) == 1 and new != old
    assert (tmp_path / new.pop()).read_bytes() == POSTER_B
    assert sync.playlist(8.0)[0]["id"] == "a:2"


def test_failed_download_keeps_old_playlist_and_retries(tmp_path: Path):
    server = FakeStcLink()
    server.publish((item("a", POSTER_A), POSTER_A), etag='"v1"')
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    before = sync.playlist(8.0)

    a2, c = item("a", POSTER_B, version="2"), item("c", POSTER_A)
    server.publish((a2, POSTER_B), (c, POSTER_A), etag='"v2"')
    server.fail_urls = {a2["url"], c["url"]}
    run(sync.sync_once())
    assert sync.playlist(8.0) == before  # old version of "a" keeps playing, "c" not ready yet
    assert sync.error and "2 download(s) failed" in sync.error
    assert not list(tmp_path.glob("*.part"))

    # Next poll must not send the ETag (or it would get a 304 and never retry).
    server.fail_urls = set()
    server.requests.clear()
    run(sync.sync_once())
    assert "if-none-match" not in server.requests[0].headers
    assert [p["id"] for p in sync.playlist(8.0)] == ["a:2", "c:1"]
    assert sync.error is None


def test_size_mismatch_is_a_failed_download(tmp_path: Path):
    server = FakeStcLink()
    a = item("a", POSTER_A)
    server.publish((a, POSTER_A[:50]), etag='"v1"')  # truncated body
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    assert sync.playlist(8.0) == []
    assert sync.error and "50 of 100" in sync.error
    assert managed_files(tmp_path) == set()


def test_manifest_errors_keep_playlist(tmp_path: Path):
    server = FakeStcLink()
    server.publish((item("a", POSTER_A), POSTER_A), etag='"v1"')
    sync = make_sync(server, tmp_path)
    run(sync.sync_once())
    before = sync.playlist(8.0)

    server.status = 401
    assert run(sync.sync_once()) is False
    assert "401" in sync.error and TOKEN not in sync.error
    assert sync.playlist(8.0) == before

    server.status = 200
    server.offline = True
    run(sync.sync_once())
    assert sync.error.startswith("manifest sync failed")
    assert sync.playlist(8.0) == before


def test_offline_start_from_saved_manifest(tmp_path: Path):
    server = FakeStcLink()
    server.config = {"dwellSeconds": 3, "imageSeconds": 20}
    server.publish((item("a", POSTER_A), POSTER_A), (item("b", POSTER_B), POSTER_B), etag='"v1"')
    run(make_sync(server, tmp_path).sync_once())

    # "Reboot" with no internet.
    server.offline = True
    sync = make_sync(server, tmp_path)
    assert sync.load_saved() is True
    assert [p["name"] for p in sync.playlist(8.0)] == ["Poster a", "Poster b"]
    assert sync.remote.dwell_seconds == 3 and sync.remote.image_seconds == 20
    run(sync.sync_once())
    assert sync.error is not None
    assert len(sync.playlist(8.0)) == 2

    # Back online: the saved ETag avoids re-downloading anything.
    server.offline = False
    server.requests.clear()
    assert run(sync.sync_once()) is False
    assert len(server.requests) == 1 and sync.error is None


def test_saved_manifest_skips_missing_files_and_ignores_foreign_paths(tmp_path: Path):
    server = FakeStcLink()
    server.publish((item("a", POSTER_A), POSTER_A), (item("b", POSTER_B), POSTER_B), etag='"v1"')
    run(make_sync(server, tmp_path).sync_once())
    state = json.loads((tmp_path / STATE_FILE).read_text(encoding="utf-8"))
    (tmp_path / state["files"]["b"]["file"]).unlink()
    # A tampered state file must never make us manage (and later delete) other files.
    state["files"]["x"] = {"file": "../config.toml", "version": "1", "kind": "image", "sizeBytes": 1}
    (tmp_path / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")

    sync = make_sync(server, tmp_path)
    sync.load_saved()
    assert [p["name"] for p in sync.playlist(8.0)] == ["Poster a"]
    assert "x" not in sync.files
    # Missing file -> full manifest fetch (no ETag) and re-download.
    server.requests.clear()
    run(sync.sync_once())
    assert "if-none-match" not in server.requests[0].headers
    assert len(sync.playlist(8.0)) == 2


def test_no_saved_manifest(tmp_path: Path):
    assert make_sync(FakeStcLink(), tmp_path).load_saved() is False
