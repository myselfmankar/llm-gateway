import asyncio
from typing import Any

import httpx
import pytest

from tests.helpers import CHAT, body, set_behaviour, wait_for_text

FALLBACK = 'gateway_fallbacks_total{model="pair",provider="backup"} 1.0'
OPEN_SECONDS = 0.5


async def requests_seen(provider: httpx.AsyncClient) -> int:
    return (await provider.get("/stats")).json()["requests"]


def breaker_state(value: int) -> str:
    return f'gateway_breaker_state{{provider="mock"}} {value}.0'


async def open_breaker(mock: httpx.AsyncClient, gateway: httpx.AsyncClient) -> None:
    await set_behaviour(mock, error_status=503)
    for _ in range(2):
        assert (await gateway.post(CHAT, json=body("pair"))).status_code == 200
    await wait_for_text(gateway, "/metrics", breaker_state(2))


@pytest.mark.parametrize("stream", [True, False])
async def test_brief_failure_is_retried_on_the_same_provider(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, gateway: httpx.AsyncClient, stream: bool
) -> None:
    await set_behaviour(mock, error_status=503, error_count=1)
    assert (await gateway.post(CHAT, json=body("pair", stream=stream))).status_code == 200
    assert await requests_seen(mock) == 2
    assert await requests_seen(backup) == 0
    await wait_for_text(gateway, "/metrics", 'gateway_retries_total{provider="mock"} 1.0')


@pytest.mark.parametrize(
    "failure", [{"error_status": 429}, {"error_status": 500}, {"drop_after_tokens": 0}]
)
async def test_failing_provider_falls_back_with_a_complete_stream(
    mock: httpx.AsyncClient,
    backup: httpx.AsyncClient,
    gateway: httpx.AsyncClient,
    failure: dict[str, Any],
) -> None:
    await set_behaviour(mock, **failure)
    direct = await backup.post(CHAT, json=body("backup-model", stream=True))
    proxied = await gateway.post(CHAT, json=body("pair", stream=True))
    assert proxied.status_code == 200
    assert proxied.content == direct.content
    assert await requests_seen(mock) == 2
    await wait_for_text(gateway, "/metrics", FALLBACK)


@pytest.mark.parametrize("stream", [True, False])
async def test_unreachable_provider_falls_back(gateway: httpx.AsyncClient, stream: bool) -> None:
    assert (await gateway.post(CHAT, json=body("dead-first", stream=stream))).status_code == 200


async def test_timeout_falls_back_without_a_retry(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, first_token_delay_ms=2000)
    response = await gateway.post(CHAT, json=body("impatient-first", stream=True))
    assert response.status_code == 200
    assert await requests_seen(mock) == 1


async def test_bad_request_is_neither_retried_nor_moved(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, error_status=400)
    assert (await gateway.post(CHAT, json=body("pair"))).status_code == 400
    assert await requests_seen(mock) == 1
    assert await requests_seen(backup) == 0


async def test_last_error_is_returned_when_every_provider_fails(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, error_status=503)
    await set_behaviour(backup, error_status=429)
    assert (await gateway.post(CHAT, json=body("pair"))).status_code == 429


async def test_mid_stream_drop_does_not_fail_over_but_opens_the_breaker(
    mock: httpx.AsyncClient, backup: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, drop_after_tokens=2)
    for _ in range(3):
        response = await gateway.post(CHAT, json=body("pair", stream=True))
        assert "upstream_interrupted" in response.text
    assert await requests_seen(backup) == 0
    await wait_for_text(gateway, "/metrics", breaker_state(2))


async def test_open_breaker_skips_the_provider_then_recovers(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await open_breaker(mock, gateway)
    seen = await requests_seen(mock)
    assert (await gateway.post(CHAT, json=body("pair"))).status_code == 200
    assert await requests_seen(mock) == seen

    await set_behaviour(mock)
    await asyncio.sleep(OPEN_SECONDS)
    data = (await gateway.post(CHAT, json=body("pair"))).json()
    assert data["model"] == "mock-model"
    await wait_for_text(gateway, "/metrics", breaker_state(0))


async def test_probe_abandoned_by_the_client_does_not_block_recovery(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await open_breaker(mock, gateway)
    await set_behaviour(mock, first_token_delay_ms=4000)
    await asyncio.sleep(OPEN_SECONDS)
    with pytest.raises(httpx.ReadTimeout):
        await gateway.post(CHAT, json=body("pair"), timeout=0.3)
    await wait_for_text(mock, "/stats", '"cancelled":1')

    await set_behaviour(mock)
    data = (await gateway.post(CHAT, json=body("pair"))).json()
    assert data["model"] == "mock-model"


async def test_no_provider_available_returns_503(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await open_breaker(mock, gateway)
    response = await gateway.post(CHAT, json=body("chat"))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "no_provider_available"
