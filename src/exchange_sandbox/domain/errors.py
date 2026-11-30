"""Domain errors: a broken rule of the venue, independent of how it is reported."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .model import OrderStatus


class DomainError(Exception):
    """Base class. ``str(error)`` is a message suitable for the API caller."""


# -- order terms ---------------------------------------------------------------------


class UnknownInstrument(DomainError):
    def __init__(self, symbol: str) -> None:
        super().__init__(f"unknown instrument {symbol}")
        self.symbol = symbol


class InvalidQuantity(DomainError):
    pass


class InvalidPrice(DomainError):
    pass


class InvalidTimeInForce(DomainError):
    pass


# -- order lookup and lifecycle ------------------------------------------------------


class OrderNotFound(DomainError):
    pass


class OrderNotCancelable(DomainError):
    def __init__(self, order_id: str, status: OrderStatus) -> None:
        super().__init__(f"order {order_id} is {status}")
        self.order_id = order_id
        self.status = status


class ClientOrderIdConflict(DomainError):
    def __init__(self, client_order_id: str) -> None:
        super().__init__(f"client order id {client_order_id} was used for a different order")
        self.client_order_id = client_order_id


class InvalidTransition(DomainError):
    """A state machine violation. Callers check state first, so this signals a bug."""

    def __init__(self, current: OrderStatus, target: OrderStatus) -> None:
        super().__init__(f"illegal order transition {current} -> {target}")
        self.current = current
        self.target = target


class InvalidFill(DomainError):
    """A fill of zero, a negative quantity, or more than the remaining quantity."""
