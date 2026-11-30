"""Deterministic, runtime-configurable fault injection.

Rules are matched against ``"<METHOD> <path>"`` with shell-style wildcards
(``"POST /api/v1/orders"``, ``"GET /api/v1/orders/*"``, ``"WS /ws/orders"``).
The first matching rule that still has budget is evaluated; a seeded RNG
decides whether it fires, so a given seed and request sequence always produce
the same faults.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import MutableMapping
from enum import StrEnum
from fnmatch import fnmatchcase
from typing import Any

from pydantic import BaseModel, Field
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import ErrorCode


class FaultKind(StrEnum):
    LATENCY = "latency"  # sleep before handling, then respond normally
    ERROR = "error"  # respond with a 5xx without handling
    RATE_LIMIT = "rate_limit"  # respond with 429 + Retry-After without handling
    AMBIGUOUS_ACCEPT = "ambiguous_accept"  # handle (book the order), then fail the response
    WS_DISCONNECT = "ws_disconnect"  # close a stream after N messages


class AmbiguousMode(StrEnum):
    ERROR = "error"  # client gets a 5xx although the request took effect
    DROP = "drop"  # connection is closed mid-response
    TIMEOUT = "timeout"  # response is held for delay_ms (exceed the client's timeout)


class FaultRule(BaseModel):
    route: str = Field(examples=["POST /api/v1/orders"])
    kind: FaultKind
    probability: float = Field(1.0, ge=0.0, le=1.0)
    times: int | None = Field(None, ge=1, description="Max number of triggers; unlimited if null")
    delay_ms: int = Field(0, ge=0)
    status: int = Field(503, ge=500, le=599)
    retry_after: int = Field(1, ge=0)
    mode: AmbiguousMode = AmbiguousMode.ERROR
    after_messages: int = Field(1, ge=0)


class FaultConfig(BaseModel):
    seed: int = 0
    rules: list[FaultRule] = Field(default_factory=list)


class FaultInjector:
    def __init__(self) -> None:
        self.configure(FaultConfig())

    def configure(self, config: FaultConfig) -> None:
        self.config = config
        self._rng = random.Random(config.seed)
        self.triggered = [0] * len(config.rules)

    def pick(self, method: str, path: str) -> FaultRule | None:
        target = f"{method.upper()} {path}"
        for i, rule in enumerate(self.config.rules):
            if not fnmatchcase(target, rule.route):
                continue
            if rule.times is not None and self.triggered[i] >= rule.times:
                continue
            if self._rng.random() < rule.probability:
                self.triggered[i] += 1
                return rule
            return None
        return None

    def snapshot(self) -> dict[str, Any]:
        return {**self.config.model_dump(mode="json"), "triggered": self.triggered}


class ConnectionDropped(Exception):
    """Raised after response headers are sent so the server aborts the connection."""


class FaultMiddleware:
    """Pure ASGI middleware applying HTTP fault rules. ``/admin`` is never faulted."""

    def __init__(self, app: ASGIApp, injector: FaultInjector) -> None:
        self.app = app
        self.injector = injector

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith("/admin"):
            await self.app(scope, receive, send)
            return
        rule = self.injector.pick(scope["method"], scope["path"])
        if rule is None:
            await self.app(scope, receive, send)
            return

        if rule.kind is FaultKind.LATENCY:
            await asyncio.sleep(rule.delay_ms / 1000)
            await self.app(scope, receive, send)
        elif rule.kind is FaultKind.ERROR:
            await _error(rule.status)(scope, receive, send)
        elif rule.kind is FaultKind.RATE_LIMIT:
            response = JSONResponse(
                {"code": ErrorCode.RATE_LIMITED, "message": "injected rate limit"},
                status_code=429,
                headers={"Retry-After": str(rule.retry_after)},
            )
            await response(scope, receive, send)
        elif rule.kind is FaultKind.AMBIGUOUS_ACCEPT:
            await self._ambiguous(rule, scope, receive, send)
        else:  # ws_disconnect rules do not apply to HTTP
            await self.app(scope, receive, send)

    async def _ambiguous(self, rule: FaultRule, scope: Scope, receive: Receive, send: Send) -> None:
        held: list[Message] = []

        async def capture(message: MutableMapping[str, Any]) -> None:
            held.append(dict(message))

        await self.app(scope, receive, capture)  # the request takes effect here

        if rule.mode is AmbiguousMode.ERROR:
            await _error(rule.status)(scope, receive, send)
        elif rule.mode is AmbiguousMode.DROP:
            await send(held[0])  # status line and headers only
            raise ConnectionDropped("injected connection drop after accept")
        else:
            await asyncio.sleep(rule.delay_ms / 1000)
            for message in held:
                await send(message)


def _error(status: int) -> JSONResponse:
    code = ErrorCode.SERVICE_UNAVAILABLE if status == 503 else ErrorCode.INTERNAL_ERROR
    return JSONResponse({"code": code, "message": "injected server error"}, status_code=status)
