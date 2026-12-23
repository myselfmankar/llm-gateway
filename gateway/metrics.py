import time
from collections.abc import Iterable

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from gateway.breaker import CircuitBreaker
from gateway.budget import Budget, Reservation
from gateway.config import GatewayConfig, Target
from gateway.tokens import TokenCounter


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "gateway_requests",
            "Requests by final outcome",
            ["model", "provider", "outcome"],
            registry=self.registry,
        )
        self.tokens = Counter(
            "gateway_tokens",
            "Tokens, reported by the provider or estimated",
            ["model", "provider", "kind", "source"],
            registry=self.registry,
        )
        self.cost = Counter(
            "gateway_cost_usd",
            "Money spent, in dollars",
            ["team", "model", "provider"],
            registry=self.registry,
        )
        self.rejections = Counter(
            "gateway_rejections",
            "Requests refused by a limit before reaching a provider",
            ["team", "reason"],
            registry=self.registry,
        )
        self.settle_failures = Counter(
            "gateway_settle_failures",
            "Finished requests whose cost could not be saved in Redis",
            registry=self.registry,
        )
        self.retries = Counter(
            "gateway_retries",
            "Extra attempts on the same provider",
            ["provider"],
            registry=self.registry,
        )
        self.fallbacks = Counter(
            "gateway_fallbacks",
            "Requests served by a provider that was not the first choice",
            ["model", "provider"],
            registry=self.registry,
        )
        self.provider_failures = Counter(
            "gateway_provider_failures",
            "Failed attempts, including those hidden from the client by a retry or fallback",
            ["provider", "reason"],
            registry=self.registry,
        )
        self.breaker_state = Gauge(
            "gateway_breaker_state",
            "0 closed, 1 half-open, 2 open",
            ["provider"],
            registry=self.registry,
        )
        self.first_token = Histogram(
            "gateway_time_to_first_token_seconds",
            "Time from request to the first streamed event",
            ["model", "provider"],
            buckets=(0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.75, 1, 2, 5, 10, 30, 60),
            registry=self.registry,
        )

    def start_at_zero(self, config: GatewayConfig, teams: Iterable[str]) -> None:
        """Prometheus cannot see an increase from "missing" to 1, only from 0 to 1."""
        for provider in config.providers:
            self.retries.labels(provider)
            for reason in ("status", "connection", "timeout", "interrupted"):
                self.provider_failures.labels(provider, reason)
        for model, targets in config.models.items():
            for target in targets:
                self.requests.labels(model, target.provider, "completed")
            for target in targets[1:]:
                self.fallbacks.labels(model, target.provider)
        for team in teams:
            for reason in ("rate_limit", "budget"):
                self.rejections.labels(team, reason)

    def watch_breakers(self, breakers: dict[str, CircuitBreaker]) -> None:
        for provider, breaker in breakers.items():
            self.breaker_state.labels(provider).set_function(lambda b=breaker: b.state)


class RequestRecord:
    """Collects what one request used; `finish` must run exactly once, however it ends."""

    def __init__(
        self,
        metrics: Metrics,
        team: str,
        model: str,
        counter: TokenCounter,
        budget: Budget,
        reservation: Reservation,
    ) -> None:
        self.counter = counter
        self._metrics = metrics
        self._team = team
        self._labels = {"model": model, "provider": "none"}
        self._budget = budget
        self._reservation = reservation
        self._target: Target | None = None
        self._outcome = "gateway_error"
        self._count_tokens = False
        self._started = time.perf_counter()

    def start_attempt(self, target: Target, is_retry: bool) -> None:
        self._target = target
        self._labels["provider"] = target.provider
        if is_retry:
            self._metrics.retries.labels(target.provider).inc()

    def provider_failed(self, reason: str) -> None:
        self._metrics.provider_failures.labels(self._labels["provider"], reason).inc()

    def fell_back(self) -> None:
        self._metrics.fallbacks.labels(**self._labels).inc()

    def first_event(self) -> None:
        elapsed = time.perf_counter() - self._started
        self._metrics.first_token.labels(**self._labels).observe(elapsed)

    def set_outcome(self, outcome: str, *, count_tokens: bool = True) -> None:
        self._outcome = outcome
        self._count_tokens = count_tokens

    async def finish(self) -> None:
        self._metrics.requests.labels(**self._labels, outcome=self._outcome).inc()
        cost = self._record_usage(self._target) if self._target and self._count_tokens else 0
        if not await self._budget.settle(self._reservation, cost):
            self._metrics.settle_failures.inc()

    def _record_usage(self, target: Target) -> int:
        usage = self.counter.result()
        tokens = self._metrics.tokens
        tokens.labels(**self._labels, kind="prompt", source=usage.source).inc(usage.prompt)
        tokens.labels(**self._labels, kind="completion", source=usage.source).inc(usage.completion)
        cost = target.cost(usage.prompt, usage.completion)
        self._metrics.cost.labels(team=self._team, **self._labels).inc(cost / 1_000_000)
        return cost
