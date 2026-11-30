"""Application service for orders and markets.

Each public method is one use case. It loads aggregates from the repositories,
lets the domain apply its rules, and hands the recorded events to the publisher.
"""

from __future__ import annotations

from decimal import Decimal

from ..domain.errors import (
    ClientOrderIdConflict,
    OrderNotCancelable,
    OrderNotFound,
    UnknownInstrument,
)
from ..domain.matching import match_on_arrival, match_resting
from ..domain.model import Market, Order, OrderStatus
from ..domain.repositories import MarketRepository, OrderRepository
from .commands import PlaceOrder
from .ports import Clock, EventPublisher


class OrderService:
    def __init__(
        self,
        orders: OrderRepository,
        markets: MarketRepository,
        publisher: EventPublisher,
        clock: Clock,
    ) -> None:
        self._orders = orders
        self._markets = markets
        self._publisher = publisher
        self._clock = clock

    # -- queries -----------------------------------------------------------------

    def get(self, owner: str, order_id: str) -> Order:
        order = self._orders.get(order_id)
        if order is None or order.owner != owner:
            raise OrderNotFound(f"order {order_id} not found")
        return order

    def get_by_client_id(self, owner: str, client_order_id: str) -> Order:
        order = self._orders.get_by_client_id(owner, client_order_id)
        if order is None:
            raise OrderNotFound(f"client order id {client_order_id} not found")
        return order

    def open_orders(self, owner: str, instrument: str | None = None) -> list[Order]:
        return [
            o
            for o in self._orders.list_all()
            if o.owner == owner
            and not o.status.is_terminal
            and (instrument is None or o.instrument == instrument)
        ]

    def all_orders(self) -> list[Order]:
        return self._orders.list_all()

    def markets(self) -> list[Market]:
        return self._markets.list_all()

    # -- commands ----------------------------------------------------------------

    def place(self, owner: str, command: PlaceOrder) -> tuple[Order, bool]:
        """Book an order. Returns ``(order, created)``.

        A repeated ``client_order_id`` with identical parameters returns the
        existing order with ``created=False``; different parameters are a
        conflict. Either way no second order is booked.
        """
        if command.client_order_id is not None:
            existing = self._orders.get_by_client_id(owner, command.client_order_id)
            if existing is not None:
                if not command.has_same_terms(existing):
                    raise ClientOrderIdConflict(command.client_order_id)
                return existing, False

        market = self._market(command.instrument)
        order = Order.create(
            sequence=self._orders.next_sequence(),
            owner=owner,
            instrument=market.instrument,
            side=command.side,
            type=command.type,
            quantity=command.quantity,
            price=command.price,
            time_in_force=command.time_in_force,
            client_order_id=command.client_order_id,
            now=self._clock(),
        )
        self._orders.add(order)
        self._publish(order)
        match_on_arrival(order, market, self._clock())
        self._publish(order)
        return order, True

    def cancel(self, owner: str, order_id: str) -> Order:
        order = self.get(owner, order_id)
        if order.status.is_terminal:
            raise OrderNotCancelable(order_id, order.status)
        order.transition(OrderStatus.CANCELED, self._clock())
        self._publish(order)
        return order

    def set_reference_price(
        self, symbol: str, price: Decimal, liquidity: Decimal | None = None
    ) -> None:
        """Set the reference price and run a matching pass over resting orders."""
        market = self._market(symbol)
        market.set_reference_price(price, liquidity)
        for order in match_resting(self._orders.list_all(), market, self._clock()):
            self._publish(order)

    def reset(self) -> None:
        """Drop all orders and restore default markets and prices."""
        self._orders.clear()
        self._markets.reset()

    # -- internals ---------------------------------------------------------------

    def _market(self, symbol: str) -> Market:
        market = self._markets.get(symbol)
        if market is None:
            raise UnknownInstrument(symbol)
        return market

    def _publish(self, order: Order) -> None:
        for event in order.pull_events():
            self._publisher.publish(event)
