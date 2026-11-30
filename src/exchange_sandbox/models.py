"""Domain model: instruments, orders and the order lifecycle state machine."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class TimeInForce(StrEnum):
    GTC = "GTC"  # rest until filled or canceled
    IOC = "IOC"  # fill what is possible now, expire the rest
    POST_ONLY = "POST_ONLY"  # reject if it would fill immediately


class OrderStatus(StrEnum):
    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"

    @property
    def is_terminal(self) -> bool:
        return not TRANSITIONS[self]


# Allowed transitions. A state with no outgoing transitions is terminal.
# PARTIALLY_FILLED -> PARTIALLY_FILLED is a further partial fill.
TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.NEW: frozenset(
        {
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.FILLED,
            OrderStatus.CANCELED,
            OrderStatus.EXPIRED,
            OrderStatus.REJECTED,
        }
    ),
    OrderStatus.PARTIALLY_FILLED: frozenset(
        {
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.FILLED,
            OrderStatus.CANCELED,
            OrderStatus.EXPIRED,
        }
    ),
    OrderStatus.FILLED: frozenset(),
    OrderStatus.CANCELED: frozenset(),
    OrderStatus.EXPIRED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
}


class InvalidTransition(Exception):
    def __init__(self, current: OrderStatus, target: OrderStatus) -> None:
        super().__init__(f"illegal order transition {current} -> {target}")
        self.current = current
        self.target = target


@dataclass(frozen=True)
class Instrument:
    symbol: str
    tick_size: Decimal
    qty_step: Decimal
    min_qty: Decimal

    def to_dict(self) -> dict[str, str]:
        return {
            "symbol": self.symbol,
            "tick_size": str(self.tick_size),
            "qty_step": str(self.qty_step),
            "min_qty": str(self.min_qty),
        }


DEFAULT_INSTRUMENTS: tuple[tuple[Instrument, Decimal], ...] = (
    (
        Instrument("DEMO-USD", Decimal("0.01"), Decimal("0.001"), Decimal("0.001")),
        Decimal("100.00"),
    ),
    (Instrument("TEST-USD", Decimal("0.5"), Decimal("1"), Decimal("1")), Decimal("2500.0")),
)


@dataclass
class Order:
    order_id: str
    client_order_id: str
    owner: str
    instrument: str
    side: Side
    type: OrderType
    time_in_force: TimeInForce
    quantity: Decimal
    price: Decimal | None
    created_at: int
    updated_at: int
    status: OrderStatus = OrderStatus.NEW
    filled_qty: Decimal = Decimal(0)
    avg_fill_price: Decimal | None = None
    version: int = 1
    _notional: Decimal = field(default=Decimal(0), repr=False)

    @property
    def remaining_qty(self) -> Decimal:
        return self.quantity - self.filled_qty

    def transition(self, target: OrderStatus, now: int) -> None:
        """Move to ``target`` or raise :class:`InvalidTransition`."""
        if target not in TRANSITIONS[self.status]:
            raise InvalidTransition(self.status, target)
        self.status = target
        self.updated_at = now
        self.version += 1

    def fill(self, qty: Decimal, price: Decimal, now: int) -> None:
        """Apply a fill and move to PARTIALLY_FILLED or FILLED."""
        if qty <= 0 or qty > self.remaining_qty:
            raise ValueError(f"invalid fill quantity {qty} (remaining {self.remaining_qty})")
        target = OrderStatus.FILLED if qty == self.remaining_qty else OrderStatus.PARTIALLY_FILLED
        if target not in TRANSITIONS[self.status]:
            raise InvalidTransition(self.status, target)
        self.filled_qty += qty
        self._notional += qty * price
        self.avg_fill_price = self._notional / self.filled_qty
        self.transition(target, now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "client_order_id": self.client_order_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "type": self.type.value,
            "time_in_force": self.time_in_force.value,
            "quantity": str(self.quantity),
            "price": None if self.price is None else str(self.price),
            "status": self.status.value,
            "filled_qty": str(self.filled_qty),
            "avg_fill_price": None if self.avg_fill_price is None else str(self.avg_fill_price),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "version": self.version,
        }
