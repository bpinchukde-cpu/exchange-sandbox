import asyncio
from decimal import Decimal

import pytest

from exchange_sandbox.engine import Engine, OrderRequest
from exchange_sandbox.errors import ApiError, ErrorCode
from exchange_sandbox.models import OrderStatus, OrderType, Side, TimeInForce

D = Decimal


@pytest.fixture
def engine() -> Engine:
    return Engine(clock_ms=lambda: 1_000)


def limit(side: Side, qty: str, price: str, **kw: object) -> OrderRequest:
    return OrderRequest("DEMO-USD", side, OrderType.LIMIT, D(qty), D(price), **kw)  # type: ignore[arg-type]


def market(side: Side, qty: str, **kw: object) -> OrderRequest:
    return OrderRequest("DEMO-USD", side, OrderType.MARKET, D(qty), **kw)  # type: ignore[arg-type]


# -- idempotency ----------------------------------------------------------------


def test_repeated_client_order_id_returns_existing_order(engine: Engine) -> None:
    first, created = engine.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    again, created_again = engine.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    assert created and not created_again
    assert again is first
    assert len(engine.all_orders()) == 1


def test_client_order_id_reuse_with_different_params_is_a_conflict(engine: Engine) -> None:
    engine.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    with pytest.raises(ApiError) as err:
        engine.place("k", limit(Side.BUY, "2", "90", client_order_id="c-1"))
    assert err.value.code is ErrorCode.CLIENT_ORDER_ID_CONFLICT
    assert len(engine.all_orders()) == 1


def test_client_order_ids_are_scoped_per_key(engine: Engine) -> None:
    engine.place("k1", limit(Side.BUY, "1", "90", client_order_id="same"))
    engine.place("k2", limit(Side.BUY, "1", "90", client_order_id="same"))
    assert len(engine.all_orders()) == 2
    with pytest.raises(ApiError):
        engine.get("k2", engine.get_by_client_id("k1", "same").order_id)


def test_missing_client_order_id_is_generated(engine: Engine) -> None:
    order, _ = engine.place("k", limit(Side.BUY, "1", "90"))
    assert order.client_order_id.startswith("auto-")


# -- validation -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("req", "code"),
    [
        (OrderRequest("NOPE", Side.BUY, OrderType.MARKET, D(1)), ErrorCode.UNKNOWN_INSTRUMENT),
        (market(Side.BUY, "0.0005"), ErrorCode.INVALID_QUANTITY),
        (market(Side.BUY, "1.0001"), ErrorCode.INVALID_QUANTITY),
        (OrderRequest("DEMO-USD", Side.BUY, OrderType.LIMIT, D(1)), ErrorCode.INVALID_PRICE),
        (limit(Side.BUY, "1", "90.001"), ErrorCode.INVALID_PRICE),
        (market(Side.BUY, "1", price=D("90")), ErrorCode.INVALID_PRICE),
        (market(Side.BUY, "1", time_in_force=TimeInForce.POST_ONLY), ErrorCode.VALIDATION_ERROR),
    ],
)
def test_invalid_orders_are_refused(engine: Engine, req: OrderRequest, code: ErrorCode) -> None:
    with pytest.raises(ApiError) as err:
        engine.place("k", req)
    assert err.value.code is code
    assert engine.all_orders() == []


# -- matching -------------------------------------------------------------------


def test_market_order_fills_at_reference_price(engine: Engine) -> None:
    order, _ = engine.place("k", market(Side.SELL, "2"))
    assert order.status is OrderStatus.FILLED
    assert order.avg_fill_price == D("100.00")


def test_limit_order_rests_until_price_crosses(engine: Engine) -> None:
    buy, _ = engine.place("k", limit(Side.BUY, "1", "95"))
    sell, _ = engine.place("k", limit(Side.SELL, "1", "105"))
    assert buy.status is sell.status is OrderStatus.NEW
    engine.set_price("DEMO-USD", D("96"))
    assert buy.status is OrderStatus.NEW
    engine.set_price("DEMO-USD", D("95"))
    assert buy.status is OrderStatus.FILLED
    assert buy.avg_fill_price == D("95")  # limit orders fill at their own price
    engine.set_price("DEMO-USD", D("110"))
    assert sell.status is OrderStatus.FILLED
    assert engine.open_orders("k") == []


def test_marketable_limit_fills_on_placement(engine: Engine) -> None:
    order, _ = engine.place("k", limit(Side.BUY, "1", "101"))
    assert order.status is OrderStatus.FILLED


def test_liquidity_cap_produces_partial_fills(engine: Engine) -> None:
    order, _ = engine.place("k", limit(Side.BUY, "1", "95"))
    engine.set_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    assert (order.status, order.filled_qty) == (OrderStatus.PARTIALLY_FILLED, D("0.4"))
    engine.set_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    engine.set_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    assert (order.status, order.filled_qty) == (OrderStatus.FILLED, D("1"))


def test_market_remainder_expires_when_liquidity_is_short(engine: Engine) -> None:
    engine.set_price("DEMO-USD", D("100"), liquidity=D("0.25"))
    order, _ = engine.place("k", market(Side.BUY, "1"))
    assert (order.status, order.filled_qty) == (OrderStatus.EXPIRED, D("0.25"))


def test_ioc_expires_unfilled_and_post_only_rejects_when_crossing(engine: Engine) -> None:
    ioc, _ = engine.place("k", limit(Side.BUY, "1", "90", time_in_force=TimeInForce.IOC))
    assert ioc.status is OrderStatus.EXPIRED
    rejected, _ = engine.place(
        "k", limit(Side.BUY, "1", "110", time_in_force=TimeInForce.POST_ONLY)
    )
    assert rejected.status is OrderStatus.REJECTED
    resting, _ = engine.place("k", limit(Side.BUY, "1", "90", time_in_force=TimeInForce.POST_ONLY))
    assert resting.status is OrderStatus.NEW


def test_cancel_open_order_then_cancel_again_fails(engine: Engine) -> None:
    order, _ = engine.place("k", limit(Side.BUY, "1", "90"))
    assert engine.cancel("k", order.order_id).status is OrderStatus.CANCELED
    with pytest.raises(ApiError) as err:
        engine.cancel("k", order.order_id)
    assert err.value.code is ErrorCode.ORDER_NOT_CANCELABLE


def test_set_price_validation(engine: Engine) -> None:
    with pytest.raises(ApiError):
        engine.set_price("NOPE", D("1"))
    with pytest.raises(ApiError):
        engine.set_price("DEMO-USD", D("0"))


async def test_subscribers_receive_every_transition(engine: Engine) -> None:
    queue: asyncio.Queue[dict[str, object]] = engine.subscribe("k")
    other = engine.subscribe("someone-else")
    order, _ = engine.place("k", limit(Side.BUY, "1", "101"))
    events = [queue.get_nowait()["order"] for _ in range(queue.qsize())]
    assert [e["status"] for e in events] == ["NEW", "FILLED"]  # type: ignore[index]
    assert other.empty()
    engine.unsubscribe("k", queue)
    engine.cancel("k", engine.place("k", limit(Side.BUY, "1", "90"))[0].order_id)
    assert queue.empty()
    assert order.version == 2
