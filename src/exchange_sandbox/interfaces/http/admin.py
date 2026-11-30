"""Unauthenticated admin routes for steering the sandbox from tests.

These exist to make the venue controllable; never expose the sandbox publicly.
"""

from typing import Any

from fastapi import APIRouter, Depends

from ...infrastructure.faults import FaultConfig
from ...state import Sandbox, get_sandbox
from .schemas import PriceBody, order_to_dict

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/faults")
async def set_faults(
    config: FaultConfig, sandbox: Sandbox = Depends(get_sandbox)
) -> dict[str, Any]:
    """Replace the fault configuration and reseed the RNG."""
    sandbox.faults.configure(config)
    return sandbox.faults.snapshot()


@router.get("/faults")
async def get_faults(sandbox: Sandbox = Depends(get_sandbox)) -> dict[str, Any]:
    return sandbox.faults.snapshot()


@router.post("/price")
async def set_price(body: PriceBody, sandbox: Sandbox = Depends(get_sandbox)) -> dict[str, str]:
    """Set the reference price; resting limit orders that cross it are filled."""
    sandbox.service.set_reference_price(body.instrument, body.price, body.liquidity)
    return {"instrument": body.instrument, "reference_price": str(body.price)}


@router.post("/reset")
async def reset(sandbox: Sandbox = Depends(get_sandbox)) -> dict[str, str]:
    """Clear orders, faults and rate-limit counters; restore default prices."""
    sandbox.reset()
    return {"status": "ok"}


@router.get("/orders")
async def all_orders(sandbox: Sandbox = Depends(get_sandbox)) -> list[dict[str, Any]]:
    """Every order across all API keys, for asserting on venue-side state."""
    return [{**order_to_dict(o), "owner": o.owner} for o in sandbox.service.all_orders()]
