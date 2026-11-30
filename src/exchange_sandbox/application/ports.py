"""Ports the application needs from the outside world."""

from __future__ import annotations

from typing import Protocol

from ..domain.events import OrderUpdated


class EventPublisher(Protocol):
    def publish(self, event: OrderUpdated) -> None:
        """Deliver ``event`` without blocking. Called once per event, in order."""


class Clock(Protocol):
    def __call__(self) -> int:
        """Current time in milliseconds since the epoch."""
