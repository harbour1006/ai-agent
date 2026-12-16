"""Gateway configuration: environment variables (or a local .env file) plus config/models.yaml."""

from functools import lru_cache
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MODELS_FILE = Path(__file__).resolve().parents[1] / "config" / "models.yaml"

# Source: docs/UPSTREAM_NOTES.md §5 — the only quota keyword documented so far.
DEFAULT_QUOTA_EXHAUSTED_PATTERNS: list[str] = ["Quota Exceeded"]
# 403 messages that mean "our upstream balance / subscription ran out" (STAGE-1-TASKS.md
# behaviour 5). Any other 403 is treated as an account issue.
DEFAULT_FORBIDDEN_QUOTA_PATTERNS: list[str] = ["免费额度已用完", "暂未订购"]


# Defaults for newly issued keys (STAGE-2-TASKS.md).
DEFAULT_KEY_RPM_LIMIT = 60
DEFAULT_KEY_CONCURRENCY_LIMIT = 5

DEFAULT_UPSTREAM_ACCOUNT = "default"


class ModelConfig(BaseModel):
    """One public model: ``id`` is what clients send, ``upstream_model`` what the upstream gets."""

    id: str
    upstream_model: str = ""  # empty -> same as id
    upstream_url: str
    # Which upstream key serves this model (Settings.upstream_api_keys).
    upstream_account: str = DEFAULT_UPSTREAM_ACCOUNT
    # Upstream concurrency gate: models with the same gate_group (default: upstream_model, case
    # folded) on the same account share one gate. max_concurrency defaults to
    # Settings.gate_default_concurrency.
    gate_group: str = ""
    max_concurrency: int | None = Field(default=None, ge=1)

    @property
    def gate_key(self) -> str:
        return f"{self.upstream_account}:{(self.gate_group or self.upstream_model).lower()}"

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


class DatabaseSettings(BaseSettings):
    """The part of the configuration gwctl needs (no upstream key required)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # e.g. postgresql+asyncpg://user:<password>@host:5432/gateway. Contains a password: secret.
    database_url: SecretStr


class Settings(DatabaseSettings):
    # Secrets: environment only, never logged (SecretStr hides them in repr).
    # UPSTREAM_API_KEY is the key of the "default" upstream account; further accounts can be
    # given as a JSON object in UPSTREAM_API_KEYS ({"account": "<API_KEY>"}).
    upstream_api_key: SecretStr | None = None
    upstream_api_keys: dict[str, SecretStr] = Field(default_factory=dict)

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

    # Upstream concurrency gate and queue (STAGE-2-TASKS.md T2.6).
    gate_default_concurrency: int = Field(default=32, ge=1)
    queue_timeout_seconds: float = 30.0
    server_busy_retry_after_seconds: int = 5

    # api_keys.last_used_at is written at most once per interval per key.
    last_used_update_interval_seconds: float = 60.0

    # Optional alert webhook (WeCom robot format). The URL embeds a token: secret.
    alert_webhook_url: SecretStr | None = None
    alert_dedup_seconds: float = 300.0

    @field_validator("alert_webhook_url", "upstream_api_key", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        # "ALERT_WEBHOOK_URL=" in a .env file means "not configured".
        return None if value == "" else value

    @model_validator(mode="after")
    def _load_models(self) -> Self:
        if self.models is None:
            self.models = load_models(self.models_file)
        missing = sorted({m.upstream_account for m in self.models} - set(self.upstream_keys()))
        if missing:
            raise ValueError(f"no upstream API key configured for account(s): {missing}")
        return self

    def upstream_keys(self) -> dict[str, SecretStr]:
        keys = dict(self.upstream_api_keys)
        if self.upstream_api_key is not None:
            keys.setdefault(DEFAULT_UPSTREAM_ACCOUNT, self.upstream_api_key)
        return keys


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
