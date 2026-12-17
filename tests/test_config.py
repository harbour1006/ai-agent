"""config/models.yaml loading: public id vs upstream model name."""

from decimal import Decimal
from pathlib import Path

import pytest

from app.config import DEFAULT_MODELS_FILE, ModelConfig, Settings, load_models
from tests.conftest import TEST_PRICES


def _settings(**values) -> Settings:
    return Settings(
        _env_file=None,
        upstream_api_key="<API_KEY>",
        database_url="sqlite+aiosqlite:///:memory:",
        **values,
    )  # type: ignore[call-arg]


def _write_models(path: Path, *models: dict[str, str], prices: bool = True) -> Path:
    lines = ["models:"]
    for model in models:
        fields = {**model, **(TEST_PRICES if prices else {})}
        lines.append("  - " + "\n    ".join(f"{k}: {v!r}" for k, v in fields.items()))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_shipped_models_file() -> None:
    [model] = load_models(DEFAULT_MODELS_FILE)
    assert model.id == model.upstream_model == "deepseek-v4.1-flash"
    assert model.upstream_url == "https://zhenze-huhehaote.cmecloud.cn/v1/chat/completions"
    assert (model.price_input, model.price_cached, model.price_output) == (
        Decimal("2"),
        Decimal("0.04"),
        Decimal("8"),
    )
    assert (model.cost_input, model.cost_cached, model.cost_output) == (
        Decimal("2"),
        Decimal("0.04"),
        Decimal("8"),
    )
    assert _settings().models == [model]


def test_upstream_model_defaults_to_id(tmp_path: Path) -> None:
    path = _write_models(
        tmp_path / "models.yaml",
        {"id": "a", "upstream_url": "http://u/a"},
        {"id": "b", "upstream_model": "real-b", "upstream_url": "http://u/b"},
    )
    models = _settings(models_file=path).models
    assert models is not None
    assert [(m.id, m.upstream_model) for m in models] == [("a", "a"), ("b", "real-b")]


@pytest.mark.parametrize("missing", list(TEST_PRICES))
def test_missing_price_fails_startup(tmp_path: Path, missing: str) -> None:
    path = tmp_path / "models.yaml"
    prices = {k: v for k, v in TEST_PRICES.items() if k != missing}
    _write_models(path, {"id": "a", "upstream_url": "http://u", **prices}, prices=False)
    with pytest.raises(ValueError, match=missing):
        _settings(models_file=path)


def test_prices_are_exact_decimals(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    # Unquoted YAML numbers must not go through float either.
    path.write_text(
        "models:\n  - id: a\n    upstream_url: http://u\n"
        + "".join(f"    {k}: 0.1\n" for k in TEST_PRICES),
        encoding="utf-8",
    )
    [model] = load_models(path)
    assert model.price_cached == Decimal("0.1") and isinstance(model.price_cached, Decimal)
    assert str(ModelConfig(id="x", upstream_url="u", **{**TEST_PRICES, "price_cached": 0.04})
               .price_cached) == "0.04"  # fmt: skip


def test_duplicate_ids_rejected(tmp_path: Path) -> None:
    path = _write_models(
        tmp_path / "models.yaml",
        {"id": "A", "upstream_url": "http://u"},
        {"id": "a", "upstream_url": "http://u"},
    )
    with pytest.raises(ValueError, match="duplicate"):
        load_models(path)


def test_every_model_needs_an_upstream_key(tmp_path: Path) -> None:
    path = _write_models(
        tmp_path / "models.yaml",
        {"id": "a", "upstream_url": "http://u", "upstream_account": "other"},
    )
    with pytest.raises(ValueError, match="other"):
        _settings(models_file=path)
    settings = _settings(models_file=path, upstream_api_keys={"other": "<API_KEY>"})
    assert set(settings.upstream_keys()) == {"default", "other"}


def test_gate_key_groups_models() -> None:
    from app.config import ModelConfig

    a = ModelConfig(id="A", upstream_url="http://u", **TEST_PRICES)
    b = ModelConfig(id="b", upstream_model="A", upstream_url="http://u", **TEST_PRICES)
    c = ModelConfig(id="c", upstream_url="http://u", gate_group="a", **TEST_PRICES)
    d = ModelConfig(id="d", upstream_url="http://u", upstream_account="other", **TEST_PRICES)
    assert a.gate_key == b.gate_key == c.gate_key == "default:a"
    assert d.gate_key == "other:d"


def test_empty_webhook_means_off() -> None:
    assert _settings(alert_webhook_url="").alert_webhook_url is None
    assert _settings(alert_webhook_url="http://hook").alert_webhook_url is not None
