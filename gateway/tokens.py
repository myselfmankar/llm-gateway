import json
from dataclasses import dataclass
from functools import cache
from typing import Any

import tiktoken

FLUSH_CHARS = 500


@cache
def encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("o200k_base")


def count_text(text: str) -> int:
    return len(encoding().encode(text, disallowed_special=()))


def estimate_prompt(request: dict[str, Any]) -> int:
    """Count everything billed as input; the JSON syntax makes this lean high, which is safe."""
    billed = {key: request.get(key) for key in ("messages", "tools", "response_format")}
    return count_text(json.dumps(billed, ensure_ascii=False))


def parse_event(event: bytes) -> dict[str, Any] | None:
    if not event.startswith(b"data:"):
        return None
    try:
        data = json.loads(event.removeprefix(b"data:"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def is_usage_only(event: bytes) -> bool:
    if b'"usage"' not in event:
        return False
    data = parse_event(event)
    return data is not None and data.get("choices") == [] and bool(data.get("usage"))


@dataclass(frozen=True)
class TokenUsage:
    prompt: int
    completion: int
    source: str


class TokenCounter:
    """Uses the usage the provider reports, or estimates it from the text if there is none."""

    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self._messages = messages
        self._reported: TokenUsage | None = None
        self._estimate = 0
        self._pending = ""

    def feed(self, event: bytes) -> None:
        if (data := parse_event(event)) is not None:
            self._read(data, "delta")

    def feed_response(self, content: bytes) -> None:
        if (data := parse_event(b"data:" + content)) is not None:
            self._read(data, "message")

    def result(self) -> TokenUsage:
        if self._reported:
            return self._reported
        self._flush()
        prompt = sum(count_text(message_text(m)) for m in self._messages)
        return TokenUsage(prompt, self._estimate, "estimated")

    def _read(self, data: dict[str, Any], key: str) -> None:
        usage = data.get("usage")
        if isinstance(usage, dict):
            prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if isinstance(prompt, int) and isinstance(completion, int):
                self._reported = TokenUsage(prompt, completion, "reported")
        for choice in data.get("choices") or []:
            part = choice.get(key) if isinstance(choice, dict) else None
            if isinstance(part, dict) and isinstance(part.get("content"), str):
                self._pending += part["content"]
        if len(self._pending) >= FLUSH_CHARS:
            self._flush()

    def _flush(self) -> None:
        self._estimate += count_text(self._pending)
        self._pending = ""


def message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""
