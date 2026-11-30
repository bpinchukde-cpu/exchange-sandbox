"""Delivers domain events to per-owner asyncio queues (one per open stream)."""

from __future__ import annotations

import asyncio
from collections import defaultdict

from ..domain.events import OrderUpdated


class QueueEventBus:
    """An :class:`~exchange_sandbox.application.ports.EventPublisher` with subscribers.

    Subscriptions are independent of the order state, so connected streams keep
    working across a sandbox reset.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[OrderUpdated]]] = defaultdict(set)

    def subscribe(self, owner: str) -> asyncio.Queue[OrderUpdated]:
        queue: asyncio.Queue[OrderUpdated] = asyncio.Queue()
        self._subscribers[owner].add(queue)
        return queue

    def unsubscribe(self, owner: str, queue: asyncio.Queue[OrderUpdated]) -> None:
        self._subscribers[owner].discard(queue)

    def publish(self, event: OrderUpdated) -> None:
        for queue in self._subscribers.get(event.order.owner, ()):
            queue.put_nowait(event)
