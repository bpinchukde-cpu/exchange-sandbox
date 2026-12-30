"""Client recovery paths, run in-process over httpx.ASGITransport."""

import random
from collections import Counter
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from exchange_sandbox.app import create_app
from exchange_sandbox.client import (
    ApiRequestError,
    OrderStateUnknown,
    RetriesExhausted,
    RetryPolicy,
    SandboxClient,
)
from exchange_sandbox.state import Settings
from helpers import KEY, SECRET, FakeClock

POST_ORDERS = ("POST", "/api/v1/orders")


class CountingTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.calls: Counter[tuple[str, str]] = Counter()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/api/v1/orders/by-client-id/"):
            path = "/api/v1/orders/by-client-id/*"
        self.calls[(request.method, path)] += 1
        return await self.inner.handle_async_request(request)


class SleepRecorder:
    def __init__(self, clock: FakeClock | None = None) -> None:
        self.delays: list[float] = []
        self.clock = clock

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        if self.clock is not None:
            self.clock.advance(delay)


@pytest.fixture
def transport(app: FastAPI) -> CountingTransport:
    return CountingTransport(httpx.ASGITransport(app=app))


@pytest.fixture
def sleeps() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
async def client(
    transport: CountingTransport, sleeps: SleepRecorder
) -> AsyncIterator[SandboxClient]:
    async with SandboxClient(
        "http://sandbox",
        KEY,
        SECRET,
        timeout=0.2,
        transport=transport,
        retry=RetryPolicy(max_attempts=4, base_delay=0.05, max_delay=1.0),
        rng=random.Random(1),
        sleep=sleeps,
    ) as client:
        yield client


async def faults(http: httpx.AsyncClient, *rules: dict[str, Any], seed: int = 0) -> None:
    resp = await http.post("/admin/faults", json={"seed": seed, "rules": list(rules)})
    assert resp.status_code == 200, resp.text


async def venue_orders(http: httpx.AsyncClient) -> list[dict[str, Any]]:
    orders: list[dict[str, Any]] = (await http.get("/admin/orders")).json()
    return orders


async def place(client: SandboxClient, cid: str = "cid-1", price: str = "95") -> Any:
    return await client.place_order("DEMO-USD", "BUY", "LIMIT", "1", price, client_order_id=cid)


# -- happy path -------------------------------------------------------------------


async def test_round_trip(client: SandboxClient, transport: CountingTransport) -> None:
    assert await client.server_time() > 0
    assert len(await client.instruments()) == 2
    order = await place(client)
    assert (order.status, order.price, order.quantity) == ("NEW", Decimal("95"), Decimal("1"))
    assert await client.get_order(order.order_id) == order
    assert await client.find_order("cid-1") == order
    assert await client.find_order("missing") is None
    assert [o.order_id for o in await client.open_orders("DEMO-USD")] == [order.order_id]
    canceled = await client.cancel_order(order.order_id)
    assert canceled.status == "CANCELED" and not canceled.is_open
    assert await client.open_orders() == []
    assert transport.calls[POST_ORDERS] == 1


def test_backoff_is_bounded_full_jitter() -> None:
    policy = RetryPolicy(base_delay=0.1, max_delay=1.0)
    rng = random.Random(3)
    for attempt in range(10):
        cap = min(1.0, 0.1 * 2**attempt)
        delays = [policy.backoff(attempt, rng) for _ in range(50)]
        assert all(0 <= d <= cap for d in delays)
    assert len(set(delays)) > 1  # jittered, not constant


# -- ambiguous sends are reconciled, never duplicated ------------------------------


async def test_ambiguous_5xx_is_reconciled_without_resend(
    client: SandboxClient, http: httpx.AsyncClient, transport: CountingTransport
) -> None:
    rule = {"route": "POST /api/v1/orders", "kind": "ambiguous_accept", "times": 1}
    for i, status in enumerate((503, 501), start=1):  # 501 is not retryable, the order is booked
        await faults(http, {**rule, "status": status})
        order = await place(client, cid=f"cid-{i}")
        assert order.client_order_id == f"cid-{i}"
        assert transport.calls[POST_ORDERS] == i  # found by client id, so not resent
        assert transport.calls[("GET", "/api/v1/orders/by-client-id/*")] == i
        assert len(await venue_orders(http)) == i


async def test_ambiguous_timeout_is_reconciled_without_resend(
    client: SandboxClient, http: httpx.AsyncClient, transport: CountingTransport
) -> None:
    await faults(
        http,
        {
            "route": "POST /api/v1/orders",
            "kind": "ambiguous_accept",
            "mode": "timeout",
            "delay_ms": 5_000,
            "times": 1,
        },
    )
    order = await place(client)
    assert order.status == "NEW"
    assert transport.calls[POST_ORDERS] == 1
    assert len(await venue_orders(http)) == 1


@pytest.mark.parametrize(
    "rule",
    [
        {"kind": "error", "status": 500},  # failed before booking
        {"kind": "latency", "delay_ms": 5_000},  # client times out before booking
    ],
)
async def test_unbooked_failure_is_resent_once_with_same_client_id(
    client: SandboxClient,
    http: httpx.AsyncClient,
    transport: CountingTransport,
    rule: dict[str, Any],
) -> None:
    await faults(http, {"route": "POST /api/v1/orders", "times": 1, **rule})
    order = await place(client)
    assert order.client_order_id == "cid-1"
    assert transport.calls[POST_ORDERS] == 2
    assert len(await venue_orders(http)) == 1


