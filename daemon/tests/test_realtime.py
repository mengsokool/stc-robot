import asyncio

import httpx

from stc_robot.realtime import RealtimeListener, parse_sse


async def _lines(items):
    for item in items:
        yield item


def collect(lines):
    async def go():
        return [e async for e in parse_sse(_lines(lines))]
    return asyncio.run(go())


def test_parse_events_and_skip_comments():
    events = collect([
        ": connected", "",
        "event: signal", 'data: {"reason":"media"}', "",
        ": keep-alive", "",
        "event: signal", 'data: {"reason":"config"}', "",
    ])
    assert [e.event for e in events] == ["signal", "signal"]
    assert '"reason":"media"' in events[0].data


def run_listener(handler, wait_for):
    signals = []

    async def go():
        api = httpx.AsyncClient(
            base_url="https://stc.example", headers={"X-Robot-Token": "rbt_test"},
            transport=httpx.MockTransport(handler),
        )
        listener = RealtimeListener(api, lambda: signals.append(1))
        task = asyncio.create_task(listener.run())
        for _ in range(200):
            if wait_for(signals, listener):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return listener

    return signals, asyncio.run(go())


def test_signal_triggers_sync_with_robot_token():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/robot/events"
        assert request.headers["x-robot-token"] == "rbt_test"
        body = ': connected\n\nevent: signal\ndata: {}\n\nevent: signal\ndata: {"reason":"media"}\n\n'
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    signals, _ = run_listener(handler, lambda s, _l: len(s) >= 2)
    assert len(signals) >= 2


def test_revoked_token_reports_error_without_signals():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Invalid or revoked robot token"})

    signals, listener = run_listener(handler, lambda _s, l: l.error is not None)
    assert signals == []
    assert listener.error and "401" in listener.error
