"""Domain model: instruments, markets, orders and the order lifecycle state machine."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum

from .errors import (
    InvalidFill,
    InvalidPrice,
    InvalidQuantity,
    InvalidTimeInForce,
    InvalidTransition,
)
from .events import OrderUpdated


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


@dataclass(frozen=True)
class Instrument:
    """Value object: what can be traded and in which increments."""

    symbol: str
    tick_size: Decimal
    qty_step: Decimal
    min_qty: Decimal

    def validate_quantity(self, quantity: Decimal) -> None:
        if quantity < self.min_qty or quantity % self.qty_step != 0:
            raise InvalidQuantity(
                f"quantity must be >= {self.min_qty} and a multiple of {self.qty_step}"
            )

    def validate_limit_price(self, price: Decimal | None) -> None:
        if price is None or price <= 0 or price % self.tick_size != 0:
            raise InvalidPrice(f"limit price must be positive and a multiple of {self.tick_size}")


@dataclass
class Market:
    """Entity: an instrument with its current reference price and liquidity cap."""

    instrument: Instrument
    price: Decimal
    liquidity: Decimal | None = None  # max fill per order per matching pass

    @property
    def symbol(self) -> str:
        return self.instrument.symbol

    def set_reference_price(self, price: Decimal, liquidity: Decimal | None = None) -> None:
        if price <= 0:
            raise InvalidPrice("price must be positive")
        self.price = price
        self.liquidity = liquidity


DEFAULT_INSTRUMENTS: tuple[tuple[Instrument, Decimal], ...] = (
    (
        Instrument("DEMO-USD", Decimal("0.01"), Decimal("0.001"), Decimal("0.001")),
        Decimal("100.00"),
    ),
    (Instrument("TEST-USD", Decimal("0.5"), Decimal("1"), Decimal("1")), Decimal("2500.0")),
)


@dataclass
class Order:
    """Aggregate root. Every state change bumps ``version`` and records an event."""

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
    _events: list[OrderUpdated] = field(default_factory=list, init=False, repr=False, compare=False)

    @classmethod
    def create(
        cls,
        *,
        sequence: int,
        owner: str,
        instrument: Instrument,
        side: Side,
        type: OrderType,
        quantity: Decimal,
        price: Decimal | None,
        time_in_force: TimeInForce,
        client_order_id: str | None,
        now: int,
    ) -> Order:
        """Validate the terms against ``instrument`` and book a ``NEW`` order.

        ``sequence`` numbers the venue order id; without a client order id one
        is generated from it.
        """
        instrument.validate_quantity(quantity)
        if type is OrderType.MARKET:
            if price is not None:
                raise InvalidPrice("market orders do not take a price")
            if time_in_force is TimeInForce.POST_ONLY:
                raise InvalidTimeInForce("market orders cannot be POST_ONLY")
        else:
            instrument.validate_limit_price(price)
        order = cls(
            order_id=f"ord-{sequence:08d}",
            client_order_id=client_order_id or f"auto-{sequence:08d}",
            owner=owner,
            instrument=instrument.symbol,
            side=side,
            type=type,
            time_in_force=time_in_force,
            quantity=quantity,
            price=price,
            created_at=now,
            updated_at=now,
        )
        order._record()
        return order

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
        self._record()

    def fill(self, qty: Decimal, price: Decimal, now: int) -> None:
        """Apply a fill and move to PARTIALLY_FILLED or FILLED."""
        if qty <= 0 or qty > self.remaining_qty:
            raise InvalidFill(f"invalid fill quantity {qty} (remaining {self.remaining_qty})")
        target = OrderStatus.FILLED if qty == self.remaining_qty else OrderStatus.PARTIALLY_FILLED
        if target not in TRANSITIONS[self.status]:
            raise InvalidTransition(self.status, target)
        self.filled_qty += qty
        self._notional += qty * price
        self.avg_fill_price = self._notional / self.filled_qty
        self.transition(target, now)

    def pull_events(self) -> list[OrderUpdated]:
        """Return the events recorded since the last call and forget them."""
        events, self._events = self._events, []
        return events

    def _record(self) -> None:
        self._events.append(OrderUpdated(replace(self)))
