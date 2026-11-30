"""Public and signed trading routes under ``/api/v1``."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from .auth import signed
from .engine import OrderRequest
from .models import OrderType, Side, TimeInForce
from .state import Sandbox, get_sandbox

router = APIRouter(prefix="/api/v1")


class PlaceOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument: str
    side: Side
    type: OrderType
    quantity: Decimal = Field(gt=0)
    price: Decimal | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    client_order_id: str | None = Field(
        None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$"
    )


@router.get("/time")
async def server_time(sandbox: Sandbox = Depends(get_sandbox)) -> dict[str, int]:
    return {"server_time": sandbox.now_ms()}


@router.get("/instruments")
async def instruments(sandbox: Sandbox = Depends(get_sandbox)) -> list[dict[str, Any]]:
    return [
        {**m.instrument.to_dict(), "reference_price": str(m.price)}
        for m in sandbox.engine.markets.values()
    ]


@router.post("/orders")
async def place_order(
    body: PlaceOrderBody,
    response: Response,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    """Book an order. 201 when created, 200 when a known ``client_order_id`` is replayed."""
    order, created = sandbox.engine.place(api_key, OrderRequest(**body.model_dump()))
    response.status_code = 201 if created else 200
    if not created:
        response.headers["X-Idempotent-Replay"] = "true"
    return order.to_dict()


# Declared before /orders/{order_id} so "open" is not parsed as an id.
@router.get("/orders/open")
async def open_orders(
    instrument: str | None = None,
    api_key: str = Depends(signed(weight=3)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> list[dict[str, Any]]:
    return [o.to_dict() for o in sandbox.engine.open_orders(api_key, instrument)]


@router.get("/orders/by-client-id/{client_order_id}")
async def order_by_client_id(
    client_order_id: str,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    return sandbox.engine.get_by_client_id(api_key, client_order_id).to_dict()


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    return sandbox.engine.get(api_key, order_id).to_dict()


@router.delete("/orders/{order_id}")
async def cancel_order(
    order_id: str,
    api_key: str = Depends(signed(weight=1)),
    sandbox: Sandbox = Depends(get_sandbox),
) -> dict[str, Any]:
    return sandbox.engine.cancel(api_key, order_id).to_dict()
