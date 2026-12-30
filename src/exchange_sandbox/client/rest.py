"""Resilient async REST client.

Retry rules:

* Reads and cancels are retried on transport errors, timeouts, 429 and 5xx,
  with exponential backoff and full jitter; ``Retry-After`` wins over backoff.
* Other 4xx responses are final and raised as :class:`ApiRequestError`.
* Order placement is never resent blindly. A 429 means the venue refused the
  request before processing, so it is resent. A timeout, dropped connection
  or 5xx is *ambiguous*: the order may exist. The client then looks the order
  up by its ``client_order_id`` and only resends (with the same id) if the
  venue confirms it does not have it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

from .. import signing

log = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({500, 502, 503, 504})
TRANSPORT_ERRORS = (httpx.TransportError, TimeoutError)
ORDERS = "/api/v1/orders"


class ClientError(Exception):
    """Base class for client errors."""


class ApiRequestError(ClientError):
    """The venue answered with an error response."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class RetriesExhausted(ClientError):
    """All attempts failed with retryable errors; ``__cause__`` is the last one."""


class OrderStateUnknown(ClientError):
    """An order send was ambiguous and the venue could not be asked about it.

    The order may or may not exist. Do not resend with a new client order id;
    query ``client_order_id`` again once the venue is reachable.
    """

    def __init__(self, client_order_id: str) -> None:
        super().__init__(f"state of order {client_order_id} is unknown")
        self.client_order_id = client_order_id


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 0.1
    max_delay: float = 5.0

    def backoff(self, attempt: int, rng: random.Random) -> float:
        """Full jitter: uniform in ``[0, min(max_delay, base_delay * 2**attempt)]``."""
        return rng.uniform(0, min(self.max_delay, self.base_delay * 2**attempt))


@dataclass(frozen=True)
class ClientOrder:
    order_id: str
    client_order_id: str
    instrument: str
    side: str
    type: str
    status: str
    quantity: Decimal
    price: Decimal | None
    filled_qty: Decimal
    avg_fill_price: Decimal | None
    version: int

    @property
    def is_open(self) -> bool:
        return self.status in ("NEW", "PARTIALLY_FILLED")

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ClientOrder:
        def dec(value: str | None) -> Decimal | None:
            return None if value is None else Decimal(value)

        return cls(
            order_id=data["order_id"],
            client_order_id=data["client_order_id"],
            instrument=data["instrument"],
            side=data["side"],
            type=data["type"],
            status=data["status"],
            quantity=Decimal(data["quantity"]),
            price=dec(data["price"]),
            filled_qty=Decimal(data["filled_qty"]),
            avg_fill_price=dec(data["avg_fill_price"]),
            version=data["version"],
        )


def new_client_order_id() -> str:
    return f"cl-{uuid.uuid4().hex[:24]}"


class SandboxClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        api_secret: str,
        *,
        timeout: float = 5.0,
        retry: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rng: random.Random | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._key = api_key
        self._secret = api_secret
        self._timeout = timeout
        self.retry = retry or RetryPolicy()
        self._rng = rng or random.Random()
        self._sleep = sleep
        self._clock = clock
        self._http = httpx.AsyncClient(base_url=self.base_url, transport=transport, timeout=timeout)

    async def __aenter__(self) -> SandboxClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # -- public API ----------------------------------------------------------------

    async def server_time(self) -> int:
        data = await self._call("GET", "/api/v1/time", signed=False)
        return int(data["server_time"])

    async def instruments(self) -> list[dict[str, str]]:
        data: list[dict[str, str]] = await self._call("GET", "/api/v1/instruments", signed=False)
        return data

    async def get_order(self, order_id: str) -> ClientOrder:
        return ClientOrder.from_json(await self._call("GET", f"{ORDERS}/{order_id}"))

    async def find_order(self, client_order_id: str) -> ClientOrder | None:
        """Look an order up by client order id; ``None`` if the venue has no such order."""
        try:
            data = await self._call("GET", f"{ORDERS}/by-client-id/{client_order_id}")
        except ApiRequestError as exc:
            if exc.code == "ORDER_NOT_FOUND":
                return None
            raise
        return ClientOrder.from_json(data)

    async def open_orders(self, instrument: str | None = None) -> list[ClientOrder]:
        params = {"instrument": instrument} if instrument else None
        data = await self._call("GET", f"{ORDERS}/open", params=params)
        return [ClientOrder.from_json(o) for o in data]

    async def cancel_order(self, order_id: str) -> ClientOrder:
        try:
            return ClientOrder.from_json(await self._call("DELETE", f"{ORDERS}/{order_id}"))
        except ApiRequestError as exc:
            if exc.code != "ORDER_NOT_CANCELABLE":
                raise
            # An earlier attempt may have succeeded without us seeing the response.
            order = await self.get_order(order_id)
            if order.status == "CANCELED":
                return order
            raise

    async def place_order(
        self,
        instrument: str,
        side: str,
        type: str,
        quantity: Decimal | str,
        price: Decimal | str | None = None,
        *,
        time_in_force: str = "GTC",
        client_order_id: str | None = None,
    ) -> ClientOrder:
        cid = client_order_id or new_client_order_id()
        body: dict[str, Any] = {
            "instrument": instrument,
            "side": side,
            "type": type,
            "quantity": str(quantity),
            "time_in_force": time_in_force,
            "client_order_id": cid,
        }
        if price is not None:
            body["price"] = str(price)

        last: Exception | None = None
        delay = 0.0
        for attempt in range(self.retry.max_attempts):
            if attempt:
                await self._sleep(delay)
            delay = self.retry.backoff(attempt, self._rng)
            try:
                resp = await self._send("POST", ORDERS, body=body)
            except TRANSPORT_ERRORS as exc:
                last = exc
            else:
                if resp.is_success:
                    return ClientOrder.from_json(resp.json())
                last = _api_error(resp)
                if resp.status_code == 429:
                    delay = _retry_after(resp, default=delay)
                    log.info("order %s throttled, resending in %.2fs", cid, delay)
                    continue
                if resp.status_code < 500:  # a refusal; any 5xx may hide a booked order
                    raise last

            # Ambiguous outcome: ask the venue before deciding to resend.
            log.warning("order %s: ambiguous result (%r), reconciling", cid, last)
            try:
                existing = await self.find_order(cid)
            except (RetriesExhausted, ApiRequestError) as exc:
                raise OrderStateUnknown(cid) from exc
            if existing is not None:
                log.info("order %s was accepted (status %s)", cid, existing.status)
                return existing
        raise RetriesExhausted(
            f"order {cid} not placed after {self.retry.max_attempts} attempts"
        ) from last

    def signed_ws_url(self, path: str = "/ws/orders") -> str:
        ts = int(self._clock() * 1000)
        query = [("api_key", self._key), ("timestamp", str(ts))]
        query.append(("signature", signing.sign(self._secret, ts, "GET", path, query)))
        ws_base = self.base_url.replace("https://", "wss://").replace("http://", "ws://")
        return f"{ws_base}{path}?{urlencode(query)}"

    # -- transport -----------------------------------------------------------------

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> httpx.Response:
        """One attempt. ``asyncio.timeout`` bounds the whole exchange, not just each read."""
        raw = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
        headers = {"Content-Type": "application/json"} if raw else {}
        if signed:
            ts = int(self._clock() * 1000)
            query = list((params or {}).items())
            headers[signing.HEADER_API_KEY] = self._key
            headers[signing.HEADER_TIMESTAMP] = str(ts)
            headers[signing.HEADER_SIGNATURE] = signing.sign(
                self._secret, ts, method, path, query, raw
            )
        async with asyncio.timeout(self._timeout):
            return await self._http.request(
                method, path, params=params, content=raw or None, headers=headers
            )

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        """Send a request that is safe to repeat, retrying retryable failures."""
        last: Exception | None = None
        delay = 0.0
        for attempt in range(self.retry.max_attempts):
            if attempt:
                await self._sleep(delay)
            delay = self.retry.backoff(attempt, self._rng)
            try:
                resp = await self._send(method, path, **kwargs)
            except TRANSPORT_ERRORS as exc:
                last = exc
                continue
            if resp.is_success:
                return resp.json()
            last = _api_error(resp)
            if resp.status_code == 429:
                delay = _retry_after(resp, default=delay)
            elif resp.status_code not in RETRYABLE_STATUS:
                raise last
            log.info("%s %s failed with %s, retrying in %.2fs", method, path, last, delay)
        raise RetriesExhausted(
            f"{method} {path} failed after {self.retry.max_attempts} attempts"
        ) from last


def _api_error(resp: httpx.Response) -> ApiRequestError:
    try:
        data = resp.json()
        return ApiRequestError(resp.status_code, data["code"], data.get("message", ""))
    except (ValueError, KeyError, TypeError):
        return ApiRequestError(resp.status_code, "HTTP_ERROR", resp.text[:200])


def _retry_after(resp: httpx.Response, default: float) -> float:
    try:
        return max(0.0, float(resp.headers["Retry-After"]))
    except (KeyError, ValueError):
        return default
