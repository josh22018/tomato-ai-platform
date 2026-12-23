"""Circuit breaker: stop calling a provider that keeps failing, then test it before trusting it again.

No locks are needed: asyncio runs one task at a time, and no method here awaits.
"""

import time
from collections import deque

CLOSED = "CLOSED"  # normal
OPEN = "OPEN"  # failing: all requests skip this provider
HALF_OPEN = "HALF_OPEN"  # cooldown over: one probe request is allowed through


class CircuitBreaker:
    def __init__(self, failure_threshold=5, window_seconds=30, cooldown_seconds=20, clock=time.monotonic):
        self.failure_threshold = failure_threshold
        self.window_seconds = window_seconds
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock  # tests pass a fake clock
        self.state = CLOSED
        self.failure_times: deque[float] = deque()
        self.opened_at = 0.0
        self.probe_in_flight = False

    def allow_request(self) -> bool:
        if self.state == OPEN and self.clock() - self.opened_at >= self.cooldown_seconds:
            self.state = HALF_OPEN
            self.probe_in_flight = False

        if self.state == CLOSED:
            return True
        if self.state == HALF_OPEN and not self.probe_in_flight:
            self.probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        # Ignored while OPEN: it is an old request finishing, not a probe.
        if self.state == HALF_OPEN:
            self.state = CLOSED
            self.failure_times.clear()

    def record_failure(self) -> None:
        now = self.clock()
        if self.state == HALF_OPEN:
            self._open(now)
        elif self.state == CLOSED:
            self.failure_times.append(now)
            while now - self.failure_times[0] > self.window_seconds:
                self.failure_times.popleft()
            if len(self.failure_times) >= self.failure_threshold:
                self._open(now)

    def release_probe(self) -> None:
        """Called after every request, so a cancelled probe cannot block the provider forever."""
        self.probe_in_flight = False

    def _open(self, now: float) -> None:
        self.state = OPEN
        self.opened_at = now
        self.failure_times.clear()
