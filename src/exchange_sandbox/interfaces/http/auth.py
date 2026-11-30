"""Signature verification and rate limiting as FastAPI dependencies."""

from collections.abc import Awaitable, Callable, Iterable

from fastapi import Depends, Request, Response

from ... import signing
from ...state import Sandbox, get_sandbox
from .errors import ApiError, ErrorCode

HEADER_USED_WEIGHT = "X-Used-Weight"


def check_signature(
    sandbox: Sandbox,
    *,
    api_key: str | None,
    timestamp: str | None,
    signature: str | None,
    recv_window: str | None,
    method: str,
    path: str,
    query: Iterable[tuple[str, str]],
    body: bytes = b"",
) -> str:
    """Validate credentials, timestamp window and signature. Returns the API key."""
    if not api_key or not timestamp or not signature:
        raise ApiError(401, ErrorCode.MISSING_AUTH, "api key, timestamp and signature are required")
    secret = sandbox.settings.api_keys.get(api_key)
    if secret is None:
        raise ApiError(401, ErrorCode.UNKNOWN_API_KEY, "unknown api key")
    try:
        ts = int(timestamp)
        window = int(recv_window) if recv_window else sandbox.settings.recv_window_ms
    except ValueError:
        raise ApiError(
            400, ErrorCode.VALIDATION_ERROR, "timestamp and recv window must be integers (ms)"
        ) from None
    window = max(0, min(window, sandbox.settings.max_recv_window_ms))
    now = sandbox.now_ms()
    if ts - now > 1_000 or now - ts > window:
        raise ApiError(
            401,
            ErrorCode.TIMESTAMP_OUT_OF_WINDOW,
            f"timestamp {ts} outside receive window ({window} ms) of server time {now}",
        )
    if not signing.verify(secret, signature, timestamp, method, path, query, body):
        raise ApiError(401, ErrorCode.INVALID_SIGNATURE, "signature does not match")
    return api_key


async def authenticate(request: Request, sandbox: Sandbox = Depends(get_sandbox)) -> str:
    headers = request.headers
    return check_signature(
        sandbox,
        api_key=headers.get(signing.HEADER_API_KEY),
        timestamp=headers.get(signing.HEADER_TIMESTAMP),
        signature=headers.get(signing.HEADER_SIGNATURE),
        recv_window=headers.get(signing.HEADER_RECV_WINDOW),
        method=request.method,
        path=request.url.path,
        query=request.query_params.multi_items(),
        body=await request.body(),
    )


def signed(weight: int) -> Callable[..., Awaitable[str]]:
    """Dependency factory: authenticate, then charge ``weight`` to the key's budget."""

    async def dependency(
        request: Request,
        response: Response,
        api_key: str = Depends(authenticate),
        sandbox: Sandbox = Depends(get_sandbox),
    ) -> str:
        decision = sandbox.limiter.consume(api_key, weight)
        if not decision.allowed:
            raise ApiError(
                429,
                ErrorCode.RATE_LIMITED,
                f"weight limit {sandbox.limiter.limit} per {sandbox.limiter.window_s:g}s exceeded",
                headers={
                    "Retry-After": str(decision.retry_after),
                    HEADER_USED_WEIGHT: str(decision.used),
                },
            )
        # Kept on request.state too, so error responses can report it (see app.py).
        request.state.used_weight = decision.used
        response.headers[HEADER_USED_WEIGHT] = str(decision.used)
        return api_key

    return dependency
