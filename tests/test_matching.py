"""The matching domain service on plain domain objects."""

from decimal import Decimal

import pytest

from exchange_sandbox.domain.matching import crosses, match_on_arrival, match_resting
from exchange_sandbox.domain.model import (
    Instrument,
    Market,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

D = Decimal
DEMO = Instrument("DEMO-USD", tick_size=D("0.01"), qty_step=D("0.001"), min_qty=D("0.001"))
OTHER = Instrument("TEST-USD", tick_size=D("0.5"), qty_step=D("1"), min_qty=D("1"))


def order(
    sequence: int,
    side: Side,
    price: str | None,
    *,
    instrument: Instrument = DEMO,
    tif: TimeInForce = TimeInForce.GTC,
) -> Order:
    return Order.create(
        sequence=sequence,
        owner="k",
        instrument=instrument,
        side=side,
        type=OrderType.LIMIT if price is not None else OrderType.MARKET,
        quantity=D("1"),
        price=None if price is None else D(price),
        time_in_force=tif,
        client_order_id=None,
        now=0,
    )


@pytest.mark.parametrize(
    ("side", "limit", "reference", "expected"),
    [
        (Side.BUY, "95", "95", True),
        (Side.BUY, "95", "95.01", False),
        (Side.SELL, "105", "105", True),
        (Side.SELL, "105", "104.99", False),
        (Side.SELL, None, "1", True),
    ],
)
def test_reference_price_crossing(
    side: Side, limit: str | None, reference: str, expected: bool
) -> None:
    assert crosses(order(1, side, limit), D(reference)) is expected


def test_arrival_fills_market_at_reference_and_limit_at_its_own_price() -> None:
    market = Market(DEMO, D("100"))
    at_market, marketable = order(1, Side.BUY, None), order(2, Side.SELL, "99")
    match_on_arrival(at_market, market, now=3)
    match_on_arrival(marketable, market, now=3)
    assert (at_market.status, at_market.avg_fill_price) == (OrderStatus.FILLED, D("100"))
    assert (marketable.status, marketable.avg_fill_price) == (OrderStatus.FILLED, D("99"))
    assert at_market.updated_at == 3


def test_arrival_time_in_force_rules() -> None:
    market = Market(DEMO, D("100"), liquidity=D("0.25"))
    post_only = order(1, Side.BUY, "100", tif=TimeInForce.POST_ONLY)
    ioc = order(2, Side.BUY, "100", tif=TimeInForce.IOC)
    resting = order(3, Side.BUY, "99")
    for o in (post_only, ioc, resting):
        match_on_arrival(o, market, now=1)
    assert post_only.status is OrderStatus.REJECTED
    assert (ioc.status, ioc.filled_qty) == (OrderStatus.EXPIRED, D("0.25"))
    assert resting.status is OrderStatus.NEW


def test_resting_pass_fills_in_order_id_order_and_skips_other_instruments() -> None:
    market = Market(DEMO, D("90"), liquidity=D("0.5"))
    second, first = order(2, Side.BUY, "95"), order(1, Side.BUY, "91")
    far, done = order(3, Side.BUY, "80"), order(4, Side.BUY, "99")
    done.transition(OrderStatus.CANCELED, now=0)
    elsewhere = order(5, Side.BUY, "100", instrument=OTHER)
    filled = match_resting([second, far, done, elsewhere, first], market, now=9)
    assert filled == [first, second]
    assert [o.filled_qty for o in (first, second, far, done, elsewhere)] == [
        D("0.5"),
        D("0.5"),
        0,
        0,
        0,
    ]


def test_zero_liquidity_fills_nothing() -> None:
    resting = order(1, Side.BUY, "95")
    assert match_resting([resting], Market(DEMO, D("90"), liquidity=D("0")), now=1) == []
    assert resting.status is OrderStatus.NEW
