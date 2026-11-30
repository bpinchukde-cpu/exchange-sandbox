"""Deterministic, runtime-configurable fault injection.

Rules are matched against ``"<METHOD> <path>"`` with shell-style wildcards
(``"POST /api/v1/orders"``, ``"GET /api/v1/orders/*"``, ``"WS /ws/orders"``).
The first matching rule that still has budget is evaluated; a seeded RNG
decides whether it fires, so a given seed and request sequence always produce
the same faults.

This module holds the rules and the injector. Applying them to HTTP traffic is
the job of :mod:`exchange_sandbox.interfaces.http.middleware`, and to the order
stream that of :mod:`exchange_sandbox.interfaces.http.stream`.
"""

from __future__ import annotations

import random
from enum import StrEnum
from fnmatch import fnmatchcase
from typing import Any

from pydantic import BaseModel, Field


class FaultKind(StrEnum):
    LATENCY = "latency"  # sleep before handling, then respond normally
    ERROR = "error"  # respond with a 5xx without handling
    RATE_LIMIT = "rate_limit"  # respond with 429 + Retry-After without handling
    AMBIGUOUS_ACCEPT = "ambiguous_accept"  # handle (book the order), then fail the response
    WS_DISCONNECT = "ws_disconnect"  # close a stream after N messages


class AmbiguousMode(StrEnum):
    ERROR = "error"  # client gets a 5xx although the request took effect
    DROP = "drop"  # connection is closed mid-response
    TIMEOUT = "timeout"  # response is held for delay_ms (exceed the client's timeout)


class FaultRule(BaseModel):
    route: str = Field(examples=["POST /api/v1/orders"])
    kind: FaultKind
    probability: float = Field(1.0, ge=0.0, le=1.0)
    times: int | None = Field(None, ge=1, description="Max number of triggers; unlimited if null")
    delay_ms: int = Field(0, ge=0)
    status: int = Field(503, ge=500, le=599)
    retry_after: int = Field(1, ge=0)
    mode: AmbiguousMode = AmbiguousMode.ERROR
    after_messages: int = Field(1, ge=0)


class FaultConfig(BaseModel):
    seed: int = 0
    rules: list[FaultRule] = Field(default_factory=list)


class FaultInjector:
    def __init__(self) -> None:
        self.configure(FaultConfig())

    def configure(self, config: FaultConfig) -> None:
        self.config = config
        self._rng = random.Random(config.seed)
        self.triggered = [0] * len(config.rules)

    def pick(self, method: str, path: str) -> FaultRule | None:
        target = f"{method.upper()} {path}"
        for i, rule in enumerate(self.config.rules):
            if not fnmatchcase(target, rule.route):
                continue
            if rule.times is not None and self.triggered[i] >= rule.times:
                continue
            if self._rng.random() < rule.probability:
                self.triggered[i] += 1
                return rule
            return None
        return None

    def snapshot(self) -> dict[str, Any]:
        return {**self.config.model_dump(mode="json"), "triggered": self.triggered}
