"""Application factory."""

import time
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import __version__, admin, api, stream
from .auth import HEADER_USED_WEIGHT
from .errors import ApiError, ErrorCode
from .faults import FaultMiddleware
from .state import Sandbox, Settings


def create_app(settings: Settings | None = None, clock: Callable[[], float] = time.time) -> FastAPI:
    """Build an independent sandbox app. ``clock`` returns seconds since the epoch."""
    sandbox = Sandbox(settings or Settings(), clock)
    app = FastAPI(
        title="exchange-sandbox",
        version=__version__,
        description="Mock trading venue with deterministic fault injection.",
    )
    app.state.sandbox = sandbox
    app.include_router(api.router)
    app.include_router(stream.router)
    app.include_router(admin.router)
    app.add_middleware(FaultMiddleware, injector=sandbox.faults)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        headers = dict(exc.headers)
        used = getattr(request.state, "used_weight", None)
        if used is not None:
            headers.setdefault(HEADER_USED_WEIGHT, str(used))
        return JSONResponse(exc.body(), status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        body = {"code": ErrorCode.VALIDATION_ERROR, "message": details}
        return JSONResponse(body, status_code=400)

    return app
