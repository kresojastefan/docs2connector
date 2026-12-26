from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from d2c.cost import Usage


class ModelError(RuntimeError):
    """The provider could not produce a usable answer."""


class Refusal(ModelError):
    """The model declined. Never silently retried on another model: that would skew benchmarks."""


@dataclass(frozen=True)
class Request:
    model: str
    system: str
    context: str  # long, stable text (docs or spec), sent first so providers can cache it
    prompt: str
    max_tokens: int = 32_000
    effort: str = "medium"


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage
    model: str
    stop_reason: str
    cached: bool = False
    seconds: float = 0.0  # how long the model took, also when served from a cache later


class ModelProvider(Protocol):
    """Everything a new provider has to implement."""

    name: str
    env_var: str

    def complete(self, request: Request) -> Completion: ...
