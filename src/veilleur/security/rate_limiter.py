"""Limitation de débit par domaine : on ne martèle jamais un site."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class DomainRateLimiter:
    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._next_slot: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, domain: str, per_minute: int) -> float:
        """Bloque jusqu'au prochain créneau autorisé ; renvoie le temps attendu (s)."""
        interval = 60.0 / max(per_minute, 1)
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot.get(domain, now))
            self._next_slot[domain] = slot + interval
        delay = slot - now
        if delay > 0:
            self._sleep(delay)
        return delay