async def test_unreachable_venue_after_ambiguous_send_raises_state_unknown(
    client: SandboxClient, http: httpx.AsyncClient, transport: CountingTransport
) -> None:
    await faults(
        http,
        {"route": "POST /api/v1/orders", "kind": "ambiguous_accept"},
        {"route": "GET /api/v1/orders/by-client-id/*", "kind": "error"},
    )
    with pytest.raises(OrderStateUnknown) as err:
        await place(client)
    assert err.value.client_order_id == "cid-1"
    assert transport.calls[POST_ORDERS] == 1  # never resent while the outcome is unknown
    assert len(await venue_orders(http)) == 1


async def test_random_ambiguity_never_creates_duplicates(
    client: SandboxClient, http: httpx.AsyncClient
) -> None:
    rule = {"route": "POST /api/v1/orders", "probability": 0.3}
    await faults(
        http,
        # The second rule is evaluated only once the first has used its budget.
        {**rule, "kind": "ambiguous_accept", "times": 3},
        {**rule, "kind": "error"},
        seed=11,
    )
    placed = [await place(client, cid=f"cid-{i}") for i in range(20)]
    orders = await venue_orders(http)
    assert len(orders) == 20
    assert sorted(o["client_order_id"] for o in orders) == sorted(p.client_order_id for p in placed)
    assert all((await http.get("/admin/faults")).json()["triggered"])


async def test_persistent_failures_exhaust_retries(
    client: SandboxClient, http: httpx.AsyncClient, sleeps: SleepRecorder
) -> None:
    await faults(http, {"route": "POST /api/v1/orders", "kind": "error"})
    with pytest.raises(RetriesExhausted):
        await place(client)
    assert len(sleeps.delays) == 3  # 4 attempts
    assert len(await venue_orders(http)) == 0


# -- throttling and final errors ------------------------------------------------------


async def test_retry_after_429_honours_retry_after(
    client: SandboxClient,
    http: httpx.AsyncClient,
    transport: CountingTransport,
    sleeps: SleepRecorder,
) -> None:
    await faults(http, {"route": "POST *", "kind": "rate_limit", "retry_after": 2, "times": 2})
    order = await place(client)
    assert order.status == "NEW"
    assert sleeps.delays == [2.0, 2.0]
    assert transport.calls[POST_ORDERS] == 3
    assert transport.calls[("GET", "/api/v1/orders/by-client-id/*")] == 0  # 429 is unambiguous


async def test_reads_retry_on_5xx_and_transport_errors(
    client: SandboxClient, http: httpx.AsyncClient, transport: CountingTransport
) -> None:
    await faults(
        http,
        {"route": "GET /api/v1/orders/open", "kind": "error", "times": 1},
        {"route": "GET /api/v1/orders/open", "kind": "latency", "delay_ms": 5_000, "times": 1},
    )
    assert await client.open_orders() == []
    assert transport.calls[("GET", "/api/v1/orders/open")] == 3


async def test_reads_give_up_after_max_attempts(
    client: SandboxClient, http: httpx.AsyncClient, sleeps: SleepRecorder
) -> None:
    await faults(http, {"route": "GET /api/v1/time", "kind": "error"})
    with pytest.raises(RetriesExhausted) as err:
        await client.server_time()
    assert isinstance(err.value.__cause__, ApiRequestError)
    assert len(sleeps.delays) == 3


async def test_client_errors_are_not_retried(
    client: SandboxClient, transport: CountingTransport, sleeps: SleepRecorder
) -> None:
    with pytest.raises(ApiRequestError) as err:
        await place(client, price="95.001")
    assert (err.value.status, err.value.code) == (400, "INVALID_PRICE")
    assert transport.calls[POST_ORDERS] == 1
    assert sleeps.delays == []


async def test_cancel_with_lost_response_returns_the_canceled_order(
    client: SandboxClient, http: httpx.AsyncClient
) -> None:
    order = await place(client)
    await faults(http, {"route": "DELETE /api/v1/orders/*", "kind": "ambiguous_accept", "times": 1})
    canceled = await client.cancel_order(order.order_id)
    assert canceled.status == "CANCELED"


async def test_cancel_of_filled_order_still_raises(
    client: SandboxClient, http: httpx.AsyncClient
) -> None:
    order = await place(client, price="101")  # marketable: fills immediately
    with pytest.raises(ApiRequestError) as err:
        await client.cancel_order(order.order_id)
    assert err.value.code == "ORDER_NOT_CANCELABLE"
    with pytest.raises(ApiRequestError):
        await client.cancel_order("ord-missing")


async def test_real_rate_limiter_retry_after() -> None:
    clock = FakeClock()
    app = create_app(Settings(rate_limit=3, rate_window_s=10), clock=clock)
    sleeps = SleepRecorder(clock)  # sleeping moves the venue's clock forward
    async with SandboxClient(
        "http://sandbox",
        KEY,
        SECRET,
        transport=httpx.ASGITransport(app=app),
        sleep=sleeps,
        clock=clock,
    ) as client:
        await client.open_orders()  # weight 3: budget used up
        await client.open_orders()  # 429 -> waits for the window -> succeeds
    assert sleeps.delays == [10.0]


def test_signed_ws_url() -> None:
    client = SandboxClient("https://venue.test/", "k", "s", clock=lambda: 1.0)
    url = client.signed_ws_url()
    assert url.startswith("wss://venue.test/ws/orders?api_key=k&timestamp=1000&signature=")
