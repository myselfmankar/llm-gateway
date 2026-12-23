import json
from collections.abc import AsyncIterator

import pytest

from gateway.proxy import split_events
from gateway.tokens import TokenCounter, count_text


async def chunked(data: bytes, size: int) -> AsyncIterator[bytes]:
    for i in range(0, len(data), size):
        yield data[i : i + size]


@pytest.mark.parametrize("size", [1, 3, 7, 1000])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
async def test_events_are_split_whatever_the_network_chunks(size: int, newline: bytes) -> None:
    events = [b"data: one" + newline * 2, b"data: two" + newline * 2, b"data: cut off"]
    assert [e async for e in split_events(chunked(b"".join(events), size))] == events


def event(content: str) -> bytes:
    return b"data: " + json.dumps({"choices": [{"delta": {"content": content}}]}).encode() + b"\n\n"


def test_estimate_does_not_depend_on_how_text_is_split() -> None:
    words = "The quick brown fox jumps over the lazy dog. "
    counter = TokenCounter([{"role": "user", "content": "hello there"}])
    for letter in words:
        counter.feed(event(letter))
    result = counter.result()
    assert result.completion == count_text(words)
    assert result.prompt == count_text("hello there")
    assert result.source == "estimated"


def test_reported_usage_wins_over_the_estimate() -> None:
    counter = TokenCounter([])
    counter.feed(event("some text"))
    counter.feed(b'data: {"choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7}}\n\n')
    result = counter.result()
    assert (result.prompt, result.completion, result.source) == (11, 7, "reported")


@pytest.mark.parametrize(
    "bad",
    [
        b"data: {broken\n\n",
        b"data: [1]\n\n",
        b": comment\n\n",
        b'data: {"choices":null,"usage":null}\n\n',
        b'data: {"choices":[{"delta":null}]}\n\n',
        b'data: {"choices":[1],"usage":{"prompt_tokens":"x"}}\n\n',
        b"data: \xff\n\n",
    ],
)
def test_malformed_events_never_raise(bad: bytes) -> None:
    counter = TokenCounter([])
    counter.feed(bad)
    assert counter.result().completion == 0
