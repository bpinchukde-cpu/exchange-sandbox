"""Public and signed trading routes under ``/api/v1``."""

from typing import Any

from fastapi import APIRouter, Depends, Response

from ...state import Sandbox, get_sandbox
from .auth import signed
from .schemas import PlaceOrderBody, market_to_dict, order_to_dict

router = APIRouter(prefix="/api/v1")


@router.get("/time")
async def server_time(sandbox: Sandbox = Depends(get_sandbox)) -> dict[str, int]:
    return {"server_time": sandbox.now_ms()}


@router.get("/instruments")
async def instruments(sandbox: Sandbox = Depends(get_sandbox)) -> list[dict[str, Any]]:
    return [market_to_dict(m) for m in sandbox.service.markets()]


@router.post("/orders")
async def place_order(
    body: PlaceOrderBody,
    response: Response,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    """Book an order. 201 when created, 200 when a known ``client_order_id`` is replayed."""
    order, created = sandbox.service.place(api_key, body.to_command())
    response.status_code = 201 if created else 200
    if not created:
        response.headers["X-Idempotent-Replay"] = "true"
    return order_to_dict(order)


# Declared before /orders/{order_id} so "open" is not parsed as an id.
@router.get("/orders/open")
async def open_orders(
    instrument: str | None = None,
    api_key: str = Depends(signed(weight=3)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> list[dict[str, Any]]:
    return [order_to_dict(o) for o in sandbox.service.open_orders(api_key, instrument)]


@router.get("/orders/by-client-id/{client_order_id}")
async def order_by_client_id(
    client_order_id: str,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    return order_to_dict(sandbox.service.get_by_client_id(api_key, client_order_id))


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    return order_to_dict(sandbox.service.get(api_key, order_id))


@router.delete("/orders/{order_id}")
async def cancel_order(
    order_id: str,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    return order_to_dict(sandbox.service.cancel(api_key, order_id))
