"""Gateway configuration: environment variables (or a local .env file) plus config/models.yaml."""

from functools import lru_cache
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MODELS_FILE = Path(__file__).resolve().parents[1] / "config" / "models.yaml"

# Source: docs/UPSTREAM_NOTES.md §5 — the only quota keyword documented so far.
DEFAULT_QUOTA_EXHAUSTED_PATTERNS: list[str] = ["Quota Exceeded"]
# 403 messages that mean "our upstream balance / subscription ran out" (STAGE-1-TASKS.md
# behaviour 5). Any other 403 is treated as an account issue.
DEFAULT_FORBIDDEN_QUOTA_PATTERNS: list[str] = ["免费额度已用完", "暂未订购"]


class ModelConfig(BaseModel):
    """One public model: ``id`` is what clients send, ``upstream_model`` what the upstream gets."""

    id: str
    upstream_model: str = ""  # empty -> same as id
    upstream_url: str

    @model_validator(mode="after")
    def _default_upstream_model(self) -> Self:
        if not self.upstream_model:
            self.upstream_model = self.id
        return self


def load_models(path: Path) -> list[ModelConfig]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    models = [ModelConfig.model_validate(item) for item in data.get("models") or []]
    ids = [m.id.lower() for m in models]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate model ids in {path}: {duplicates}")
    return models


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Secrets: environment only, never logged (SecretStr hides them in repr).
    upstream_api_key: SecretStr
    # Temporary single gateway key for stage 1 local development only.
    # Replaced by virtual keys in stage 2.
    gateway_api_key: SecretStr

    # Public models; loaded from MODELS_FILE (config/models.yaml) unless given directly.
    models_file: Path = DEFAULT_MODELS_FILE
    models: list[ModelConfig] | None = None

    # Timeouts in seconds (STAGE-1-TASKS.md behaviour 6).
    connect_timeout: float = 5.0
    non_stream_timeout: float = 300.0
    stream_idle_timeout: float = 60.0

    # Case-insensitive substrings; an upstream 429 whose body contains any of them is treated as
    # "upstream quota exhausted" (503) instead of plain rate limiting (429).
    # Env var QUOTA_EXHAUSTED_PATTERNS takes a JSON array.
    quota_exhausted_patterns: list[str] = Field(
        default_factory=lambda: list(DEFAULT_QUOTA_EXHAUSTED_PATTERNS)
    )
    # Same for upstream 403: a match is tagged upstream_quota_exhausted, otherwise
    # upstream_account_issue. Both are 503 for the client. Env var FORBIDDEN_QUOTA_PATTERNS.
    forbidden_quota_patterns: list[str] = Field(
        default_factory=lambda: list(DEFAULT_FORBIDDEN_QUOTA_PATTERNS)
    )

    # Max characters of the (redacted) upstream error body kept in logs.
    log_upstream_error_body_max_chars: int = 2000

    @model_validator(mode="after")
    def _load_models(self) -> Self:
        if self.models is None:
            self.models = load_models(self.models_file)
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
