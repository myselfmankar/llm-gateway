import math
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from gateway.auth import Authenticator
from gateway.breaker import CircuitBreaker
from gateway.budget import Budget, BudgetExceeded
from gateway.config import GatewayConfig, LimitsConfig, Target, TeamsConfig, load_config, load_teams
from gateway.errors import error_response
from gateway.limiter import RateLimiter
from gateway.metrics import Metrics, RequestRecord
from gateway.providers import build_request
from gateway.proxy import forward, respond
from gateway.router import route
from gateway.tokens import TokenCounter, encoding, estimate_prompt

PROVIDERS_PATH = Path("config/providers.yaml")
TEAMS_PATH = Path("config/teams.yaml")


class ChatRequest(BaseModel):
    """Checks only the fields the gateway uses; every other field is passed on untouched."""

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[dict[str, Any]]
    stream: bool | None = None
    stream_options: dict[str, Any] | None = None
    max_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    n: int | None = Field(default=None, ge=1)

    def output_cap(self) -> int | None:
        return max(self.max_tokens or 0, self.max_completion_tokens or 0) or None


def upstream_payload(request: ChatRequest, model: str, default_max_tokens: int) -> dict[str, Any]:
    payload = request.model_dump(exclude_unset=True) | {"model": model}
    if request.output_cap() is None:
        payload["max_tokens"] = default_max_tokens
    if request.stream:
        payload["stream_options"] = {**(request.stream_options or {}), "include_usage": True}
    return payload


def worst_case_cost(request: ChatRequest, targets: list[Target], limits: LimitsConfig) -> int:
    prompt = math.ceil(estimate_prompt(request.model_dump()) * limits.input_safety_margin)
    completion = (request.output_cap() or limits.default_max_tokens) * (request.n or 1)
    return max(target.cost(prompt, completion) for target in targets)


def connect_redis(url: str) -> Redis:
    # No automatic retries: repeating a settlement could charge a team twice.
    return Redis.from_url(
        url,
        socket_connect_timeout=1,
        socket_timeout=1,
        retry=Retry(NoBackoff(), 0),
        max_connections=1000,
    )


def create_app(config: GatewayConfig, teams: TeamsConfig, redis_url: str) -> FastAPI:
    metrics = Metrics()
    settings = config.reliability
    limits = teams.limits
    breakers = {
        name: CircuitBreaker(settings.breaker_failures, settings.breaker_open_seconds)
        for name in config.providers
    }
    metrics.watch_breakers(breakers)
    metrics.start_at_zero(config, teams.teams)
    client = httpx.AsyncClient(limits=httpx.Limits(max_connections=1000))
    redis = connect_redis(redis_url)
    authenticator = Authenticator(teams.teams)
    limiter = RateLimiter(redis)
    budget = Budget(redis, limits.hold_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        encoding()
        async with client, redis:
            yield

    app = FastAPI(title="LLM gateway", lifespan=lifespan)

    @app.exception_handler(RedisError)
    async def redis_unavailable(_: Request, __: RedisError) -> Response:
        return error_response(503, "limits_unavailable", "Limits cannot be checked right now")

    @app.get("/metrics")
    async def get_metrics() -> Response:
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/chat/completions")
    async def chat(http: Request) -> Response:
        team = authenticator.team_for(http.headers.get("authorization", ""))
        if team is None:
            return error_response(401, "invalid_api_key", "Missing or unknown API key")
        try:
            request = ChatRequest.model_validate_json(await http.body())
        except ValidationError as error:
            problems = "; ".join(f"{e['loc']}: {e['msg']}" for e in error.errors())
            return error_response(400, "invalid_request", problems)
        targets = config.models.get(request.model)
        if targets is None:
            return error_response(404, "model_not_found", f"Unknown model {request.model!r}")

        rules = teams.teams[team]
        wait = await limiter.take(team, rules.requests_per_minute, rules.burst)
        if wait:
            metrics.rejections.labels(team, "rate_limit").inc()
            return error_response(429, "rate_limit_exceeded", "Too many requests", wait)
        try:
            amount = worst_case_cost(request, targets, limits)
            reservation = await budget.reserve(team, rules.budgets_usd, amount)
        except BudgetExceeded as error:
            metrics.rejections.labels(team, "budget").inc()
            message = f"This request does not fit in the remaining {error.window} budget"
            return error_response(429, "budget_exceeded", message, error.resets_in)

        counter = TokenCounter(request.messages)
        record = RequestRecord(metrics, team, request.model, counter, budget, reservation)
        wants_usage = bool((request.stream_options or {}).get("include_usage"))

        async def send(target: Target) -> Response:
            payload = upstream_payload(request, target.model, limits.default_max_tokens)
            upstream = build_request(client, config.providers[target.provider], payload)
            breaker = breakers[target.provider]
            return await forward(client, upstream, record, breaker, hide_usage=not wants_usage)

        return await respond(http, route(targets, send, breakers, settings, record), record)

    return app


app = create_app(
    load_config(PROVIDERS_PATH),
    load_teams(TEAMS_PATH),
    os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
)
