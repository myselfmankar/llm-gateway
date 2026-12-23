from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from gateway.config import GatewayConfig, ProviderConfig, load_config
from gateway.providers import build_request


def test_environment_overrides_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOCK_BASE_URL", "http://mock:9000/v1")
    config = load_config(Path("config/providers.yaml"))
    assert config.providers["mock"].base_url == "http://mock:9000/v1"


def test_unknown_provider_is_rejected_at_startup() -> None:
    with pytest.raises(ValidationError, match="unknown provider"):
        GatewayConfig.model_validate(
            {"providers": {}, "models": {"chat": [{"provider": "nope", "model": "m"}]}}
        )


def test_provider_key_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "placeholder")
    provider = ProviderConfig(base_url="http://x/v1/", api_key_env="TEST_PROVIDER_KEY")
    request = build_request(httpx.AsyncClient(), provider, {})
    assert request.headers["authorization"] == "Bearer placeholder"
    assert str(request.url) == "http://x/v1/chat/completions"
