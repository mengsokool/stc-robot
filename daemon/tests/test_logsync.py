import asyncio
import json

import httpx

from stc_robot.logsync import ConversationUploader


def _client(received: list, fail: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if fail and fail.pop(0):
            return httpx.Response(502)
        received.append(json.loads(request.content)["entries"])
        return httpx.Response(200, json={"ok": True})

    return httpx.AsyncClient(base_url="https://stc.test", transport=httpx.MockTransport(handler))


def _write(path, *entries, partial: str = ""):
    with open(path, "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        f.write(partial)


def test_sends_new_lines_once(tmp_path):
    received, fail = [], []
    up = ConversationUploader(tmp_path, _client(received, fail))
    log = tmp_path / "conversations-2026-12-02.jsonl"
    _write(log, {"kind": "start", "session": 1}, {"kind": "user", "session": 1, "text": "สวัสดี"})
    assert asyncio.run(up.upload_once()) == 2
    assert asyncio.run(up.upload_once()) == 0
    _write(log, {"kind": "end", "session": 1})
    assert asyncio.run(up.upload_once()) == 1
    assert [len(b) for b in received] == [2, 1]


def test_outage_keeps_entries_until_sent(tmp_path):
    received, fail = [], [True]
    up = ConversationUploader(tmp_path, _client(received, fail))
    _write(tmp_path / "conversations-2026-12-01.jsonl", {"kind": "user", "session": 1, "text": "a"})
    try:
        asyncio.run(up.upload_once())
        raise AssertionError("expected an error")
    except httpx.HTTPStatusError:
        pass
    assert received == []
    assert asyncio.run(up.upload_once()) == 1
    # a restarted daemon reads .uploaded.json and does not send again
    assert asyncio.run(ConversationUploader(tmp_path, _client(received, [])).upload_once()) == 0


def test_half_written_line_waits(tmp_path):
    received, fail = [], []
    up = ConversationUploader(tmp_path, _client(received, fail))
    log = tmp_path / "conversations-2026-12-02.jsonl"
    _write(log, {"kind": "user", "session": 1}, partial='{"kind": "agent", "ses')
    assert asyncio.run(up.upload_once()) == 1
    with open(log, "a", encoding="utf-8") as f:
        f.write('sion": 1}\n')
    assert asyncio.run(up.upload_once()) == 1
    assert received[1][0]["kind"] == "agent"
