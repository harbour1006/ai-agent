"""Gateway configuration: environment variables (or a local .env file) plus config/models.yaml."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import AwareDatetime, BaseModel, Field, SecretStr, field_validator, model_validator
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
    # Prices in yuan per million tokens, all required (STAGE-3-TASKS.md T3.1). price_* is what
    # the customer pays, cost_* what the upstream charges us (PRD §7.5). Read as Decimal, never
    # float: write them as strings in YAML ("0.04") or as plain numbers.
    price_input: Decimal = Field(ge=0)
    price_cached: Decimal = Field(ge=0)
    price_output: Decimal = Field(ge=0)
    cost_input: Decimal = Field(ge=0)
    cost_cached: Decimal = Field(ge=0)
    cost_output: Decimal = Field(ge=0)
    # Which upstream key serves this model (Settings.upstream_api_keys).
    upstream_account: str = DEFAULT_UPSTREAM_ACCOUNT
    # Upstream concurrency gate: models with the same gate_group (default: upstream_model, case
    # folded) on the same account share one gate. max_concurrency defaults to
    # Settings.gate_default_concurrency.
    gate_group: str = ""
    max_concurrency: int | None = Field(default=None, ge=1)
    # Injected as max_tokens when the client sends none, and used for the balance hold
    # (STAGE-4-TASKS.md decision 3). 2048 is the upstream's documented default (UPSTREAM_NOTES §7).
    default_max_tokens: int = Field(default=2048, ge=1)

    @field_validator(
        "price_input",
        "price_cached",
        "price_output",
        "cost_input",
        "cost_cached",
        "cost_output",
        mode="before",
    )
    @classmethod
    def _decimal_from_text(cls, value: object) -> object:
        # YAML numbers arrive as float; go through str so 0.04 stays exactly 0.04.
        return str(value) if isinstance(value, float) else value

    @field_validator(
        "price_input", "price_cached", "price_output", "cost_input", "cost_cached", "cost_output"
    )
    @classmethod
    def _at_most_two_decimals(cls, value: Decimal) -> Decimal:
        # With at most 2 decimals (yuan per million tokens) every amount is exact at 8 decimals,
        # so the only rounding is the one to micro-yuan at settlement (docs/DECISIONS.md D-038).
        if value.normalize().as_tuple().exponent < -2:  # type: ignore[operator]
            raise ValueError("prices may have at most 2 decimal places")
        return value

    @property
    def gate_key(self) -> str:
        return f"{self.upstream_account}:{(self.gate_group or self.upstream_model).lower()}"

    @model_validator(mode="after")
    def _default_upstream_model(self) -> Self:
        if not self.upstream_model:
            self.upstream_model = self.id
        return self


def load_models(path: Path) -> list[ModelConfig]:
    # BaseLoader: every scalar stays a string, so prices are never parsed as float.
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader) or {}
    models = [ModelConfig.model_validate(item) for item in data.get("models") or []]
    ids = [m.id.lower() for m in models]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate model ids in {path}: {duplicates}")
    return models


class DatabaseSettings(BaseSettings):
    """The part of the configuration gwctl needs (no upstream key required)."""

    model_config = SettingsConfigDict(
        hide_input_in_errors=True, env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # e.g. postgresql+asyncpg://user:<password>@host:5432/gateway. Contains a password: secret.
    model_config_source: Literal["yaml", "database"] = "yaml"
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
    # Stage 4 billing verification cutoff and Stage 7 reconciliation cutoff.
    billing_effective_at: AwareDatetime | None = None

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
    model_fake_url: str = ""
    model_gate_limit: int = Field(default=32, ge=1, le=40)
    gate_default_concurrency: int = Field(default=32, ge=1)
    queue_timeout_seconds: float = 30.0
    server_busy_retry_after_seconds: int = 5

    # api_keys.last_used_at is written at most once per interval per key.
    last_used_update_interval_seconds: float = 60.0

    # Usage estimation when the upstream gives no usage (STAGE-3-TASKS.md): tokens per character,
    # rounded down. Deliberately low: better to under-charge than over-charge.
    estimate_cjk_tokens_per_char: Decimal = Decimal("0.5")
    estimate_other_tokens_per_char: Decimal = Decimal("0.25")

    # Balance holds and settlement (STAGE-4-TASKS.md).
    # A failed settlement is retried for this long (exponential backoff from the initial delay).
    settlement_retry_window_seconds: float = 600.0
    settlement_retry_initial_delay_seconds: float = 0.5
    # Holds still "held" that belong to no request in flight are released after this age;
    # the sweep runs every hold_sweep_interval_seconds (and once, for all holds, at startup).
    hold_stale_seconds: float = 60.0
    hold_sweep_interval_seconds: float = 60.0

    settlement_journal_path: Path = Path("var/settlement_journal.jsonl")
    app_env: str = ""
    web_origin: str = "https://localhost"
    console_api_base_url: str = ""

    @field_validator("console_api_base_url")
    @classmethod
    def public_gateway(cls, value):
        from urllib.parse import urlsplit

        if value:
            if not value.endswith("/v1"):
                raise ValueError("expected gateway URL ending in /v1")
            cls.valid_web_origin(value[:-3])
            host = urlsplit(value).hostname or ""
            if host.rstrip(".").endswith((".cmecloud.cn", ".10086.cn")):
                raise ValueError("not a customer gateway")
        return value

    @field_validator("web_origin")
    @classmethod
    def valid_web_origin(cls, value: str) -> str:
        import re
        from urllib.parse import urlsplit

        if (
            not re.fullmatch(
                r"(?:https://[a-z0-9.-]+|http://(?:localhost|127[.]0[.]0[.]1))(?::[0-9]+)?", value
            )
            or urlsplit(value).port == 0
        ):
            raise ValueError("WEB_ORIGIN requires HTTPS or explicit local HTTP")
        return value

    mock_payment_enabled: bool = False
    mock_payment_secret: SecretStr = SecretStr("")
    mock_merchant_id: str = ""
    mock_base_url: str = "http://127.0.0.1:8000"

    @model_validator(mode="after")
    def _validate_mock(self) -> Self:
        import re

        from sqlalchemy.engine import make_url

        db = make_url(self.database_url.get_secret_value())
        name = Path(db.database or "").resolve().name
        local = (
            db.drivername == "postgresql+asyncpg"
            and db.host == "127.0.0.1"
            and db.database == name
            and not db.query
        )
        sqlite = db.drivername == "sqlite+aiosqlite" and not db.query
        demo = (local and name == "gateway_demo") or (sqlite and name == "gateway_demo.sqlite3")
        test = (local and name.endswith("_test")) or (sqlite and name == "gateway_test.sqlite3")
        if not self.mock_payment_enabled:
            if name in ("gateway_demo", "gateway_demo.sqlite3"):
                raise ValueError("demo database requires mock payments")
            return self
        if self.app_env not in ("development", "test") or not (
            demo or (self.app_env == "test" and test)
        ):
            raise ValueError("mock payments require isolated local demo or test database")
        if (
            not self.mock_merchant_id.strip()
            or len(self.mock_payment_secret.get_secret_value().strip()) < 32
        ):
            raise ValueError("mock merchant and random signing secret (32+ characters) required")
        if not re.fullmatch(r"http://127[.]0[.]0[.]1:[1-9][0-9]{0,4}", self.mock_base_url):
            raise ValueError("mock_base_url must use http://127.0.0.1:port")
        if self.model_config_source == "database":
            self.models = []
        if self.models is None:
            self.models = load_models(self.models_file)
        if any(
            not re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+/[^?#]*", m.upstream_url)
            for m in self.models
        ):
            raise ValueError("mock payments require local fake upstream only")
        if self.settlement_journal_path == Path("var/settlement_journal.jsonl"):
            self.settlement_journal_path = Path("var/demo/settlement_journal.jsonl")
        return self

    # Optional alert webhook (WeCom robot format). The URL embeds a token: secret.
    alert_webhook_url: SecretStr | None = None
    alert_dedup_seconds: float = 300.0

    @field_validator("alert_webhook_url", "upstream_api_key", "billing_effective_at", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        # "ALERT_WEBHOOK_URL=" in a .env file means "not configured".
        return None if value == "" else value

    @model_validator(mode="after")
    def _load_models(self) -> Self:
        if self.model_config_source == "database":
            self.models = []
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


class OperationsSettings(DatabaseSettings):
    """Offline operations do not require any inference or Explorer credentials."""

    billing_effective_at: AwareDatetime | None = None
    upstream_low_balance_threshold: Decimal | None = Field(default=None, ge=0, decimal_places=6)
    alert_webhook_url: SecretStr | None = None
    reconciliation_inbox: Path = Path("var/reconciliation/inbox")
    models_file: Path = DEFAULT_MODELS_FILE
    mock_payment_enabled: bool = False

    @field_validator(
        "billing_effective_at", "upstream_low_balance_threshold", "alert_webhook_url", mode="before"
    )
    @classmethod
    def empty_optional(cls, value: object) -> object:
        return None if value == "" else value

    @property
    def environment(self) -> str:
        from sqlalchemy.engine import make_url

        name = Path(make_url(self.database_url.get_secret_value()).database or "").name
        if name in ("gateway_demo", "gateway_demo.sqlite3") or name.endswith(
            ("_test", "_test.sqlite3")
        ):
            return "demo"
        if self.mock_payment_enabled:
            raise ValueError("expected demo database")
        return "business"
