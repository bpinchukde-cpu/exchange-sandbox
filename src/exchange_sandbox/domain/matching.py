"""Matching: a domain service that fills orders against a market's reference price.

There is no counterparty order book. Each market has a reference price set by
the admin API; market orders fill at that price and limit orders fill at their
own limit price once the reference price crosses it. An optional per-market
``liquidity`` caps how much a single order can fill in one matching pass, which
produces partial fills.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from .model import Market, Order, OrderStatus, OrderType, Side, TimeInForce


def crosses(order: Order, reference: Decimal) -> bool:
    """Whether ``order`` would fill at ``reference``."""
    if order.type is OrderType.MARKET or order.price is None:
        return True
    if order.side is Side.BUY:
        return reference <= order.price
    return reference >= order.price


def match_on_arrival(order: Order, market: Market, now: int) -> None:
    """Apply the time in force rules to a newly booked order.

    ``POST_ONLY`` is rejected if it would fill. A crossing order fills (up to the
    liquidity cap). Whatever a ``MARKET`` or ``IOC`` order could not fill expires.
    """
    crossing = crosses(order, market.price)
    if order.time_in_force is TimeInForce.POST_ONLY and crossing:
        order.transition(OrderStatus.REJECTED, now)
        return
    if crossing:
        fill_price = market.price if order.type is OrderType.MARKET else order.price
        assert fill_price is not None
        _fill(order, market, fill_price, now)
    immediate = order.type is OrderType.MARKET or order.time_in_force is TimeInForce.IOC
    if immediate and not order.status.is_terminal:
        order.transition(OrderStatus.EXPIRED, now)


def match_resting(orders: Iterable[Order], market: Market, now: int) -> list[Order]:
    """One matching pass after a reference price change, in venue order id order.

    Returns the orders that filled, in the order they filled.
    """
    resting = sorted((o for o in orders if o.instrument == market.symbol), key=lambda o: o.order_id)
    filled = []
    for order in resting:
        if order.status.is_terminal or not crosses(order, market.price):
            continue
        if _fill(order, market, order.price or market.price, now):
            filled.append(order)
    return filled


def _fill(order: Order, market: Market, price: Decimal, now: int) -> bool:
    qty = order.remaining_qty
    if market.liquidity is not None:
        qty = min(qty, market.liquidity)
    if qty <= 0:
        return False
    order.fill(qty, price, now)
    return True
