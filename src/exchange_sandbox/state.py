"""Server settings and the per-app state container.

Together with :mod:`exchange_sandbox.app` this is the composition root: the only
place that picks concrete adapters and wires them into the application service.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from starlette.requests import HTTPConnection

from .application.services import OrderService
from .infrastructure.event_bus import QueueEventBus
from .infrastructure.faults import FaultConfig, FaultInjector
from .infrastructure.memory import InMemoryMarketRepository, InMemoryOrderRepository
from .infrastructure.ratelimit import FixedWindowLimiter


@dataclass
class Settings:
    api_keys: dict[str, str] = field(default_factory=lambda: {"demo-key": "demo-secret"})
    recv_window_ms: int = 5_000
    max_recv_window_ms: int = 60_000
    rate_limit: int = 50  # weight per window per API key
    rate_window_s: float = 10.0


class Sandbox:
    """Everything one server instance owns. Tests can create several side by side."""

    def __init__(self, settings: Settings, clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.clock = clock
        self.events = QueueEventBus()
        self.service = OrderService(
            orders=InMemoryOrderRepository(),
            markets=InMemoryMarketRepository(),
            publisher=self.events,
            clock=self.now_ms,
        )
        self.faults = FaultInjector()
        self.limiter = FixedWindowLimiter(settings.rate_limit, settings.rate_window_s, clock)

    def now_ms(self) -> int:
        return int(self.clock() * 1000)

    def reset(self) -> None:
        self.service.reset()
        self.faults.configure(FaultConfig())
        self.limiter.reset()


def get_sandbox(conn: HTTPConnection) -> Sandbox:
    """FastAPI dependency (HTTP and WebSocket) returning the app's :class:`Sandbox`."""
    sandbox: Sandbox = conn.app.state.sandbox
    return sandbox
