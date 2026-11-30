"""API error codes and the mapping from domain errors to HTTP responses.

Every error response body is ``{"code": ..., "message": ...}``.
"""

from __future__ import annotations

from enum import StrEnum

from ...domain.errors import (
    ClientOrderIdConflict,
    DomainError,
    InvalidPrice,
    InvalidQuantity,
    InvalidTimeInForce,
    OrderNotCancelable,
    OrderNotFound,
    UnknownInstrument,
)


class ErrorCode(StrEnum):
    # Authentication and signing
    MISSING_AUTH = "MISSING_AUTH"
    UNKNOWN_API_KEY = "UNKNOWN_API_KEY"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    TIMESTAMP_OUT_OF_WINDOW = "TIMESTAMP_OUT_OF_WINDOW"
    # Request validation
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNKNOWN_INSTRUMENT = "UNKNOWN_INSTRUMENT"
    INVALID_QUANTITY = "INVALID_QUANTITY"
    INVALID_PRICE = "INVALID_PRICE"
    # Order state
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    ORDER_NOT_CANCELABLE = "ORDER_NOT_CANCELABLE"
    CLIENT_ORDER_ID_CONFLICT = "CLIENT_ORDER_ID_CONFLICT"
    # Throttling and injected failures
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"


class ApiError(Exception):
    """An error that maps directly to an HTTP response."""

    def __init__(
        self,
        status: int,
        code: ErrorCode,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}

    def body(self) -> dict[str, str]:
        return {"code": self.code.value, "message": self.message}


# Domain errors a request can legitimately cause. Others (an illegal transition, a
# bad fill) are programming errors and stay unhandled, so they surface as a 500.
DOMAIN_ERRORS: dict[type[DomainError], tuple[int, ErrorCode]] = {
    UnknownInstrument: (400, ErrorCode.UNKNOWN_INSTRUMENT),
    InvalidQuantity: (400, ErrorCode.INVALID_QUANTITY),
    InvalidPrice: (400, ErrorCode.INVALID_PRICE),
    InvalidTimeInForce: (400, ErrorCode.VALIDATION_ERROR),
    OrderNotFound: (404, ErrorCode.ORDER_NOT_FOUND),
    OrderNotCancelable: (409, ErrorCode.ORDER_NOT_CANCELABLE),
    ClientOrderIdConflict: (409, ErrorCode.CLIENT_ORDER_ID_CONFLICT),
}


def from_domain_error(exc: DomainError) -> ApiError:
    """The :class:`ApiError` for an instance of one of the :data:`DOMAIN_ERRORS`."""
    mapped = next(cls for cls in type(exc).__mro__ if cls in DOMAIN_ERRORS)
    status, code = DOMAIN_ERRORS[mapped]
    return ApiError(status, code, str(exc))
