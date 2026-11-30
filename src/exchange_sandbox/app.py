"""Application factory: builds the FastAPI app around a fresh :class:`Sandbox`."""

import time
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import __version__
from .domain.errors import DomainError
from .interfaces.http import admin, api, stream
from .interfaces.http.auth import HEADER_USED_WEIGHT
from .interfaces.http.errors import DOMAIN_ERRORS, ApiError, ErrorCode, from_domain_error
from .interfaces.http.middleware import FaultMiddleware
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

    async def domain_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, DomainError)
        return await api_error(request, from_domain_error(exc))

    for error_type in DOMAIN_ERRORS:
        app.add_exception_handler(error_type, domain_error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        body = {"code": ErrorCode.VALIDATION_ERROR, "message": details}
        return JSONResponse(body, status_code=400)

    return app
