import time
from collections.abc import Callable
from enum import IntEnum


class State(IntEnum):
    CLOSED = 0
    HALF_OPEN = 1
    OPEN = 2


class CircuitBreaker:
    """Stops calling a provider after repeated failures, then tests it with one request."""

    def __init__(
        self,
        max_failures: int,
        open_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.state = State.CLOSED
        self._max_failures = max_failures
        self._open_seconds = open_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at = 0.0
        self._probing = False

    def allow(self) -> bool:
        if self.state is State.CLOSED:
            return True
        if self.state is State.OPEN and self._clock() - self._opened_at >= self._open_seconds:
            self.state = State.HALF_OPEN
        if self.state is State.OPEN or self._probing:
            return False
        self._probing = True
        return True

    def record_success(self) -> None:
        if self.state is not State.OPEN:
            self._close()

    def confirm_alive(self) -> None:
        """A first event ends the probe, but only a finished stream clears earlier failures."""
        if self.state is State.HALF_OPEN:
            self._close()

    def record_failure(self) -> None:
        if self.state is State.OPEN:
            return
        self._failures += 1
        if self.state is State.HALF_OPEN or self._failures >= self._max_failures:
            self.state = State.OPEN
            self._opened_at = self._clock()
            self._probing = False

    def release(self) -> None:
        """Free the probe slot when a request ends without showing if the provider works."""
        self._probing = False

    def _close(self) -> None:
        self.state = State.CLOSED
        self._failures = 0
        self._probing = False
