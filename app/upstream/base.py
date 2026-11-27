"""Public model id -> upstream model and address. Single upstream in stage 1, config-driven."""

from app.config import ModelConfig


class ModelRouter:
    def __init__(self, models: list[ModelConfig]) -> None:
        self._models = {m.id.lower(): m for m in models}

    def resolve(self, model: str) -> ModelConfig | None:
        return self._models.get(model.lower())
