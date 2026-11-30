"""Repository interfaces for the order aggregate and the markets."""

from __future__ import annotations

from typing import Protocol

from .model import Market, Order


class OrderRepository(Protocol):
    def next_sequence(self) -> int:
        """The sequence number the next added order takes. Calling it reserves nothing."""

    def add(self, order: Order) -> None:
        """Store a new order and index it by ``(owner, client_order_id)``."""

    def get(self, order_id: str) -> Order | None:
        """The order with this venue id, for any owner."""

    def get_by_client_id(self, owner: str, client_order_id: str) -> Order | None:
        """The order this owner placed under ``client_order_id``."""

    def list_all(self) -> list[Order]:
        """Every order, in the order they were added."""

    def clear(self) -> None:
        """Forget every order and restart the sequence."""


class MarketRepository(Protocol):
    def get(self, symbol: str) -> Market | None:
        """The market for ``symbol``."""

    def list_all(self) -> list[Market]:
        """Every market."""

    def reset(self) -> None:
        """Restore the default markets and reference prices."""
