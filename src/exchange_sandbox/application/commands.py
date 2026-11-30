"""Commands: the input of a use case, already parsed but not yet validated."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..domain.model import Order, OrderType, Side, TimeInForce


@dataclass(frozen=True)
class PlaceOrder:
    instrument: str
    side: Side
    type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    client_order_id: str | None = None

    def has_same_terms(self, order: Order) -> bool:
        """Whether ``order`` is what this command would book (client order id aside)."""
        return (
            order.instrument == self.instrument
            and order.side == self.side
            and order.type == self.type
            and order.quantity == self.quantity
            and order.price == self.price
            and order.time_in_force == self.time_in_force
        )
