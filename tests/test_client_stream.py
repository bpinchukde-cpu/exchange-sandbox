"""OrderStream reconnect + resync against a real uvicorn instance."""

import asyncio
import dataclasses
from collections.abc import AsyncIterator

import httpx
import pytest

from exchange_sandbox.client import ApiRequestError, OrderStream, RetryPolicy, SandboxClient
from helpers import KEY, SECRET, LiveServer


class Gate:
    """A sleep() replacement that blocks until the test opens it."""

    def __init__(self) -> None:
        self.waiting = asyncio.Event()
        self.opened = asyncio.Event()

    async def __call__(self, delay: float) -> None:
        self.waiting.set()
        await self.opened.wait()


@pytest.fixture
async def client(live_server: LiveServer) -> AsyncIterator[SandboxClient]:
    async with SandboxClient(live_server.base_url, KEY, SECRET, timeout=2.0) as client:
        yield client


@pytest.fixture
async def admin(live_server: LiveServer) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=live_server.base_url) as http:
        yield http


async def test_reconnect_resyncs_orders_changed_while_disconnected(
    client: SandboxClient, admin: httpx.AsyncClient
) -> None:
    rule = {"route": "WS /ws/orders", "kind": "ws_disconnect", "after_messages": 1, "times": 1}
    await admin.post("/admin/faults", json={"rules": [rule]})

    gate = Gate()
    updates: list[str] = []
    stream = OrderStream(
        client,
        sleep=gate,
        reconnect=RetryPolicy(base_delay=0.01),
        on_update=lambda o: updates.append(f"{o.client_order_id}:{o.status}"),
    )
    task = asyncio.create_task(stream.run())
    try:
        async with asyncio.timeout(5):
            await stream.wait_until(lambda s: s.resyncs == 1)

            # One message (A is NEW) is delivered, then the server drops the stream.
            a = await client.place_order("DEMO-USD", "BUY", "LIMIT", "1", "95", client_order_id="a")
            await stream.wait_until(lambda s: a.order_id in s.orders)
            await gate.waiting.wait()  # disconnected, waiting to reconnect

            # Changes the stream cannot see: A fills, B is created.
            await admin.post("/admin/price", json={"instrument": "DEMO-USD", "price": "94"})
            b = await client.place_order("DEMO-USD", "BUY", "LIMIT", "1", "90", client_order_id="b")

            gate.opened.set()
            await stream.wait_until(lambda s: s.resyncs == 2)
            assert stream.connections == 2
            assert stream.orders[a.order_id].status == "FILLED"  # fetched by id during resync
            assert stream.orders[b.order_id].status == "NEW"  # found in the open-orders snapshot

            # The new connection keeps streaming live updates.
            await client.cancel_order(b.order_id)
            await stream.wait_until(lambda s: s.orders[b.order_id].status == "CANCELED")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    # Resync applies the open-orders snapshot (b) before refetching orders that left it (a).
    assert updates == ["a:NEW", "b:NEW", "a:FILLED", "b:CANCELED"]


async def test_older_versions_are_ignored(client: SandboxClient) -> None:
    stream = OrderStream(client)
    order = await client.place_order("DEMO-USD", "BUY", "LIMIT", "1", "101")  # fills at once
    assert (order.status, order.version) == ("FILLED", 2)
    stream.track(order)
    stream.track(dataclasses.replace(order, status="NEW", version=1))  # late, older update
    assert stream.orders[order.order_id].status == "FILLED"


async def test_bad_credentials_stop_the_stream(live_server: LiveServer) -> None:
    async with SandboxClient(live_server.base_url, KEY, "wrong-secret") as bad:
        with pytest.raises(ApiRequestError) as err:
            async with asyncio.timeout(5):
                await OrderStream(bad).run()
    assert err.value.code == "INVALID_SIGNATURE"


async def test_unreachable_server_is_retried() -> None:
    attempts: list[float] = []

    async def sleep(delay: float) -> None:
        attempts.append(delay)
        if len(attempts) == 3:
            raise asyncio.CancelledError

    async with SandboxClient("http://127.0.0.1:9", KEY, SECRET) as offline:
        with pytest.raises(asyncio.CancelledError):
            await OrderStream(offline, sleep=sleep).run()
    assert len(attempts) == 3
