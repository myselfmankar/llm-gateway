from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, ValidationError

from gateway.breaker import CircuitBreaker
from gateway.config import GatewayConfig, Target, load_config
from gateway.errors import error_response
from gateway.metrics import Metrics, RequestRecord
from gateway.providers import build_request
from gateway.proxy import forward, respond
from gateway.router import route
from gateway.tokens import TokenCounter, encoding

CONFIG_PATH = Path("config/providers.yaml")


class ChatRequest(BaseModel):
    """Checks only the fields the gateway uses; every other field is passed on untouched."""

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[dict[str, Any]]
    stream: bool | None = None
    stream_options: dict[str, Any] | None = None


def upstream_payload(request: ChatRequest, model: str) -> dict[str, Any]:
    payload = request.model_dump(exclude_unset=True) | {"model": model}
    if request.stream:
        payload["stream_options"] = {**(request.stream_options or {}), "include_usage": True}
    return payload


def create_app(config: GatewayConfig) -> FastAPI:
    metrics = Metrics()
    settings = config.reliability
    breakers = {
        name: CircuitBreaker(settings.breaker_failures, settings.breaker_open_seconds)
        for name in config.providers
    }
    metrics.watch_breakers(breakers)
    client = httpx.AsyncClient(limits=httpx.Limits(max_connections=1000))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        encoding()
        async with client:
            yield

    app = FastAPI(title="LLM gateway", lifespan=lifespan)

    @app.get("/metrics")
    async def get_metrics() -> Response:
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/chat/completions")
    async def chat(http: Request) -> Response:
        try:
            request = ChatRequest.model_validate_json(await http.body())
        except ValidationError as error:
            problems = "; ".join(f"{e['loc']}: {e['msg']}" for e in error.errors())
            return error_response(400, "invalid_request", problems)
        targets = config.models.get(request.model)
        if targets is None:
            return error_response(404, "model_not_found", f"Unknown model {request.model!r}")

        record = RequestRecord(metrics, request.model, TokenCounter(request.messages))
        wants_usage = bool((request.stream_options or {}).get("include_usage"))

        async def send(target: Target) -> Response:
            payload = upstream_payload(request, target.model)
            upstream = build_request(client, config.providers[target.provider], payload)
            breaker = breakers[target.provider]
            return await forward(client, upstream, record, breaker, hide_usage=not wants_usage)

        return await respond(http, route(targets, send, breakers, settings, record), record)

    return app


app = create_app(load_config(CONFIG_PATH))
