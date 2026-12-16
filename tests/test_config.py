"""config/models.yaml loading: public id vs upstream model name."""

from pathlib import Path

import pytest

from app.config import DEFAULT_MODELS_FILE, Settings, load_models


def _settings(**values) -> Settings:
    return Settings(
        _env_file=None,
        upstream_api_key="<API_KEY>",
        database_url="sqlite+aiosqlite:///:memory:",
        **values,
    )  # type: ignore[call-arg]


def test_shipped_models_file() -> None:
    [model] = load_models(DEFAULT_MODELS_FILE)
    assert model.id == model.upstream_model == "deepseek-v4.1-flash"
    assert model.upstream_url == "https://zhenze-huhehaote.cmecloud.cn/v1/chat/completions"
    assert _settings().models == [model]


def test_upstream_model_defaults_to_id(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "models:\n"
        "  - id: a\n    upstream_url: http://u/a\n"
        "  - id: b\n    upstream_model: real-b\n    upstream_url: http://u/b\n",
        encoding="utf-8",
    )
    models = _settings(models_file=path).models
    assert models is not None
    assert [(m.id, m.upstream_model) for m in models] == [("a", "a"), ("b", "real-b")]


def test_duplicate_ids_rejected(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "models:\n  - id: A\n    upstream_url: http://u\n  - id: a\n    upstream_url: http://u\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate"):
        load_models(path)


def test_every_model_needs_an_upstream_key(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "models:\n  - id: a\n    upstream_url: http://u\n    upstream_account: other\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="other"):
        _settings(models_file=path)
    settings = _settings(models_file=path, upstream_api_keys={"other": "<API_KEY>"})
    assert set(settings.upstream_keys()) == {"default", "other"}


def test_gate_key_groups_models() -> None:
    from app.config import ModelConfig

    a = ModelConfig(id="A", upstream_url="http://u")
    b = ModelConfig(id="b", upstream_model="A", upstream_url="http://u")
    c = ModelConfig(id="c", upstream_url="http://u", gate_group="a")
    d = ModelConfig(id="d", upstream_url="http://u", upstream_account="other")
    assert a.gate_key == b.gate_key == c.gate_key == "default:a"
    assert d.gate_key == "other:d"


def test_empty_webhook_means_off() -> None:
    assert _settings(alert_webhook_url="").alert_webhook_url is None
    assert _settings(alert_webhook_url="http://hook").alert_webhook_url is not None
