"""The interface layer: domain errors to HTTP, and domain objects to JSON."""

from decimal import Decimal

import pytest

from exchange_sandbox.domain.errors import (
    ClientOrderIdConflict,
    DomainError,
    InvalidPrice,
    InvalidQuantity,
    InvalidTimeInForce,
    OrderNotCancelable,
    OrderNotFound,
    UnknownInstrument,
)
from exchange_sandbox.domain.events import OrderUpdated
from exchange_sandbox.domain.model import (
    Instrument,
    Market,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)
from exchange_sandbox.interfaces.http.errors import ErrorCode, from_domain_error
from exchange_sandbox.interfaces.http.schemas import market_to_dict, order_message, order_to_dict


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (UnknownInstrument("NOPE"), 400, ErrorCode.UNKNOWN_INSTRUMENT),
        (InvalidQuantity("q"), 400, ErrorCode.INVALID_QUANTITY),
        (InvalidPrice("p"), 400, ErrorCode.INVALID_PRICE),
        (InvalidTimeInForce("t"), 400, ErrorCode.VALIDATION_ERROR),
        (OrderNotFound("order x not found"), 404, ErrorCode.ORDER_NOT_FOUND),
        (OrderNotCancelable("x", OrderStatus.FILLED), 409, ErrorCode.ORDER_NOT_CANCELABLE),
        (ClientOrderIdConflict("c"), 409, ErrorCode.CLIENT_ORDER_ID_CONFLICT),
    ],
)
def test_domain_errors_map_to_status_and_code(
    error: DomainError, status: int, code: ErrorCode
) -> None:
    api_error = from_domain_error(error)
    assert (api_error.status, api_error.code) == (status, code)
    assert api_error.body() == {"code": code.value, "message": str(error)}


def test_error_messages_name_the_subject() -> None:
    assert str(UnknownInstrument("NOPE")) == "unknown instrument NOPE"
    assert str(OrderNotCancelable("ord-1", OrderStatus.FILLED)) == "order ord-1 is FILLED"
    assert str(ClientOrderIdConflict("c-1")) == (
        "client order id c-1 was used for a different order"
    )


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


def test_order_to_dict_serialises_decimals_as_strings() -> None:
    data = order_to_dict(make_order("0.5"))
    assert data["quantity"] == "0.5"
    assert data["price"] == "10"
    assert data["avg_fill_price"] is None
    assert "owner" not in data


def test_order_message_and_market_shapes() -> None:
    order = make_order()
    assert order_message(OrderUpdated(order)) == {"type": "order", "order": order_to_dict(order)}
    market = Market(Instrument("X-USD", Decimal("0.5"), Decimal("1"), Decimal("1")), Decimal("7"))
    assert market_to_dict(market) == {
        "symbol": "X-USD",
        "tick_size": "0.5",
        "qty_step": "1",
        "min_qty": "1",
        "reference_price": "7",
    }
