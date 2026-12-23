import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from gateway.config import GatewayConfig
from gateway.main import create_app as create_gateway
from mock_provider.main import create_app as create_mock


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[str]:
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
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(app) as url:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=5) as client:
            yield client


@pytest.fixture
async def mock() -> AsyncIterator[httpx.AsyncClient]:
    async with running(create_mock()) as client:
        yield client


@pytest.fixture
async def backup() -> AsyncIterator[httpx.AsyncClient]:
    async with running(create_mock()) as client:
        yield client


@pytest.fixture
async def gateway(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient
) -> AsyncIterator[httpx.AsyncClient]:
    mock_url = str(mock.base_url).rstrip("/") + "/v1"
    backup_url = str(backup.base_url).rstrip("/") + "/v1"
    chat = {"provider": "mock", "model": "mock-model"}
    spare = {"provider": "backup", "model": "backup-model"}
    impatient = {"provider": "impatient", "model": "mock-model"}
    dead = {"provider": "dead", "model": "mock-model"}
    config = GatewayConfig.model_validate(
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
    async with running(create_gateway(config)) as client:
        yield client
