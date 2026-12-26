"""Agent prompts. Any change here must be re-scored with `d2c gate`."""

from __future__ import annotations

import hashlib
from functools import cache
from pathlib import Path

HERE = Path(__file__).parent


@cache
def _read(name: str) -> str:
    return (HERE / f"{name}.md").read_text().strip()


def prompt(name: str, **values: str) -> str:
    text = _read(name)
    known = {"contract": _read("contract"), "untrusted": _read("untrusted")} | values
    for key, value in known.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def prompts_version() -> str:
    blob = "".join(p.read_text() for p in sorted(HERE.glob("*.md")))
    return hashlib.sha256(blob.encode()).hexdigest()[:10]
