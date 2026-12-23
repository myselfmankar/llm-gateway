import math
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
    input_per_million: float = Field(default=0, ge=0)
    output_per_million: float = Field(default=0, ge=0)

    def cost(self, prompt_tokens: int, completion_tokens: int) -> int:
        """Dollars per million tokens is the same as micro-dollars per token."""
        return math.ceil(
            prompt_tokens * self.input_per_million + completion_tokens * self.output_per_million
        )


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


class BudgetLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    five_hour: float | None = Field(default=None, ge=0)
    weekly: float | None = Field(default=None, ge=0)
    monthly: float | None = Field(default=None, ge=0)


class TeamConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    requests_per_minute: int = Field(ge=1)
    burst: int = Field(ge=1)
    budgets_usd: BudgetLimits = BudgetLimits()


class LimitsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_max_tokens: int = Field(default=1024, ge=1)
    input_safety_margin: float = Field(default=1.2, ge=1)
    hold_seconds: int = Field(default=3600, ge=1)


class TeamsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    teams: dict[str, TeamConfig]
    limits: LimitsConfig = LimitsConfig()

    @model_validator(mode="after")
    def check_keys(self) -> Self:
        if len({team.key_sha256 for team in self.teams.values()}) != len(self.teams):
            raise ValueError("two teams have the same key")
        return self


def load_teams(path: Path) -> TeamsConfig:
    return TeamsConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_config(path: Path) -> GatewayConfig:
    config = GatewayConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    for name, provider in config.providers.items():
        provider.base_url = os.environ.get(f"{name.upper()}_BASE_URL", provider.base_url)
    return config
