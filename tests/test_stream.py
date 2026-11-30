"""Server-side WebSocket tests against a real uvicorn instance."""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from exchange_sandbox import signing
from helpers import KEY, SECRET, LiveServer, order_body, signed_request


def ws_url(server: LiveServer, secret: str = SECRET) -> str:
    ts = int(time.time() * 1000)
    query = [("api_key", KEY), ("timestamp", str(ts))]
    sig = signing.sign(secret, ts, "GET", "/ws/orders", query)
    return f"{server.ws_url}?{urlencode([*query, ('signature', sig)])}"


async def recv(ws: ClientConnection) -> dict[str, Any]:
    message: dict[str, Any] = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
    return message


@pytest.fixture
async def live_http(live_server: LiveServer) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=live_server.base_url) as client:
        yield client


async def test_stream_pushes_each_transition(
    live_server: LiveServer, live_http: httpx.AsyncClient
) -> None:
    async with connect(ws_url(live_server)) as ws:
        assert await recv(ws) == {"type": "subscribed"}
        await signed_request(live_http, "POST", "/api/v1/orders", body=order_body(price="101"))
        statuses = [(await recv(ws))["order"]["status"] for _ in range(2)]
        assert statuses == ["NEW", "FILLED"]


async def test_bad_signature_gets_error_and_policy_close(live_server: LiveServer) -> None:
    async with connect(ws_url(live_server, secret="wrong")) as ws:
        assert (await recv(ws))["code"] == "INVALID_SIGNATURE"
        with pytest.raises(ConnectionClosed) as closed:
            await recv(ws)
        assert closed.value.rcvd is not None
        assert closed.value.rcvd.code == 1008


async def test_injected_disconnect_after_n_messages(
    live_server: LiveServer, live_http: httpx.AsyncClient
) -> None:
    rule = {"route": "WS /ws/orders", "kind": "ws_disconnect", "after_messages": 1, "times": 1}
    await live_http.post("/admin/faults", json={"rules": [rule]})
    async with connect(ws_url(live_server)) as ws:
        await recv(ws)
        await signed_request(live_http, "POST", "/api/v1/orders", body=order_body())
        assert (await recv(ws))["order"]["status"] == "NEW"
        with pytest.raises(ConnectionClosed) as closed:
            await recv(ws)
        assert closed.value.rcvd is not None
        assert closed.value.rcvd.code == 1012
    # The rule had times=1, so the next connection stays up.
    async with connect(ws_url(live_server)) as ws:
        await recv(ws)
        await signed_request(
            live_http, "POST", "/api/v1/orders", body=order_body(client_order_id="c2")
        )
        await signed_request(live_http, "DELETE", "/api/v1/orders/ord-00000002")
        assert [(await recv(ws))["order"]["status"] for _ in range(2)] == ["NEW", "CANCELED"]
