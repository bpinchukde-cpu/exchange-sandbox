"""Request bodies and response serialisers. Decimals travel as strings."""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ...application.commands import PlaceOrder
from ...domain.events import OrderUpdated
from ...domain.model import Instrument, Market, Order, OrderType, Side, TimeInForce

# -- request bodies --------------------------------------------------------------------


class PlaceOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument: str
    side: Side
    type: OrderType
    quantity: Decimal = Field(gt=0)
    price: Decimal | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    client_order_id: str | None = Field(
        None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$"
    )

    def to_command(self) -> PlaceOrder:
        return PlaceOrder(**self.model_dump())


class PriceBody(BaseModel):
    instrument: str
    price: Decimal = Field(gt=0)
    liquidity: Decimal | None = Field(
        None, gt=0, description="Max quantity one order can fill per matching pass"
    )


# -- responses and stream messages -----------------------------------------------------


def order_to_dict(order: Order) -> dict[str, Any]:
    """The public view of an order. ``owner`` is left out (it is the caller's key)."""
    return {
        "order_id": order.order_id,
        "client_order_id": order.client_order_id,
        "instrument": order.instrument,
        "side": order.side.value,
        "type": order.type.value,
        "time_in_force": order.time_in_force.value,
        "quantity": str(order.quantity),
        "price": None if order.price is None else str(order.price),
        "status": order.status.value,
        "filled_qty": str(order.filled_qty),
        "avg_fill_price": None if order.avg_fill_price is None else str(order.avg_fill_price),
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "version": order.version,
    }


def instrument_to_dict(instrument: Instrument) -> dict[str, str]:
    return {
        "symbol": instrument.symbol,
        "tick_size": str(instrument.tick_size),
        "qty_step": str(instrument.qty_step),
        "min_qty": str(instrument.min_qty),
    }


def market_to_dict(market: Market) -> dict[str, str]:
    return {**instrument_to_dict(market.instrument), "reference_price": str(market.price)}


def order_message(event: OrderUpdated) -> dict[str, Any]:
    """The stream message for an order event."""
    return {"type": "order", "order": order_to_dict(event.order)}
