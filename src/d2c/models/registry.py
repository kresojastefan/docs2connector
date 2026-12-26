from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from d2c.models.anthropic_provider import AnthropicProvider
from d2c.models.base import ModelError, ModelProvider


@dataclass(frozen=True)
class ModelInfo:
    id: str
    provider: str
    label: str


MODELS: dict[str, ModelInfo] = {
    m.id: m
    for m in (
        ModelInfo("claude-opus-5-6", "anthropic", "Claude Opus 5.6"),
        ModelInfo("claude-opus-5-5", "anthropic", "Claude Opus 5.5"),
        ModelInfo("claude-sonnet-5-6", "anthropic", "Claude Sonnet 5.6"),
        ModelInfo("claude-haiku-5-5", "anthropic", "Claude Haiku 5.5"),
    )
}
ALIASES = {
    "opus": "claude-opus-5-6",
    "sonnet": "claude-sonnet-5-6",
    "haiku": "claude-haiku-5-5",
}

# v2: add "openrouter" here. Until then its models are skipped with a message.
PROVIDERS: dict[str, Callable[[], ModelProvider]] = {"anthropic": AnthropicProvider}
PROVIDER_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openrouter": "OPENROUTER_API_KEY"}


def resolve(model: str) -> str:
    return ALIASES.get(model, model)


def provider_name(model: str) -> str:
    """Model ids containing a slash (vendor/model) are OpenRouter style."""
    if model in MODELS:
        return MODELS[model].provider
    if "/" in model:
        return "openrouter"
    raise ModelError(f"unknown model {model!r}; known: {', '.join(MODELS)}")


def unavailable_reason(model: str) -> str | None:
    """Why a model cannot be used right now, or None if it can."""
    provider = provider_name(model)
    if provider not in PROVIDERS:
        return f"provider '{provider}' is planned for v2"
    if not os.environ.get(PROVIDER_ENV[provider]):
        return f"{PROVIDER_ENV[provider]} is not set"
    return None


@cache
def _provider(name: str) -> ModelProvider:
    return PROVIDERS[name]()


def provider_for(model: str) -> ModelProvider:
    reason = unavailable_reason(model)
    if reason:
        raise ModelError(f"{model} is unavailable: {reason}")
    return _provider(provider_name(model))
