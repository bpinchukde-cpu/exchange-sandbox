"""ASGI middleware that applies the HTTP fault rules of a :class:`FaultInjector`."""

from __future__ import annotations

import asyncio
from collections.abc import MutableMapping
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ...infrastructure.faults import AmbiguousMode, FaultInjector, FaultKind, FaultRule
from .errors import ErrorCode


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
