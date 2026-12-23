import asyncio
import random
from collections.abc import Awaitable, Callable

from fastapi.responses import Response

from gateway.breaker import CircuitBreaker
from gateway.config import ReliabilityConfig, Target
from gateway.errors import UpstreamFailure, error_response
from gateway.metrics import RequestRecord


def backoff_seconds(retry: int, base: float) -> float:
    # Random waits stop many clients from retrying at the same moment.
    return random.uniform(0, base * 2 ** (retry - 1))


async def route(
    targets: list[Target],
    send: Callable[[Target], Awaitable[Response]],
    breakers: dict[str, CircuitBreaker],
    settings: ReliabilityConfig,
    record: RequestRecord,
) -> Response:
    """Try each target in order; `send` returns only once the response is safe to start."""
    last_failure: Response | None = None
    for position, target in enumerate(targets):
        breaker = breakers[target.provider]
        for attempt in range(settings.retries + 1):
            if attempt > 0:
                await asyncio.sleep(backoff_seconds(attempt, settings.backoff_seconds))
            if not breaker.allow():
                break
            record.start_attempt(target, is_retry=attempt > 0)
            try:
                response = await send(target)
            except UpstreamFailure as failure:
                breaker.record_failure()
                record.provider_failed(failure.reason)
                last_failure = failure.response
                if not failure.retry_same_provider:
                    break
            except BaseException:
                breaker.release()
                raise
            else:
                if position > 0:
                    record.fell_back()
                return response

    if last_failure is None:
        record.set_outcome("no_provider", count_tokens=False)
        return error_response(503, "no_provider_available", "Every provider is paused; retry soon")
    record.set_outcome("upstream_error", count_tokens=False)
    return last_failure
