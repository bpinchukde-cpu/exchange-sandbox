"""Order book keeping, idempotency and deterministic matching.

There is no counterparty order book. Each instrument has a reference price set
by the admin API; market orders fill at that price and limit orders fill at
their own limit price once the reference price crosses it. An optional
per-instrument ``liquidity`` caps how much a single order can fill in one
matching pass, which produces partial fills.
"""

from __future__ import annotations

import asyncio
import itertools
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .errors import ApiError, ErrorCode
from .models import (
    DEFAULT_INSTRUMENTS,
    Instrument,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)


@dataclass(frozen=True)
class OrderRequest:
    instrument: str
    side: Side
    type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    client_order_id: str | None = None


@dataclass
class Market:
    instrument: Instrument
    price: Decimal
    liquidity: Decimal | None = None  # max fill per order per matching pass


class Engine:
    def __init__(self, clock_ms: Callable[[], int]) -> None:
        self._clock_ms = clock_ms
        # Subscribers survive reset() so connected streams keep working.
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self.reset()

    def reset(self) -> None:
        """Drop all orders and restore default instruments and prices."""
        self.markets: dict[str, Market] = {
            inst.symbol: Market(inst, price) for inst, price in DEFAULT_INSTRUMENTS
        }
        self._orders: dict[str, Order] = {}
        self._by_client_id: dict[tuple[str, str], Order] = {}
        self._ids = itertools.count(1)

    # -- queries -----------------------------------------------------------------

    def get(self, owner: str, order_id: str) -> Order:
        order = self._orders.get(order_id)
        if order is None or order.owner != owner:
            raise ApiError(404, ErrorCode.ORDER_NOT_FOUND, f"order {order_id} not found")
        return order

    def get_by_client_id(self, owner: str, client_order_id: str) -> Order:
        order = self._by_client_id.get((owner, client_order_id))
        if order is None:
            raise ApiError(
                404, ErrorCode.ORDER_NOT_FOUND, f"client order id {client_order_id} not found"
            )
        return order

    def open_orders(self, owner: str, instrument: str | None = None) -> list[Order]:
        return [
            o
            for o in self._orders.values()
            if o.owner == owner
            and not o.status.is_terminal
            and (instrument is None or o.instrument == instrument)
        ]

    def all_orders(self) -> list[Order]:
        return list(self._orders.values())

    # -- commands ----------------------------------------------------------------

    def place(self, owner: str, req: OrderRequest) -> tuple[Order, bool]:
        """Book an order. Returns ``(order, created)``.

        A repeated ``client_order_id`` with identical parameters returns the
        existing order with ``created=False``; different parameters are a
        conflict. Either way no second order is booked.
        """
        if req.client_order_id is not None:
            existing = self._by_client_id.get((owner, req.client_order_id))
            if existing is not None:
                if not _same_request(existing, req):
                    raise ApiError(
                        409,
                        ErrorCode.CLIENT_ORDER_ID_CONFLICT,
                        f"client order id {req.client_order_id} was used for a different order",
                    )
                return existing, False

        market = self._validate(req)
        now = self._clock_ms()
        seq = next(self._ids)
        order = Order(
            order_id=f"ord-{seq:08d}",
            client_order_id=req.client_order_id or f"auto-{seq:08d}",
            owner=owner,
            instrument=req.instrument,
            side=req.side,
            type=req.type,
            time_in_force=req.time_in_force,
            quantity=req.quantity,
            price=req.price,
            created_at=now,
            updated_at=now,
        )
        self._orders[order.order_id] = order
        self._by_client_id[(owner, order.client_order_id)] = order
        self._publish(order)
        self._match_new(order, market)
        return order, True

    def cancel(self, owner: str, order_id: str) -> Order:
        order = self.get(owner, order_id)
        if order.status.is_terminal:
            raise ApiError(
                409, ErrorCode.ORDER_NOT_CANCELABLE, f"order {order_id} is {order.status}"
            )
        order.transition(OrderStatus.CANCELED, self._clock_ms())
        self._publish(order)
        return order

    def set_price(self, symbol: str, price: Decimal, liquidity: Decimal | None = None) -> None:
        """Set the reference price and run a matching pass over resting orders."""
        market = self._market(symbol)
        if price <= 0:
            raise ApiError(400, ErrorCode.INVALID_PRICE, "price must be positive")
        market.price = price
        market.liquidity = liquidity
        resting = sorted(
            (o for o in self._orders.values() if o.instrument == symbol),
            key=lambda o: o.order_id,
        )
        for order in resting:
            if not order.status.is_terminal and self._crosses(order, price):
                self._fill(order, market, order.price or price)

    # -- event stream ------------------------------------------------------------

    def subscribe(self, owner: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers[owner].add(queue)
        return queue

    def unsubscribe(self, owner: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers[owner].discard(queue)

    def _publish(self, order: Order) -> None:
        event = {"type": "order", "order": order.to_dict()}
        for queue in self._subscribers.get(order.owner, ()):
            queue.put_nowait(event)

    # -- internals ---------------------------------------------------------------

    def _market(self, symbol: str) -> Market:
        market = self.markets.get(symbol)
        if market is None:
            raise ApiError(400, ErrorCode.UNKNOWN_INSTRUMENT, f"unknown instrument {symbol}")
        return market

    def _validate(self, req: OrderRequest) -> Market:
        market = self._market(req.instrument)
        inst = market.instrument
        if req.quantity < inst.min_qty or req.quantity % inst.qty_step != 0:
            raise ApiError(
                400,
                ErrorCode.INVALID_QUANTITY,
                f"quantity must be >= {inst.min_qty} and a multiple of {inst.qty_step}",
            )
        if req.type is OrderType.MARKET:
            if req.price is not None:
                raise ApiError(400, ErrorCode.INVALID_PRICE, "market orders do not take a price")
            if req.time_in_force is TimeInForce.POST_ONLY:
                raise ApiError(400, ErrorCode.VALIDATION_ERROR, "market orders cannot be POST_ONLY")
        elif req.price is None or req.price <= 0 or req.price % inst.tick_size != 0:
            raise ApiError(
                400,
                ErrorCode.INVALID_PRICE,
                f"limit price must be positive and a multiple of {inst.tick_size}",
            )
        return market

    @staticmethod
    def _crosses(order: Order, reference: Decimal) -> bool:
        if order.type is OrderType.MARKET or order.price is None:
            return True
        if order.side is Side.BUY:
            return reference <= order.price
        return reference >= order.price

    def _match_new(self, order: Order, market: Market) -> None:
        crosses = self._crosses(order, market.price)
        now = self._clock_ms()
        if order.time_in_force is TimeInForce.POST_ONLY and crosses:
            order.transition(OrderStatus.REJECTED, now)
            self._publish(order)
            return
        if crosses:
            fill_price = market.price if order.type is OrderType.MARKET else order.price
            assert fill_price is not None
            self._fill(order, market, fill_price)
        immediate = order.type is OrderType.MARKET or order.time_in_force is TimeInForce.IOC
        if immediate and not order.status.is_terminal:
            order.transition(OrderStatus.EXPIRED, self._clock_ms())
            self._publish(order)

    def _fill(self, order: Order, market: Market, price: Decimal) -> None:
        qty = order.remaining_qty
        if market.liquidity is not None:
            qty = min(qty, market.liquidity)
        if qty > 0:
            order.fill(qty, price, self._clock_ms())
            self._publish(order)


def _same_request(order: Order, req: OrderRequest) -> bool:
    return (
        order.instrument == req.instrument
        and order.side == req.side
        and order.type == req.type
        and order.quantity == req.quantity
        and order.price == req.price
        and order.time_in_force == req.time_in_force
    )
