"""``WS /ws/orders``: a per-API-key stream of order updates.

Authentication uses query parameters ``api_key``, ``timestamp`` and
``signature``, signed like a ``GET /ws/orders`` request. After the
``{"type": "subscribed"}`` message every order transition is pushed as
``{"type": "order", "order": {...}}``.
"""

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ...domain.events import OrderUpdated
from ...infrastructure.faults import FaultKind
from ...state import get_sandbox
from .auth import check_signature
from .errors import ApiError
from .schemas import order_message

router = APIRouter()

CLOSE_POLICY_VIOLATION = 1008
CLOSE_SERVICE_RESTART = 1012


@router.websocket("/ws/orders")
async def order_stream(ws: WebSocket) -> None:
    sandbox = get_sandbox(ws)
    params = ws.query_params
    await ws.accept()
    try:
        api_key = check_signature(
            sandbox,
            api_key=params.get("api_key"),
            timestamp=params.get("timestamp"),
            signature=params.get("signature"),
            recv_window=params.get("recv_window"),
            method="GET",
            path=ws.url.path,
            query=params.multi_items(),
        )
    except ApiError as exc:
        await ws.send_json({"type": "error", **exc.body()})
        await ws.close(code=CLOSE_POLICY_VIOLATION, reason=exc.code.value)
        return

    rule = sandbox.faults.pick("WS", ws.url.path)
    limit = rule.after_messages if rule and rule.kind is FaultKind.WS_DISCONNECT else None

    queue = sandbox.events.subscribe(api_key)
    try:
        await ws.send_json({"type": "subscribed"})
        pump = asyncio.create_task(_pump(ws, queue, limit))
        drain = asyncio.create_task(_wait_for_disconnect(ws))
        _, pending = await asyncio.wait({pump, drain}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(pump, drain, return_exceptions=True)
    except WebSocketDisconnect:
        pass
    finally:
        sandbox.events.unsubscribe(api_key, queue)


async def _pump(ws: WebSocket, queue: asyncio.Queue[OrderUpdated], limit: int | None) -> None:
    sent = 0
    try:
        while limit is None or sent < limit:
            await ws.send_json(order_message(await queue.get()))
            sent += 1
        await ws.close(code=CLOSE_SERVICE_RESTART, reason="injected disconnect")
    except WebSocketDisconnect:
        pass


async def _wait_for_disconnect(ws: WebSocket) -> None:
    while (await ws.receive())["type"] != "websocket.disconnect":
        pass
