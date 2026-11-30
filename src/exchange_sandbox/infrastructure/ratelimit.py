"""Weight-based fixed-window rate limiting per API key."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    used: int
    retry_after: int = 0  # whole seconds until the window resets, when not allowed


class FixedWindowLimiter:
    """Each key may spend ``limit`` weight per ``window_s`` seconds.

    Windows are aligned to the clock (like most venues), so a client can
    predict when its budget resets. Rejected requests do not consume weight.
    """

    def __init__(self, limit: int, window_s: float, clock: Callable[[], float]) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._windows: dict[str, tuple[int, int]] = {}  # key -> (window index, used)

    def consume(self, key: str, weight: int) -> RateDecision:
        now = self._clock()
        index = int(now // self.window_s)
        current, used = self._windows.get(key, (index, 0))
        if current != index:
            used = 0
        if used + weight > self.limit:
            reset_at = (index + 1) * self.window_s
            return RateDecision(False, used, max(1, math.ceil(reset_at - now)))
        used += weight
        self._windows[key] = (index, used)
        return RateDecision(True, used)

    def reset(self) -> None:
        self._windows.clear()
