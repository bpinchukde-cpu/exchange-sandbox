"""Domain events raised by the order aggregate."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .model import Order


@dataclass(frozen=True)
class OrderUpdated:
    """An order was booked or changed state.

    ``order`` is a copy taken at the moment of the change, so later transitions
    of the live order do not alter an event that is still waiting for delivery.
    """

    order: Order
