"""Token and cost accounting, with a hard cap checked before every call."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path


class CostCapExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float
    long_threshold: int | None = None  # prompts above this many tokens cost long_multiplier times
    long_multiplier: float = 1.0


# https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-25)
PRICES: dict[str, Price] = {
    "claude-opus-5-6": Price(4.0, 20.0, 0.20, 5.0),
    "claude-opus-5-5": Price(4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-6": Price(2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01, 0.125, long_threshold=100_000, long_multiplier=5),
}


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, o: Usage) -> Usage:
        return Usage(
            self.input_tokens + o.input_tokens,
            self.output_tokens + o.output_tokens,
            self.cache_read_tokens + o.cache_read_tokens,
            self.cache_write_tokens + o.cache_write_tokens,
        )


def cost_usd(model: str, usage: Usage) -> float:
    if model not in PRICES:
        raise KeyError(f"no price known for {model}; add it to d2c.cost.PRICES")
    p = PRICES[model]
    prompt = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    mult = p.long_multiplier if p.long_threshold and prompt > p.long_threshold else 1.0
    total = (
        usage.input_tokens * p.input
        + usage.output_tokens * p.output
        + usage.cache_read_tokens * p.cache_read
        + usage.cache_write_tokens * p.cache_write
    )
    return mult * total / 1e6


@dataclass
class CostTracker:
    """Spend for one command. Thread safe. `ledger` keeps an append-only record across commands."""

    cap_usd: float | None = None
    ledger: Path | None = None
    parent: CostTracker | None = None
    spent: float = 0.0
    nominal: float = 0.0  # what it would cost without the local answer cache
    calls: int = 0
    usage: Usage = field(default_factory=Usage)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def child(self, cap_usd: float | None = None) -> CostTracker:
        return CostTracker(cap_usd=cap_usd, parent=self)

    def check(self) -> None:
        if self.cap_usd is not None and self.spent >= self.cap_usd:
            raise CostCapExceeded(f"cost cap of ${self.cap_usd:.2f} reached (${self.spent:.4f})")
        if self.parent:
            self.parent.check()

    def note_cached(self, model: str, usage: Usage) -> None:
        """An answer served from the local cache or a recording: free now, but it has a price."""
        with self._lock:
            self.nominal += cost_usd(model, usage)
            self.calls += 1
            self.usage = self.usage + usage

    def add(self, model: str, usage: Usage, label: str = "") -> float:
        cost = cost_usd(model, usage)
        with self._lock:
            self.spent += cost
            self.nominal += cost
            self.calls += 1
            self.usage = self.usage + usage
            if self.ledger:
                self.ledger.parent.mkdir(parents=True, exist_ok=True)
                row = {
                    "ts": int(time.time()),
                    "model": model,
                    "label": label,
                    "usd": round(cost, 6),
                }
                with self.ledger.open("a") as fh:
                    fh.write(json.dumps(row | {"usd": round(cost, 6)} | asdict(usage)) + "\n")
        if self.parent:
            self.parent.add(model, usage, label)
        return cost


def ledger_total(path: Path) -> float:
    if not path.is_file():
        return 0.0
    return sum(json.loads(line)["usd"] for line in path.read_text().splitlines() if line)
