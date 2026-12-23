import asyncio
import json
from typing import Any

import httpx
import pytest

CHAT = "/v1/chat/completions"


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


def outcome(name: str, model: str = "chat", provider: str = "mock") -> str:
    labels = f'model="{model}",outcome="{name}",provider="{provider}"'
    return f"gateway_requests_total{{{labels}}} 1.0"


def tokens(kind: str, source: str, value: float) -> str:
    labels = f'kind="{kind}",model="chat",provider="mock",source="{source}"'
    return f"gateway_tokens_total{{{labels}}} {value}"


@pytest.mark.parametrize("options", [{}, {"stream_options": {"include_usage": True}}])
async def test_stream_is_byte_identical_to_upstream(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient, options: dict[str, Any]
) -> None:
    direct = await mock.post(CHAT, json=body("mock-model", stream=True, **options))
    proxied = await gateway.post(CHAT, json=body(stream=True, **options))
    assert proxied.status_code == 200
    assert proxied.headers["content-type"].startswith("text/event-stream")
    assert proxied.content == direct.content
    await wait_for_text(gateway, "/metrics", outcome("completed"))
    await wait_for_text(gateway, "/metrics", tokens("completion", "reported", 20.0))
    await wait_for_text(gateway, "/metrics", tokens("prompt", "reported", 3.0))


async def test_plain_response_is_byte_identical_to_upstream(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    direct = await mock.post(CHAT, json=body("mock-model"))
    proxied = await gateway.post(CHAT, json=body())
    assert proxied.content == direct.content
    await wait_for_text(gateway, "/metrics", tokens("completion", "reported", 20.0))


async def test_stream_is_not_buffered(mock: httpx.AsyncClient, gateway: httpx.AsyncClient) -> None:
    await set_behaviour(mock, completion_tokens=20, token_delay_ms=30)
    async with gateway.stream("POST", CHAT, json=body(stream=True)) as response:
        chunks = response.aiter_text()
        assert "tok0" in await anext(chunks)
        assert (await mock.get("/stats")).json()["completed"] == 0
        rest = "".join([chunk async for chunk in chunks])
    assert rest.endswith("data: [DONE]\n\n")
    await wait_for_text(
        gateway, "/metrics", 'gateway_time_to_first_token_seconds_count{model="chat"'
    )


@pytest.mark.parametrize("stream", [True, False])
async def test_missing_usage_is_estimated(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient, stream: bool
) -> None:
    await set_behaviour(mock, include_usage=False)
    assert (await gateway.post(CHAT, json=body(stream=stream))).status_code == 200
    await wait_for_text(gateway, "/metrics", tokens("prompt", "estimated", 3.0))


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("status", [400, 429, 503])
async def test_upstream_error_reaches_client(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient, stream: bool, status: int
) -> None:
    await set_behaviour(mock, error_status=status)
    response = await gateway.post(CHAT, json=body(stream=stream))
    assert response.status_code == status
    assert response.json()["error"]["code"] == "mock_failure"
    await wait_for_text(gateway, "/metrics", outcome("upstream_error"))


@pytest.mark.parametrize("stream", [True, False])
async def test_unreachable_provider_returns_502(gateway: httpx.AsyncClient, stream: bool) -> None:
    response = await gateway.post(CHAT, json=body("dead", stream=stream))
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"
    await wait_for_text(gateway, "/metrics", outcome("upstream_error", "dead", "dead"))


@pytest.mark.parametrize("stream", [True, False])
async def test_slow_provider_returns_504(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient, stream: bool
) -> None:
    await set_behaviour(mock, first_token_delay_ms=2000)
    response = await gateway.post(CHAT, json=body("impatient", stream=stream))
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "upstream_timeout"


async def test_drop_before_first_token_is_a_clean_502(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, drop_after_tokens=0)
    response = await gateway.post(CHAT, json=body(stream=True))
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"


async def test_drop_mid_stream_sends_error_event(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, drop_after_tokens=2, token_delay_ms=10)
    response = await gateway.post(CHAT, json=body(stream=True))
    events = response.text.strip().split("\n\n")
    assert response.status_code == 200
    assert len(events) == 3
    error = json.loads(events[-1].removeprefix("data: "))["error"]
    assert error["code"] == "upstream_interrupted"
    await wait_for_text(gateway, "/metrics", outcome("interrupted"))
    await wait_for_text(gateway, "/metrics", 'source="estimated"')


async def test_disconnect_mid_stream_cancels_upstream(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient
) -> None:
    await set_behaviour(mock, completion_tokens=1000, token_delay_ms=10)
    async with gateway.stream("POST", CHAT, json=body(stream=True)) as response:
        await anext(response.aiter_text())
    await wait_for_text(mock, "/stats", '"cancelled":1')
    await wait_for_text(gateway, "/metrics", outcome("client_disconnected"))


@pytest.mark.parametrize("stream", [True, False])
async def test_disconnect_while_waiting_cancels_upstream(
    mock: httpx.AsyncClient, gateway: httpx.AsyncClient, stream: bool
) -> None:
    await set_behaviour(mock, first_token_delay_ms=4000)
    with pytest.raises(httpx.ReadTimeout):
        await gateway.post(CHAT, json=body(stream=stream), timeout=0.3)
    await wait_for_text(mock, "/stats", '"cancelled":1')
    await wait_for_text(gateway, "/metrics", outcome("client_disconnected"))


@pytest.mark.parametrize(
    ("content", "status", "code"),
    [
        (b"{broken", 400, "invalid_request"),
        (b"[]", 400, "invalid_request"),
        (b'{"model": "chat"}', 400, "invalid_request"),
        (b'{"model": "chat", "messages": [], "stream_options": 1}', 400, "invalid_request"),
        (b'{"model": "nope", "messages": []}', 404, "model_not_found"),
    ],
)
async def test_bad_requests_are_rejected(
    gateway: httpx.AsyncClient, content: bytes, status: int, code: str
) -> None:
    response = await gateway.post(CHAT, content=content)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
