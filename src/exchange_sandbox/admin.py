"""Unauthenticated admin routes for steering the sandbox from tests.

These exist to make the venue controllable; never expose the sandbox publicly.
"""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .faults import FaultConfig
from .state import Sandbox, get_sandbox

router = APIRouter(prefix="/admin", tags=["admin"])


class PriceBody(BaseModel):
    instrument: str
    price: Decimal = Field(gt=0)
    liquidity: Decimal | None = Field(
        None, gt=0, description="Max quantity one order can fill per matching pass"
    )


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
    sandbox.engine.set_price(body.instrument, body.price, body.liquidity)
    return {"instrument": body.instrument, "reference_price": str(body.price)}


@router.post("/reset")
async def reset(sandbox: Sandbox = Depends(get_sandbox)) -> dict[str, str]:
    """Clear orders, faults and rate-limit counters; restore default prices."""
    sandbox.reset()
    return {"status": "ok"}


@router.get("/orders")
async def all_orders(sandbox: Sandbox = Depends(get_sandbox)) -> list[dict[str, Any]]:
    """Every order across all API keys, for asserting on venue-side state."""
    return [{**o.to_dict(), "owner": o.owner} for o in sandbox.engine.all_orders()]
