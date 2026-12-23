from gateway.breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker


class FakeClock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def open_breaker() -> tuple[CircuitBreaker, FakeClock]:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, window_seconds=30, cooldown_seconds=20, clock=clock)
    for _ in range(3):
        breaker.record_failure()
    return breaker, clock


def test_opens_after_threshold_failures():
    breaker, _ = open_breaker()
    assert breaker.state == OPEN
    assert not breaker.allow_request()


def test_failures_outside_the_window_do_not_count():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, window_seconds=30, clock=clock)
    for _ in range(5):
        breaker.record_failure()
        clock.now += 20
    assert breaker.state == CLOSED


def test_half_open_allows_exactly_one_probe():
    breaker, clock = open_breaker()
    clock.now += 20
    assert breaker.allow_request()
    assert breaker.state == HALF_OPEN
    assert not breaker.allow_request()


def test_probe_success_closes():
    breaker, clock = open_breaker()
    clock.now += 20
    breaker.allow_request()
    breaker.record_success()
    assert breaker.state == CLOSED


def test_probe_failure_opens_for_a_full_cooldown():
    breaker, clock = open_breaker()
    clock.now += 20
    breaker.allow_request()
    breaker.record_failure()
    clock.now += 19
    assert not breaker.allow_request()
    clock.now += 1
    assert breaker.allow_request()


def test_cancelled_probe_frees_the_slot():
    breaker, clock = open_breaker()
    clock.now += 20
    breaker.allow_request()
    breaker.release_probe()
    assert breaker.allow_request()
