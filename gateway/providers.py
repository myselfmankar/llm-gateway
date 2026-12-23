import os
from typing import Any

import httpx

from gateway.config import ProviderConfig

# Kept short because a vanished host hangs here, delaying the fallback.
CONNECT_TIMEOUT_SECONDS = 2


def build_request(
    client: httpx.AsyncClient, provider: ProviderConfig, payload: dict[str, Any]
) -> httpx.Request:
    headers = {}
    if provider.api_key_env:
        headers["Authorization"] = f"Bearer {os.environ[provider.api_key_env]}"
    return client.build_request(
        "POST",
        f"{provider.base_url.rstrip('/')}/chat/completions",
        json=payload,
        headers=headers,
        timeout=httpx.Timeout(provider.timeout_seconds, connect=CONNECT_TIMEOUT_SECONDS),
    )
