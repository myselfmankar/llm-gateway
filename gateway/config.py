import os
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    api_key_env: str | None = None
    timeout_seconds: float = Field(default=120, gt=0)


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str


class ReliabilityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retries: int = Field(default=1, ge=0)
    backoff_seconds: float = Field(default=0.2, ge=0)
    breaker_failures: int = Field(default=5, ge=1)
    breaker_open_seconds: float = Field(default=30, gt=0)


class GatewayConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: dict[str, ProviderConfig]
    models: dict[str, list[Target]]
    reliability: ReliabilityConfig = ReliabilityConfig()

    @model_validator(mode="after")
    def check_targets(self) -> Self:
        for alias, targets in self.models.items():
            if not targets:
                raise ValueError(f"model {alias!r} has no targets")
            for target in targets:
                if target.provider not in self.providers:
                    raise ValueError(f"model {alias!r} uses unknown provider {target.provider!r}")
        return self


def load_config(path: Path) -> GatewayConfig:
    config = GatewayConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    for name, provider in config.providers.items():
        provider.base_url = os.environ.get(f"{name.upper()}_BASE_URL", provider.base_url)
    return config
