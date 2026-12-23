import asyncio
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
