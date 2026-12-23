import time

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from gateway.breaker import CircuitBreaker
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
            buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
            registry=self.registry,
        )

    def watch_breakers(self, breakers: dict[str, CircuitBreaker]) -> None:
        for provider, breaker in breakers.items():
            self.breaker_state.labels(provider).set_function(lambda b=breaker: b.state)


class RequestRecord:
    """Collects what one request used and writes it to the metrics when it ends."""

    def __init__(self, metrics: Metrics, model: str, counter: TokenCounter) -> None:
        self.counter = counter
        self._metrics = metrics
        self._labels = {"model": model, "provider": "none"}
        self._started = time.perf_counter()

    def start_attempt(self, provider: str, is_retry: bool) -> None:
        self._labels["provider"] = provider
        if is_retry:
            self._metrics.retries.labels(provider).inc()

    def provider_failed(self, reason: str) -> None:
        self._metrics.provider_failures.labels(self._labels["provider"], reason).inc()

    def fell_back(self) -> None:
        self._metrics.fallbacks.labels(**self._labels).inc()

    def first_event(self) -> None:
        elapsed = time.perf_counter() - self._started
        self._metrics.first_token.labels(**self._labels).observe(elapsed)

    def finish(self, outcome: str, *, count_tokens: bool = True) -> None:
        self._metrics.requests.labels(**self._labels, outcome=outcome).inc()
        if not count_tokens:
            return
        usage = self.counter.result()
        tokens = self._metrics.tokens
        tokens.labels(**self._labels, kind="prompt", source=usage.source).inc(usage.prompt)
        tokens.labels(**self._labels, kind="completion", source=usage.source).inc(usage.completion)
