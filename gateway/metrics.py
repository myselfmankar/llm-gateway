import time

from prometheus_client import CollectorRegistry, Counter, Histogram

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
        self.first_token = Histogram(
            "gateway_time_to_first_token_seconds",
            "Time from request to the first streamed event",
            ["model", "provider"],
            buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
            registry=self.registry,
        )


class RequestRecord:
    """Collects what one request used and writes it to the metrics when it ends."""

    def __init__(self, metrics: Metrics, model: str, provider: str, counter: TokenCounter) -> None:
        self.counter = counter
        self._metrics = metrics
        self._labels = {"model": model, "provider": provider}
        self._started = time.perf_counter()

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
