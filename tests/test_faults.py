import asyncio
import time
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from exchange_sandbox.infrastructure.faults import FaultConfig, FaultInjector, FaultRule
from exchange_sandbox.interfaces.http.middleware import ConnectionDropped
from helpers import order_body, signed_request

ORDERS = "/api/v1/orders"


async def set_faults(http: httpx.AsyncClient, *rules: dict[str, Any], seed: int = 0) -> None:
    resp = await http.post("/admin/faults", json={"seed": seed, "rules": list(rules)})
    assert resp.status_code == 200, resp.text


async def booked(http: httpx.AsyncClient) -> int:
    return len((await http.get("/admin/orders")).json())


# -- injector -------------------------------------------------------------------


def test_same_seed_gives_same_fault_sequence() -> None:
    rule = FaultRule(route="GET /api/v1/*", kind="error", probability=0.5)

    def run(seed: int) -> list[bool]:
        injector = FaultInjector()
        injector.configure(FaultConfig(seed=seed, rules=[rule]))
        return [injector.pick("GET", "/api/v1/time") is not None for _ in range(50)]

    assert run(7) == run(7)
    assert run(7) != run(8)
    assert 0 < sum(run(7)) < 50


def test_times_budget_and_route_matching() -> None:
    injector = FaultInjector()
    injector.configure(
        FaultConfig(rules=[FaultRule(route="POST /api/v1/orders", kind="error", times=2)])
    )
    assert injector.pick("GET", "/api/v1/orders") is None
    assert injector.pick("POST", "/api/v1/orders/x") is None
    hits = [injector.pick("post", "/api/v1/orders") for _ in range(4)]
    assert [h is not None for h in hits] == [True, True, False, False]
    assert injector.snapshot()["triggered"] == [2]


async def test_invalid_fault_config_is_rejected(http: httpx.AsyncClient) -> None:
    resp = await http.post("/admin/faults", json={"rules": [{"route": "*", "kind": "explode"}]})
    assert resp.status_code == 400
    resp = await http.post(
        "/admin/faults", json={"rules": [{"route": "*", "kind": "error", "status": 404}]}
    )
    assert resp.status_code == 400


# -- HTTP faults ----------------------------------------------------------------


async def test_latency_delays_but_succeeds(http: httpx.AsyncClient) -> None:
    await set_faults(http, {"route": "GET /api/v1/time", "kind": "latency", "delay_ms": 80})
    start = time.perf_counter()
    resp = await http.get("/api/v1/time")
    assert resp.status_code == 200
    assert time.perf_counter() - start >= 0.08


@pytest.mark.parametrize(
    ("status", "code"), [(500, "INTERNAL_ERROR"), (503, "SERVICE_UNAVAILABLE")]
)
async def test_error_fault_does_not_reach_the_handler(
    http: httpx.AsyncClient, status: int, code: str
) -> None:
    await set_faults(http, {"route": "POST /api/v1/orders", "kind": "error", "status": status})
    resp = await signed_request(http, "POST", ORDERS, body=order_body())
    assert (resp.status_code, resp.json()["code"]) == (status, code)
    assert await booked(http) == 0


async def test_forced_rate_limit(http: httpx.AsyncClient) -> None:
    await set_faults(http, {"route": "POST *", "kind": "rate_limit", "retry_after": 3, "times": 1})
    resp = await signed_request(http, "POST", ORDERS, body=order_body())
    assert (resp.status_code, resp.headers["Retry-After"]) == (429, "3")
    assert resp.json()["code"] == "RATE_LIMITED"
    assert await booked(http) == 0
    assert (await signed_request(http, "POST", ORDERS, body=order_body())).status_code == 201


async def test_ambiguous_accept_error_books_the_order(http: httpx.AsyncClient) -> None:
    await set_faults(http, {"route": "POST /api/v1/orders", "kind": "ambiguous_accept", "times": 1})
    resp = await signed_request(http, "POST", ORDERS, body=order_body())
    assert resp.status_code == 503
    assert await booked(http) == 1


async def test_ambiguous_accept_timeout_holds_the_response(http: httpx.AsyncClient) -> None:
    rule = {"route": "POST /api/v1/orders", "kind": "ambiguous_accept", "mode": "timeout"}
    await set_faults(http, {**rule, "delay_ms": 5_000})
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1):
            await signed_request(http, "POST", ORDERS, body=order_body())
    assert await booked(http) == 1

    await set_faults(http, {**rule, "delay_ms": 10})  # short hold: response is delivered intact
    resp = await signed_request(http, "POST", ORDERS, body=order_body(client_order_id="cid-2"))
    assert resp.status_code == 201


async def test_ambiguous_accept_drop_aborts_after_headers(
    app: FastAPI, http: httpx.AsyncClient
) -> None:
    # Over ASGI the drop surfaces as the exception that makes uvicorn close the socket;
    # the real-socket behaviour is covered in test_smoke.py.
    await set_faults(
        http, {"route": "POST /api/v1/orders", "kind": "ambiguous_accept", "mode": "drop"}
    )
    with pytest.raises(ConnectionDropped):
        await signed_request(http, "POST", ORDERS, body=order_body())
    assert await booked(http) == 1


async def test_admin_routes_are_never_faulted(http: httpx.AsyncClient) -> None:
    await set_faults(http, {"route": "*", "kind": "error"})
    assert (await http.get("/api/v1/time")).status_code == 503
    snapshot = (await http.get("/admin/faults")).json()
    assert snapshot["triggered"] == [1]
    assert (await http.post("/admin/reset")).status_code == 200
    assert (await http.get("/api/v1/time")).status_code == 200


async def test_ws_rules_do_not_affect_http(http: httpx.AsyncClient) -> None:
    await set_faults(http, {"route": "*", "kind": "ws_disconnect"})
    assert (await http.get("/api/v1/time")).status_code == 200
