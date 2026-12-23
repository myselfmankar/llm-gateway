from collections.abc import AsyncIterator

import httpx
import pytest
from redis.asyncio import Redis

from mock_provider.main import create_app as create_mock
from tests.helpers import REDIS_URL, Team, gateway_config, running, running_gateway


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
    async with running_gateway(gateway_config(mock, backup), Team()) as client:
        yield client


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    async with Redis.from_url(REDIS_URL, decode_responses=True) as client:
        yield client
