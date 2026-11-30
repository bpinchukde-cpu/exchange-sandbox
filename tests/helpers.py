"""Shared test helpers (imported by tests and conftest)."""

import json
import socket
import threading
import time
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI

from exchange_sandbox import signing

KEY, SECRET = "demo-key", "demo-secret"
OTHER_KEY, OTHER_SECRET = "demo-key-2", "demo-secret-2"
TEST_KEYS = {KEY: SECRET, OTHER_KEY: OTHER_SECRET}


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def signed_request(
    http: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    key: str = KEY,
    secret: str = SECRET,
    timestamp: int | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Send a correctly signed request (unless the caller overrides parts of it)."""
    raw = json.dumps(body).encode() if body is not None else b""
    ts = timestamp if timestamp is not None else int(time.time() * 1000)
    query = list((params or {}).items())
    all_headers = {
        signing.HEADER_API_KEY: key,
        signing.HEADER_TIMESTAMP: str(ts),
        signing.HEADER_SIGNATURE: signing.sign(secret, ts, method, path, query, raw),
        "Content-Type": "application/json",
        **(headers or {}),
    }
    return await http.request(method, path, params=params, content=raw, headers=all_headers)


def order_body(**overrides: Any) -> dict[str, Any]:
    body = {
        "instrument": "DEMO-USD",
        "side": "BUY",
        "type": "LIMIT",
        "quantity": "1",
        "price": "95",
        "client_order_id": "cid-1",
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


# -- real server on a free port ----------------------------------------------------


class LiveServer:
    def __init__(self, app: FastAPI) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.app = app
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.ws_url = f"ws://127.0.0.1:{self.port}/ws/orders"
        config = uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_level="critical", timeout_graceful_shutdown=1
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "LiveServer":
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.01)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
