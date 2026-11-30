from collections.abc import AsyncIterator

import httpx
import pytest

from exchange_sandbox.app import create_app
from exchange_sandbox.infrastructure.ratelimit import FixedWindowLimiter
from exchange_sandbox.state import Settings
from helpers import FakeClock, signed_request


def test_fixed_window_limiter() -> None:
    clock = FakeClock(start=100.0)  # window [100, 110)
    limiter = FixedWindowLimiter(limit=5, window_s=10, clock=clock)
    assert limiter.consume("k", 3).used == 3
    assert limiter.consume("k", 2).used == 5
    clock.advance(2.5)
    rejected = limiter.consume("k", 1)
    assert (rejected.allowed, rejected.used, rejected.retry_after) == (False, 5, 8)
    assert limiter.consume("other", 5).allowed  # budgets are per key
    clock.advance(7.5)  # next window
    assert limiter.consume("k", 5).used == 5
    limiter.reset()
    assert limiter.consume("k", 5).allowed


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def limited_http(clock: FakeClock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings(rate_limit=5, rate_window_s=10), clock=clock)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://sandbox") as client:
        yield client


async def test_weights_are_reported_and_limit_returns_429(
    limited_http: httpx.AsyncClient, clock: FakeClock
) -> None:
    def ts() -> int:
        return int(clock() * 1000)

    first = await signed_request(limited_http, "GET", "/api/v1/orders/open", timestamp=ts())
    assert first.headers["X-Used-Weight"] == "3"  # open orders weigh 3
    second = await signed_request(limited_http, "GET", "/api/v1/orders/ord-x", timestamp=ts())
    assert second.headers["X-Used-Weight"] == "4"  # 404s still cost weight

    blocked = await signed_request(limited_http, "GET", "/api/v1/orders/open", timestamp=ts())
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "RATE_LIMITED"
    assert blocked.headers["Retry-After"] == "10"
    assert blocked.headers["X-Used-Weight"] == "4"

    clock.advance(10)
    after = await signed_request(limited_http, "GET", "/api/v1/orders/open", timestamp=ts())
    assert (after.status_code, after.headers["X-Used-Weight"]) == (200, "3")


async def test_public_endpoints_are_not_limited(limited_http: httpx.AsyncClient) -> None:
    for _ in range(20):
        assert (await limited_http.get("/api/v1/time")).status_code == 200
