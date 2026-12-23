import asyncio
from collections import Counter
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from redis.asyncio import Redis

from gateway.config import TeamsConfig
from gateway.limiter import RateLimiter
from tests.helpers import (
    CHAT,
    Team,
    body,
    gateway_config,
    running_gateway,
    set_behaviour,
    wait_for_text,
)


def cost(value: str, team: Team, provider: str = "mock", model: str = "chat") -> str:
    labels = f'model="{model}",provider="{provider}",team="{team.name}"'
    return f"gateway_cost_usd_total{{{labels}}} {value}"


async def spent(redis: Redis, team: Team) -> int:
    keys = [key async for key in redis.scan_iter(f"budget:{team.name}:monthly:*")]
    return int(await redis.hget(keys[0], "spent") or 0)


async def holds(redis: Redis, team: Team) -> int:
    keys = [key async for key in redis.scan_iter(f"budget:{team.name}:monthly:*")]
    return len([f for f in await redis.hkeys(keys[0]) if f != "spent"])


async def wait_until_settled(redis: Redis, team: Team) -> None:
    async with asyncio.timeout(2):
        while await holds(redis, team):  # noqa: ASYNC110
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("header", ["", "Bearer wrong", "Basic abc", "Bearer"])
async def test_bad_key_is_rejected_before_any_provider(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient, header: str
) -> None:
    response = await gateway.post(CHAT, json=body(), headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert (await mock.get("/stats")).json()["requests"] == 0


def test_two_teams_cannot_share_a_key() -> None:
    team = {"key_sha256": "a" * 64, "requests_per_minute": 1, "burst": 1}
    with pytest.raises(ValidationError, match="same key"):
        TeamsConfig.model_validate({"teams": {"a": team, "b": team}})


async def test_burst_is_allowed_then_limited(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient
) -> None:
    team = Team(requests_per_minute=6, burst=3)
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        responses = await asyncio.gather(*(gateway.post(CHAT, json=body()) for _ in range(10)))
        assert Counter(r.status_code for r in responses) == {200: 3, 429: 7}
        limited = next(r for r in responses if r.status_code == 429)
        assert limited.json()["error"]["code"] == "rate_limit_exceeded"
        assert 1 <= int(limited.headers["retry-after"]) <= 10
        rejected = f'gateway_rejections_total{{reason="rate_limit",team="{team.name}"}} 7.0'
        await wait_for_text(gateway, "/metrics", rejected)


async def test_bucket_refills(redis: Redis) -> None:
    team = Team()
    limiter = RateLimiter(redis)
    assert await limiter.take(team.name, per_minute=600, burst=1) == 0
    assert await limiter.take(team.name, per_minute=600, burst=1) > 0
    await asyncio.sleep(0.12)
    assert await limiter.take(team.name, per_minute=600, burst=1) == 0


async def test_parallel_requests_through_two_gateways_never_overspend(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, redis: Redis
) -> None:
    await set_behaviour(mock, first_token_delay_ms=1000)
    team = Team(budgets_usd={"monthly": 0.01})
    config = gateway_config(mock, backup)
    async with running_gateway(config, team) as one, running_gateway(config, team) as two:
        request = body(max_tokens=1000)
        responses = await asyncio.gather(
            *(client.post(CHAT, json=request) for client in [one, two] * 15)
        )
    assert Counter(r.status_code for r in responses) == {200: 4, 429: 26}
    rejected = next(r for r in responses if r.status_code == 429)
    assert rejected.json()["error"]["code"] == "budget_exceeded"
    assert int(rejected.headers["retry-after"]) > 0
    assert await holds(redis, team) == 0
    assert await spent(redis, team) == 4 * (3 * 1 + 20 * 2)


@pytest.mark.parametrize("stream", [True, False])
async def test_actual_cost_replaces_the_reservation(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, redis: Redis, stream: bool
) -> None:
    team = Team(budgets_usd={"monthly": 1})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        await gateway.post(CHAT, json=body(stream=stream))
        await wait_until_settled(redis, team)
        assert await spent(redis, team) == 43
        await wait_for_text(gateway, "/metrics", cost("4.3e-05", team))


async def test_fallback_is_charged_at_the_price_of_the_provider_that_served(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, redis: Redis
) -> None:
    await set_behaviour(mock, error_status=503)
    team = Team(budgets_usd={"monthly": 1})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        await gateway.post(CHAT, json=body("pair"))
    assert await spent(redis, team) == 430


async def test_reservation_uses_the_most_expensive_fallback(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient
) -> None:
    team = Team(budgets_usd={"monthly": 0.01})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        assert (await gateway.post(CHAT, json=body("chat", max_tokens=1000))).status_code == 200
        assert (await gateway.post(CHAT, json=body("pair", max_tokens=1000))).status_code == 429


@pytest.mark.parametrize(
    ("behaviour", "options", "expected"),
    [
        ({"error_status": 503}, {}, 0),
        ({"error_status": 400}, {}, 0),
        ({"drop_after_tokens": 0}, {"stream": True}, 0),
        ({"drop_after_tokens": 5}, {"stream": True}, None),
    ],
)
async def test_failed_requests_release_their_hold(
    mock: httpx.AsyncClient,
    backup: httpx.AsyncClient,
    redis: Redis,
    behaviour: dict[str, Any],
    options: dict[str, Any],
    expected: int | None,
) -> None:
    await set_behaviour(mock, **behaviour)
    team = Team(budgets_usd={"monthly": 1})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        await gateway.post(CHAT, json=body(**options))
        await wait_until_settled(redis, team)
    total = await spent(redis, team)
    assert total == expected if expected is not None else 0 < total < 100


@pytest.mark.parametrize("delay", ["first_token_delay_ms", "token_delay_ms"])
async def test_disconnect_releases_the_hold_and_charges_for_what_was_used(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, redis: Redis, delay: str
) -> None:
    await set_behaviour(mock, completion_tokens=100, **{delay: 300})
    team = Team(budgets_usd={"monthly": 1})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        with pytest.raises(httpx.ReadTimeout):
            await gateway.post(CHAT, json=body(stream=True), timeout=0.2)
        await wait_until_settled(redis, team)
    assert 0 < await spent(redis, team) < 100


async def test_default_output_cap_is_enforced(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient
) -> None:
    team = Team(limits={"default_max_tokens": 5})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        capped = (await gateway.post(CHAT, json=body())).json()
        chosen = (await gateway.post(CHAT, json=body(max_tokens=9))).json()
    assert capped["usage"]["completion_tokens"] == 5
    assert chosen["usage"]["completion_tokens"] == 9


@pytest.mark.parametrize("options", [{"n": 10}, {"max_completion_tokens": 10_000}])
async def test_every_way_of_asking_for_more_output_is_reserved(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, options: dict[str, Any]
) -> None:
    team = Team(budgets_usd={"monthly": 0.01})
    async with running_gateway(gateway_config(mock, backup), team) as gateway:
        response = await gateway.post(CHAT, json=body(max_tokens=1000, **options))
    assert response.status_code == 429


async def test_redis_down_returns_503_without_calling_a_provider(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient
) -> None:
    config = gateway_config(mock, backup)
    async with running_gateway(config, Team(), "redis://127.0.0.1:1") as gateway:
        response = await gateway.post(CHAT, json=body())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "limits_unavailable"
    assert (await mock.get("/stats")).json()["requests"] == 0


async def test_counters_exist_before_the_first_event(gateway: httpx.AsyncClient) -> None:
    metrics = (await gateway.get("/metrics")).text
    assert 'gateway_retries_total{provider="mock"} 0.0' in metrics
    assert 'gateway_fallbacks_total{model="pair",provider="backup"} 0.0' in metrics
