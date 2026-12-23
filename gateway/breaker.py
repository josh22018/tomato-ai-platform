"""Circuit breaker: stop calling a provider that keeps failing, then test it before trusting it again.

No locks are needed: asyncio runs one task at a time, and no method here awaits.
"""

import time
from collections import deque
from enum import Enum

CLOSED = "CLOSED"  # normal
OPEN = "OPEN"  # failing: all requests skip this provider
HALF_OPEN = "HALF_OPEN"  # cooldown over: one probe request is allowed through


class Admission(Enum):
    NORMAL = "normal"
    PROBE = "probe"  # the one request that tests a provider after its cooldown
    REJECTED = "rejected"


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

    def admit(self) -> Admission:
        """Ask before every call. Pass the answer back to the methods below when the call ends."""
        if self.state == OPEN and self.clock() - self.opened_at >= self.cooldown_seconds:
            self.state = HALF_OPEN

        if self.state == CLOSED:
            return Admission.NORMAL
        if self.state == HALF_OPEN and not self.probe_in_flight:
            self.probe_in_flight = True
            return Admission.PROBE
        return Admission.REJECTED

    def record_success(self, admission: Admission) -> None:
        # Only the probe can close the breaker. Any other success is an old request finishing late.
        if admission == Admission.PROBE:
            self.state = CLOSED
            self.failure_times.clear()

    def record_failure(self, admission: Admission) -> None:
        now = self.clock()
        if admission == Admission.PROBE:
            self._open(now)
        elif self.state == CLOSED:
            self.failure_times.append(now)
            while now - self.failure_times[0] > self.window_seconds:
                self.failure_times.popleft()
            if len(self.failure_times) >= self.failure_threshold:
                self._open(now)

    def release(self, admission: Admission) -> None:
        """Called after every call, even a cancelled one, so a lost probe cannot block the provider."""
        if admission == Admission.PROBE:
            self.probe_in_flight = False

    def _open(self, now: float) -> None:
        self.state = OPEN
        self.opened_at = now
        self.failure_times.clear()
