from decimal import Decimal

import pytest

from exchange_sandbox.models import (
    TRANSITIONS,
    InvalidTransition,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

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
    with pytest.raises(ValueError):
        order.fill(Decimal("2"), Decimal("10"), now=1)
    order.transition(OrderStatus.CANCELED, now=1)
    with pytest.raises(InvalidTransition):
        order.fill(Decimal("1"), Decimal("10"), now=2)


def test_to_dict_serialises_decimals_as_strings() -> None:
    data = make_order("0.5").to_dict()
    assert data["quantity"] == "0.5"
    assert data["price"] == "10"
    assert data["avg_fill_price"] is None
    assert "owner" not in data
