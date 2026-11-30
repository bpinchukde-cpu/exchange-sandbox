"""The order aggregate, instruments and markets, without any adapters."""

from decimal import Decimal

import pytest

from exchange_sandbox.domain.errors import (
    InvalidFill,
    InvalidPrice,
    InvalidQuantity,
    InvalidTimeInForce,
    InvalidTransition,
)
from exchange_sandbox.domain.model import (
    TRANSITIONS,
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

TERMINAL = {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.EXPIRED, OrderStatus.REJECTED}


def make_order(qty: str = "1") -> Order:
    return Order(
        order_id="ord-1",
        client_order_id="c-1",
        owner="k",
        instrument="DEMO-USD",
        side=Side.BUY,
        type=OrderType.LIMIT,
        time_in_force=TimeInForce.GTC,
        quantity=Decimal(qty),
        price=Decimal("10"),
        created_at=0,
        updated_at=0,
    )


def test_terminal_states_have_no_exits() -> None:
    assert {s for s in OrderStatus if s.is_terminal} == TERMINAL
    for status in TERMINAL:
        assert TRANSITIONS[status] == frozenset()


@pytest.mark.parametrize("terminal", sorted(TERMINAL))
@pytest.mark.parametrize("target", list(OrderStatus))
def test_terminal_states_are_final(terminal: OrderStatus, target: OrderStatus) -> None:
    order = make_order()
    order.status = terminal
    with pytest.raises(InvalidTransition):
        order.transition(target, now=1)
    assert order.status is terminal


def test_partially_filled_cannot_be_rejected_or_go_back_to_new() -> None:
    order = make_order()
    order.transition(OrderStatus.PARTIALLY_FILLED, now=1)
    for target in (OrderStatus.NEW, OrderStatus.REJECTED):
        with pytest.raises(InvalidTransition, match="PARTIALLY_FILLED -> "):
            order.transition(target, now=2)


def test_transition_bumps_version_and_timestamp() -> None:
    order = make_order()
    order.transition(OrderStatus.CANCELED, now=42)
    assert (order.status, order.version, order.updated_at) == (OrderStatus.CANCELED, 2, 42)


def test_fills_accumulate_with_decimal_average_price() -> None:
    order = make_order("0.3")
    order.fill(Decimal("0.1"), Decimal("10.10"), now=1)
    assert order.status is OrderStatus.PARTIALLY_FILLED
    order.fill(Decimal("0.2"), Decimal("10.40"), now=2)
    assert order.status is OrderStatus.FILLED
    assert order.filled_qty == Decimal("0.3")
    assert order.avg_fill_price == Decimal("10.30")
    assert order.remaining_qty == 0


def test_overfill_and_fill_after_terminal_are_rejected() -> None:
    order = make_order("1")
    with pytest.raises(InvalidFill, match="remaining 1"):
        order.fill(Decimal("2"), Decimal("10"), now=1)
    with pytest.raises(InvalidFill):
        order.fill(Decimal("0"), Decimal("10"), now=1)
    order.transition(OrderStatus.CANCELED, now=1)
    with pytest.raises(InvalidTransition):
        order.fill(Decimal("1"), Decimal("10"), now=2)


# -- instrument and market --------------------------------------------------------


@pytest.mark.parametrize("qty", ["0.001", "1", "12.345"])
def test_instrument_accepts_quantities_on_its_step(qty: str) -> None:
    DEMO.validate_quantity(D(qty))


@pytest.mark.parametrize("qty", ["0", "0.0005", "1.0001"])
def test_instrument_refuses_quantities_off_its_step(qty: str) -> None:
    with pytest.raises(InvalidQuantity, match=r">= 0\.001 and a multiple of 0\.001$"):
        DEMO.validate_quantity(D(qty))


@pytest.mark.parametrize("price", [None, "0", "-1", "90.001"])
def test_instrument_refuses_limit_prices_off_its_tick(price: str | None) -> None:
    with pytest.raises(InvalidPrice, match=r"multiple of 0\.01$"):
        DEMO.validate_limit_price(None if price is None else D(price))


def test_market_reference_price_must_be_positive() -> None:
    market = Market(DEMO, D("100"))
    market.set_reference_price(D("99"), liquidity=D("0.5"))
    assert (market.symbol, market.price, market.liquidity) == ("DEMO-USD", D("99"), D("0.5"))
    with pytest.raises(InvalidPrice, match="price must be positive"):
        market.set_reference_price(D("0"))
    assert market.price == D("99")


# -- factory and events -----------------------------------------------------------


def create(**overrides: object) -> Order:
    terms: dict[str, object] = {
        "sequence": 7,
        "owner": "k",
        "instrument": DEMO,
        "side": Side.BUY,
        "type": OrderType.LIMIT,
        "quantity": D("1"),
        "price": D("95"),
        "time_in_force": TimeInForce.GTC,
        "client_order_id": None,
        "now": 5,
    }
    terms.update(overrides)
    return Order.create(**terms)  # type: ignore[arg-type]


def test_factory_numbers_the_order_and_generates_a_client_order_id() -> None:
    order = create()
    assert (order.order_id, order.client_order_id) == ("ord-00000007", "auto-00000007")
    assert (order.status, order.version, order.created_at, order.updated_at) == (
        OrderStatus.NEW,
        1,
        5,
        5,
    )
    assert create(client_order_id="mine").client_order_id == "mine"


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"quantity": D("0.0001")}, InvalidQuantity),
        ({"price": None}, InvalidPrice),
        ({"type": OrderType.MARKET}, InvalidPrice),
        (
            {"type": OrderType.MARKET, "price": None, "time_in_force": TimeInForce.POST_ONLY},
            InvalidTimeInForce,
        ),
    ],
)
def test_factory_validates_terms(overrides: dict[str, object], error: type[Exception]) -> None:
    with pytest.raises(error):
        create(**overrides)


def test_quantity_is_checked_before_price() -> None:
    with pytest.raises(InvalidQuantity):
        create(quantity=D("0.0001"), price=D("95.001"))


def test_each_change_records_one_event_with_a_snapshot() -> None:
    order = create()
    order.fill(D("0.4"), D("95"), now=6)
    order.transition(OrderStatus.CANCELED, now=7)
    events = order.pull_events()
    assert [(e.order.status, e.order.version) for e in events] == [
        (OrderStatus.NEW, 1),
        (OrderStatus.PARTIALLY_FILLED, 2),
        (OrderStatus.CANCELED, 3),
    ]
    assert events[1].order.filled_qty == D("0.4")
    assert events[0].order is not order
    assert events[0].order.filled_qty == 0  # the snapshot did not follow the fill
    assert order.pull_events() == []
