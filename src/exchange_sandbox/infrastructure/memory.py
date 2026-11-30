"""In-memory repositories. All sandbox state lives in one process and dies with it."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from ..domain.model import DEFAULT_INSTRUMENTS, Instrument, Market, Order


class InMemoryOrderRepository:
    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}
        self._by_client_id: dict[tuple[str, str], Order] = {}

    def next_sequence(self) -> int:
        # Orders are never removed one by one, so the count is a gapless sequence.
        return len(self._orders) + 1

    def add(self, order: Order) -> None:
        self._orders[order.order_id] = order
        self._by_client_id[(order.owner, order.client_order_id)] = order

    def get(self, order_id: str) -> Order | None:
        return self._orders.get(order_id)

    def get_by_client_id(self, owner: str, client_order_id: str) -> Order | None:
        return self._by_client_id.get((owner, client_order_id))

    def list_all(self) -> list[Order]:
        return list(self._orders.values())

    def clear(self) -> None:
        self._orders.clear()
        self._by_client_id.clear()


class InMemoryMarketRepository:
    def __init__(
        self, defaults: Iterable[tuple[Instrument, Decimal]] = DEFAULT_INSTRUMENTS
    ) -> None:
        self._defaults = tuple(defaults)
        self.reset()

    def get(self, symbol: str) -> Market | None:
        return self._markets.get(symbol)

    def list_all(self) -> list[Market]:
        return list(self._markets.values())

    def reset(self) -> None:
        self._markets = {inst.symbol: Market(inst, price) for inst, price in self._defaults}
