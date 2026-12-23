from gateway.breaker import CLOSED, HALF_OPEN, OPEN, Admission, CircuitBreaker

NORMAL, PROBE, REJECTED = Admission.NORMAL, Admission.PROBE, Admission.REJECTED


class FakeClock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def open_breaker() -> tuple[CircuitBreaker, FakeClock]:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, window_seconds=30, cooldown_seconds=20, clock=clock)
    for _ in range(3):
        breaker.record_failure(NORMAL)
    return breaker, clock


def test_opens_after_threshold_failures():
    breaker, _ = open_breaker()
    assert breaker.state == OPEN
    assert breaker.admit() == REJECTED


def test_failures_outside_the_window_do_not_count():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, window_seconds=30, clock=clock)
    for _ in range(5):
        breaker.record_failure(NORMAL)
        clock.now += 20
    assert breaker.state == CLOSED


def test_half_open_allows_exactly_one_probe():
    breaker, clock = open_breaker()
    clock.now += 20
    assert breaker.admit() == PROBE
    assert breaker.state == HALF_OPEN
    assert breaker.admit() == REJECTED


def test_probe_success_closes():
    breaker, clock = open_breaker()
    clock.now += 20
    breaker.record_success(breaker.admit())
    assert breaker.state == CLOSED


def test_probe_failure_opens_for_a_full_cooldown():
    breaker, clock = open_breaker()
    clock.now += 20
    probe = breaker.admit()
    breaker.record_failure(probe)
    breaker.release(probe)
    clock.now += 19
    assert breaker.admit() == REJECTED
    clock.now += 1
    assert breaker.admit() == PROBE


def test_cancelled_probe_frees_the_slot():
    breaker, clock = open_breaker()
    clock.now += 20
    breaker.release(breaker.admit())
    assert breaker.admit() == PROBE


def test_an_old_request_finishing_late_does_not_affect_the_probe():
    breaker, clock = open_breaker()
    clock.now += 20
    assert breaker.admit() == PROBE

    breaker.record_success(NORMAL)
    breaker.record_failure(NORMAL)
    breaker.release(NORMAL)
    assert breaker.state == HALF_OPEN
    assert breaker.admit() == REJECTED  # the real probe is still running
