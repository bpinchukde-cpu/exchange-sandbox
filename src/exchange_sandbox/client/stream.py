"""WebSocket order stream consumer with reconnect and REST resync.

Gap handling on every (re)connect:

1. Connect and wait for ``subscribed``; from here on, updates are buffered
   by the socket, so nothing that happens after this point is lost.
2. Fetch open orders over REST and apply them.
3. Any order the local view still holds as open but the venue no longer
   lists as open finished while we were disconnected: fetch it by id.
4. Apply buffered and live stream messages.

Every order carries a ``version`` that increases with each transition, so a
snapshot and a stream message describing the same change can arrive in any
order; older versions are ignored.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from .rest import ApiRequestError, ClientOrder, RetriesExhausted, RetryPolicy, SandboxClient

log = logging.getLogger(__name__)

RECONNECT_ERRORS = (WebSocketException, OSError, TimeoutError, RetriesExhausted)


class OrderStream:
    def __init__(
        self,
        client: SandboxClient,
        *,
        on_update: Callable[[ClientOrder], None] | None = None,
        reconnect: RetryPolicy | None = None,
        rng: random.Random | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._on_update = on_update
        self._reconnect = reconnect or RetryPolicy(base_delay=0.2, max_delay=10.0)
        self._rng = rng or random.Random()
        self._sleep = sleep
        self._changed = asyncio.Event()
        self.orders: dict[str, ClientOrder] = {}
        self.connections = 0
        self.resyncs = 0

    async def run(self) -> None:
        """Consume the stream until cancelled, reconnecting with backoff."""
        failures = 0
        while True:
            try:
                async with connect(self._client.signed_ws_url(), open_timeout=5) as ws:
                    await self._expect_subscribed(ws)
                    self.connections += 1
                    failures = 0
                    await self._resync()
                    async for raw in ws:
                        self._handle(json.loads(raw))
                log.info("order stream closed by server")
            except RECONNECT_ERRORS as exc:
                log.warning("order stream lost: %r", exc)
            delay = self._reconnect.backoff(failures, self._rng)
            failures += 1
            await self._sleep(delay)

    def track(self, order: ClientOrder) -> None:
        """Add an order the caller just placed, so a later resync can follow it."""
        self._apply(order)

    async def wait_until(self, predicate: Callable[[OrderStream], bool]) -> None:
        """Wait until ``predicate(self)`` holds; wrap in ``asyncio.timeout`` to bound it."""
        while not predicate(self):
            await self._changed.wait()

    # -- internals -----------------------------------------------------------------

    async def _expect_subscribed(self, ws: ClientConnection) -> None:
        first: dict[str, Any] = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        if first.get("type") == "error":
            # Credentials are wrong; reconnecting will not help.
            raise ApiRequestError(401, first.get("code", "ERROR"), first.get("message", ""))
        if first.get("type") != "subscribed":
            raise WebSocketException(f"unexpected first message {first!r}")

    async def _resync(self) -> None:
        open_now = await self._client.open_orders()
        for order in open_now:
            self._apply(order)
        listed = {o.order_id for o in open_now}
        for order_id, known in list(self.orders.items()):
            if known.is_open and order_id not in listed:
                self._apply(await self._client.get_order(order_id))
        self.resyncs += 1
        self._notify()

    def _handle(self, message: dict[str, Any]) -> None:
        if message.get("type") == "order":
            self._apply(ClientOrder.from_json(message["order"]))

    def _apply(self, order: ClientOrder) -> None:
        known = self.orders.get(order.order_id)
        if known is not None and known.version >= order.version:
            return
        self.orders[order.order_id] = order
        if self._on_update is not None:
            self._on_update(order)
        self._notify()

    def _notify(self) -> None:
        # Wake current waiters, then hand out a fresh event for the next change.
        self._changed.set()
        self._changed = asyncio.Event()
