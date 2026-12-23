import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field


class Behaviour(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_token_delay_ms: int = Field(default=0, ge=0)
    token_delay_ms: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=20, ge=1)
    include_usage: bool = True
    error_status: int | None = Field(default=None, ge=400, le=599)
    error_count: int | None = Field(default=None, ge=1)
    drop_after_tokens: int | None = Field(default=None, ge=0)


class StreamOptions(BaseModel):
    include_usage: bool = False


class ChatRequest(BaseModel):
    model: str
    messages: list[dict[str, Any]]
    stream: bool = False
    max_tokens: int | None = Field(default=None, ge=1)
    stream_options: StreamOptions = StreamOptions()


class Stats(BaseModel):
    requests: int = 0
    completed: int = 0
    cancelled: int = 0


class InjectedDrop(Exception):
    """Raised mid-stream so the server closes the connection without finishing the response."""


def planned_output(request: ChatRequest, behaviour: Behaviour) -> tuple[int, str]:
    if request.max_tokens is not None and request.max_tokens < behaviour.completion_tokens:
        return request.max_tokens, "length"
    return behaviour.completion_tokens, "stop"


def usage(request: ChatRequest, completion_tokens: int) -> dict[str, int]:
    prompt_tokens = sum(len(str(m.get("content", "")).split()) for m in request.messages)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def sse_chunk(model: str, choices: list[dict[str, Any]], **extra: Any) -> str:  # noqa: ANN401
    payload = {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": model,
        "choices": choices,
        **extra,
    }
    return f"data: {json.dumps(payload)}\n\n"


async def generate(request: ChatRequest, behaviour: Behaviour) -> AsyncIterator[str]:
    count, finish_reason = planned_output(request, behaviour)
    await asyncio.sleep(behaviour.first_token_delay_ms / 1000)
    for i in range(count):
        if i == behaviour.drop_after_tokens:
            raise InjectedDrop
        if i > 0:
            await asyncio.sleep(behaviour.token_delay_ms / 1000)
        delta = {"content": f"tok{i} "}
        yield sse_chunk(request.model, [{"index": 0, "delta": delta, "finish_reason": None}])
    yield sse_chunk(request.model, [{"index": 0, "delta": {}, "finish_reason": finish_reason}])
    if behaviour.include_usage and request.stream_options.include_usage:
        yield sse_chunk(request.model, [], usage=usage(request, count))
    yield "data: [DONE]\n\n"


async def tracked(chunks: AsyncIterator[str], stats: Stats) -> AsyncIterator[str]:
    try:
        async for chunk in chunks:
            yield chunk
        stats.completed += 1
    except (asyncio.CancelledError, GeneratorExit):
        stats.cancelled += 1
        raise


async def disconnected_within(http: Request, seconds: float) -> bool:
    try:
        async with asyncio.timeout(seconds):
            while (await http.receive())["type"] != "http.disconnect":
                pass
        return True
    except TimeoutError:
        return False


def completion(request: ChatRequest, behaviour: Behaviour) -> dict[str, Any]:
    count, finish_reason = planned_output(request, behaviour)
    message = {"role": "assistant", "content": "".join(f"tok{i} " for i in range(count))}
    response: dict[str, Any] = {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "created": 0,
        "model": request.model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }
    if behaviour.include_usage:
        response["usage"] = usage(request, count)
    return response


def create_app(initial: Behaviour | None = None) -> FastAPI:
    app = FastAPI(title="Mock provider")
    behaviour = initial or Behaviour()
    stats = Stats()
    errors_sent = 0

    @app.put("/behaviour")
    async def set_behaviour(new: Behaviour) -> Behaviour:
        nonlocal behaviour, errors_sent
        behaviour, errors_sent = new, 0
        return behaviour

    @app.get("/stats")
    async def get_stats() -> Stats:
        return stats

    @app.post("/v1/chat/completions", response_model=None)
    async def chat(request: ChatRequest, http: Request) -> Response:
        nonlocal errors_sent
        stats.requests += 1
        errors_left = behaviour.error_count is None or errors_sent < behaviour.error_count
        if behaviour.error_status is not None and errors_left:
            errors_sent += 1
            error = {"message": "Injected failure", "type": "mock_error", "code": "mock_failure"}
            return JSONResponse({"error": error}, status_code=behaviour.error_status)
        if request.stream:
            chunks = tracked(generate(request, behaviour), stats)
            return StreamingResponse(chunks, media_type="text/event-stream")
        response = completion(request, behaviour)
        count, _ = planned_output(request, behaviour)
        delay_ms = behaviour.first_token_delay_ms + behaviour.token_delay_ms * (count - 1)
        if await disconnected_within(http, delay_ms / 1000):
            stats.cancelled += 1
        else:
            stats.completed += 1
        return JSONResponse(response)

    return app


app = create_app(Behaviour.model_validate_json(os.environ.get("MOCK_BEHAVIOUR", "{}")))
