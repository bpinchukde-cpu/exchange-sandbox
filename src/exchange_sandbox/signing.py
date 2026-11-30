"""HMAC-SHA256 request signing, shared by the server and the client.

The signature covers a canonical string of five newline-separated parts::

    <timestamp_ms>
    <HTTP method, upper case>
    <path>
    <query parameters sorted by key, URL-encoded, excluding "signature">
    <raw request body, empty for GET/DELETE>

Sorting the query makes the signature independent of parameter order, and
signing the raw body bytes means the server never re-serialises JSON.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from urllib.parse import urlencode

HEADER_API_KEY = "X-API-KEY"
HEADER_TIMESTAMP = "X-TIMESTAMP"
HEADER_SIGNATURE = "X-SIGNATURE"
HEADER_RECV_WINDOW = "X-RECV-WINDOW"


def canonical_string(
    timestamp: int | str,
    method: str,
    path: str,
    query: Iterable[tuple[str, str]] = (),
    body: bytes = b"",
) -> bytes:
    pairs = sorted((k, v) for k, v in query if k != "signature")
    parts = [str(timestamp), method.upper(), path, urlencode(pairs)]
    return "\n".join(parts).encode() + b"\n" + body


def sign(
    secret: str,
    timestamp: int | str,
    method: str,
    path: str,
    query: Iterable[tuple[str, str]] = (),
    body: bytes = b"",
) -> str:
    message = canonical_string(timestamp, method, path, query, body)
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(
    secret: str,
    signature: str,
    timestamp: int | str,
    method: str,
    path: str,
    query: Iterable[tuple[str, str]] = (),
    body: bytes = b"",
) -> bool:
    expected = sign(secret, timestamp, method, path, query, body)
    return hmac.compare_digest(expected, signature.lower())
