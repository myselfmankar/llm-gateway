import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from gateway.auth import hash_key
from gateway.config import GatewayConfig, TeamsConfig
from gateway.main import create_app as create_gateway

CHAT = "/v1/chat/completions"
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/15")


def body(model: str = "chat", **overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    messages = [{"role": "user", "content": "one two three"}]
    return {"model": model, "messages": messages, **overrides}


async def set_behaviour(mock: httpx.AsyncClient, **behaviour: Any) -> None:  # noqa: ANN401
    (await mock.put("/behaviour", json=behaviour)).raise_for_status()


async def wait_for_text(client: httpx.AsyncClient, path: str, expected: str) -> None:
    text = ""
    try:
        async with asyncio.timeout(2):
            while expected not in text:  # noqa: ASYNC110
                text = (await client.get(path)).text
                await asyncio.sleep(0.02)
    except TimeoutError:
        pytest.fail(f"{expected!r} not found in:\n{text}")


@asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run the app on a real socket: dropped connections cannot be tested in-process."""
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="critical", lifespan="on"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
            raise RuntimeError("server exited before starting")
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=5) as client:
            yield client
    finally:
        server.should_exit = True
        await task


def gateway_config(mock: httpx.AsyncClient, backup: httpx.AsyncClient) -> GatewayConfig:
    mock_url = str(mock.base_url).rstrip("/") + "/v1"
    backup_url = str(backup.base_url).rstrip("/") + "/v1"
    price = {"input_per_million": 1, "output_per_million": 2}
    chat = {"provider": "mock", "model": "mock-model", **price}
    spare = {
        "provider": "backup",
        "model": "backup-model",
        "input_per_million": 10,
        "output_per_million": 20,
    }
    impatient = {"provider": "impatient", "model": "mock-model"}
    dead = {"provider": "dead", "model": "mock-model"}
    return GatewayConfig.model_validate(
        {
            "providers": {
                "mock": {"base_url": mock_url},
                "backup": {"base_url": backup_url},
                "impatient": {"base_url": mock_url, "timeout_seconds": 0.2},
                "dead": {"base_url": "http://127.0.0.1:1/v1"},
            },
            "models": {
                "chat": [chat],
                "pair": [chat, spare],
                "impatient": [impatient],
                "impatient-first": [impatient, spare],
                "dead": [dead],
                "dead-first": [dead, spare],
            },
            "reliability": {
                "retries": 1,
                "backoff_seconds": 0.01,
                "breaker_failures": 3,
                "breaker_open_seconds": 0.5,
            },
        }
    )


class Team:
    """A team with its own name and key, so tests sharing one Redis cannot affect each other."""

    def __init__(self, limits: dict[str, Any] | None = None, **settings: Any) -> None:  # noqa: ANN401
        self.name = f"team-{uuid4().hex}"
        self.key = uuid4().hex
        team = {"requests_per_minute": 6000, "burst": 1000, **settings}
        self.config = TeamsConfig.model_validate(
            {
                "teams": {self.name: {"key_sha256": hash_key(self.key), **team}},
                "limits": limits or {},
            }
        )


@asynccontextmanager
async def running_gateway(
    config: GatewayConfig, team: Team, redis_url: str = REDIS_URL
) -> AsyncIterator[httpx.AsyncClient]:
    async with running(create_gateway(config, team.config, redis_url)) as client:
        client.headers["Authorization"] = f"Bearer {team.key}"
        yield client
