import asyncio
import json
import time
from typing import Any

import httpx
import pytest

CHAT = "/v1/chat/completions"


def body(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    return {
        "model": "mock-model",
        "messages": [{"role": "user", "content": "one two three"}],
        **overrides,
    }


def parse_events(text: str) -> list[dict[str, Any]]:
    lines = [line.removeprefix("data: ") for line in text.split("\n\n") if line]
    assert lines[-1] == "[DONE]"
    return [json.loads(line) for line in lines[:-1]]


async def set_behaviour(mock: httpx.AsyncClient, **behaviour: Any) -> None:  # noqa: ANN401
    (await mock.put("/behaviour", json=behaviour)).raise_for_status()


async def test_plain_response_has_content_and_usage(mock: httpx.AsyncClient) -> None:
    await set_behaviour(mock, completion_tokens=4)
    data = (await mock.post(CHAT, json=body())).json()
    assert data["object"] == "chat.completion"
    assert data["choices"][0]["message"]["content"] == "tok0 tok1 tok2 tok3 "
    assert data["usage"] == {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}


async def test_plain_response_can_omit_usage(mock: httpx.AsyncClient) -> None:
    await set_behaviour(mock, include_usage=False)
    assert "usage" not in (await mock.post(CHAT, json=body())).json()


async def test_stream_sends_tokens_then_finish_reason_and_done(mock: httpx.AsyncClient) -> None:
    await set_behaviour(mock, completion_tokens=3)
    response = await mock.post(CHAT, json=body(stream=True))
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_events(response.text)
    content = "".join(e["choices"][0]["delta"].get("content", "") for e in events)
    assert content == "tok0 tok1 tok2 "
    assert events[-1]["choices"][0]["finish_reason"] == "stop"


@pytest.mark.parametrize(
    ("requested", "supported", "expected"),
    [(True, True, True), (False, True, False), (True, False, False)],
)
async def test_stream_usage_needs_request_and_support(
    mock: httpx.AsyncClient, requested: bool, supported: bool, expected: bool
) -> None:
    await set_behaviour(mock, completion_tokens=2, include_usage=supported)
    request = body(stream=True, stream_options={"include_usage": requested})
    events = parse_events((await mock.post(CHAT, json=request)).text)
    assert ("usage" in events[-1]) is expected
    if expected:
        assert events[-1]["choices"] == []
        assert events[-1]["usage"]["completion_tokens"] == 2


async def test_max_tokens_truncates_output(mock: httpx.AsyncClient) -> None:
    await set_behaviour(mock, completion_tokens=10)
    data = (await mock.post(CHAT, json=body(max_tokens=2))).json()
    assert data["usage"]["completion_tokens"] == 2
    assert data["choices"][0]["finish_reason"] == "length"


@pytest.mark.parametrize("status", [429, 500, 503])
@pytest.mark.parametrize("stream", [True, False])
async def test_error_status_fails_before_any_output(
    mock: httpx.AsyncClient, status: int, stream: bool
) -> None:
    await set_behaviour(mock, error_status=status)
    response = await mock.post(CHAT, json=body(stream=stream))
    assert response.status_code == status
    assert response.json()["error"]["code"] == "mock_failure"


@pytest.mark.parametrize("tokens_before_drop", [0, 2])
async def test_stream_drops_connection_after_n_tokens(
    mock: httpx.AsyncClient, tokens_before_drop: int
) -> None:
    await set_behaviour(mock, completion_tokens=5, drop_after_tokens=tokens_before_drop)
    received = ""
    async with mock.stream("POST", CHAT, json=body(stream=True)) as response:
        assert response.status_code == 200
        with pytest.raises(httpx.RemoteProtocolError):
            async for chunk in response.aiter_text():
                received += chunk
    assert received.count("data: ") == tokens_before_drop
    assert "[DONE]" not in received


async def test_first_token_delay_is_applied(mock: httpx.AsyncClient) -> None:
    await set_behaviour(mock, first_token_delay_ms=200)
    start = time.perf_counter()
    async with mock.stream("POST", CHAT, json=body(stream=True)) as response:
        await anext(response.aiter_text())
        assert time.perf_counter() - start >= 0.18


async def test_client_disconnect_is_counted(mock: httpx.AsyncClient) -> None:
    await set_behaviour(mock, completion_tokens=1000, token_delay_ms=10)
    async with mock.stream("POST", CHAT, json=body(stream=True)) as response:
        await anext(response.aiter_text())
    async with asyncio.timeout(2):
        while (await mock.get("/stats")).json()["cancelled"] == 0:  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    assert (await mock.get("/stats")).json() == {"requests": 1, "completed": 0, "cancelled": 1}


async def test_invalid_behaviour_is_rejected(mock: httpx.AsyncClient) -> None:
    assert (await mock.put("/behaviour", json={"error_status": 200})).status_code == 422
    assert (await mock.put("/behaviour", json={"typo": 1})).status_code == 422
