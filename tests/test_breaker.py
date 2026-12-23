from gateway.breaker import CircuitBreaker, State


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def opened(clock: Clock) -> CircuitBreaker:
    breaker = CircuitBreaker(max_failures=2, open_seconds=30, clock=clock)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state is State.OPEN
    return breaker


def test_opens_only_after_consecutive_failures() -> None:
    breaker = CircuitBreaker(max_failures=2, open_seconds=30)
    breaker.record_failure()
    breaker.record_success()
    breaker.record_failure()
    assert breaker.state is State.CLOSED
    breaker.record_failure()
    assert breaker.state is State.OPEN
    assert not breaker.allow()


def test_lets_one_probe_through_after_the_wait() -> None:
    clock = Clock()
    breaker = opened(clock)
    clock.now = 29.9
    assert not breaker.allow()
    clock.now = 30
    assert breaker.allow()
    assert breaker.state is State.HALF_OPEN
    assert not breaker.allow()


def test_successful_probe_closes() -> None:
    clock = Clock()
    breaker = opened(clock)
    clock.now = 30
    breaker.allow()
    breaker.confirm_alive()
    assert breaker.state is State.CLOSED
    assert breaker.allow()


def test_failed_probe_opens_for_another_full_wait() -> None:
    clock = Clock()
    breaker = opened(clock)
    clock.now = 30
    breaker.allow()
    breaker.record_failure()
    clock.now = 59
    assert not breaker.allow()
    clock.now = 60
    assert breaker.allow()


def test_abandoned_probe_frees_the_slot() -> None:
    clock = Clock()
    breaker = opened(clock)
    clock.now = 30
    breaker.allow()
    breaker.release()
    assert breaker.allow()


def test_late_failures_do_not_extend_the_wait() -> None:
    clock = Clock()
    breaker = opened(clock)
    clock.now = 20
    breaker.record_failure()
    clock.now = 30
    assert breaker.allow()


def test_first_event_does_not_reset_failures_while_closed() -> None:
    breaker = CircuitBreaker(max_failures=2, open_seconds=30)
    for _ in range(2):
        breaker.confirm_alive()
        breaker.record_failure()
    assert breaker.state is State.OPEN
