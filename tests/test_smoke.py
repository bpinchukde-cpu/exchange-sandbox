"""End-to-end over a real socket: uvicorn in a thread, the real client, real faults."""

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest

from exchange_sandbox.__main__ import main
from exchange_sandbox.client import RetryPolicy, SandboxClient
from helpers import KEY, SECRET, LiveServer


@pytest.fixture
async def admin(live_server: LiveServer) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=live_server.base_url) as http:
        yield http


async def test_round_trip_over_tcp(live_server: LiveServer) -> None:
    async with SandboxClient(live_server.base_url, KEY, SECRET) as client:
        assert await client.server_time() > 0
        order = await client.place_order("TEST-USD", "SELL", "MARKET", "2")
        assert (order.status, str(order.avg_fill_price)) == ("FILLED", "2500.0")


async def test_dropped_connection_after_accept_is_reconciled(
    live_server: LiveServer, admin: httpx.AsyncClient
) -> None:
    rule = {"route": "POST /api/v1/orders", "kind": "ambiguous_accept", "mode": "drop", "times": 1}
    await admin.post("/admin/faults", json={"rules": [rule]})
    async with SandboxClient(live_server.base_url, KEY, SECRET) as client:
        order = await client.place_order(
            "DEMO-USD", "BUY", "LIMIT", "1", "95", client_order_id="d1"
        )
    assert order.status == "NEW"
    assert len((await admin.get("/admin/orders")).json()) == 1


async def test_slow_venue_plus_resend_is_deduplicated_by_the_server(
    live_server: LiveServer, admin: httpx.AsyncClient
) -> None:
    # The first POST is held for 300 ms but uvicorn keeps processing it after the client
    # gives up at 100 ms. The client finds nothing, resends with the same client order id,
    # and the late original is then answered as an idempotent replay.
    rule = {"route": "POST /api/v1/orders", "kind": "latency", "delay_ms": 300, "times": 1}
    await admin.post("/admin/faults", json={"rules": [rule]})
    policy = RetryPolicy(base_delay=0.01)
    async with SandboxClient(
        live_server.base_url, KEY, SECRET, timeout=0.1, retry=policy
    ) as client:
        order = await client.place_order(
            "DEMO-USD", "BUY", "LIMIT", "1", "95", client_order_id="s1"
        )
    await asyncio.sleep(0.4)  # let the original request finish server-side
    orders = (await admin.get("/admin/orders")).json()
    assert [o["order_id"] for o in orders] == [order.order_id]


def test_cli_builds_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: captured.update(app=app, **kw))
    main(["--port", "9999", "--rate-limit", "7"])
    assert captured["port"] == 9999
    assert captured["app"].state.sandbox.limiter.limit == 7  # type: ignore[attr-defined]
