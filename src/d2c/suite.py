"""The API suite and docs snapshots."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from d2c import docs
from d2c.config import Settings

log = logging.getLogger("d2c.suite")


class ApiEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9_-]+$")
    name: str
    about: str = ""  # a few words for readers of the report
    tier: Literal[1, 2] = 1
    held_out: bool = False
    docs_url: str
    extra_docs: list[str] = Field(default_factory=list)
    hosts: list[str] = Field(default_factory=list)
    snapshot: Literal["commit", "hash"] = "hash"
    license: str | None = None
    min_interval: float = 0.0
    env_vars: list[str] = Field(default_factory=list)
    key_prefix: str | None = None

    @field_validator("hosts")
    @classmethod
    def _lower_case(cls, names: list[str]) -> list[str]:
        return [n.strip().lower() for n in names]

    @field_validator("env_vars")
    @classmethod
    def _not_a_model_key(cls, names: list[str]) -> list[str]:
        for name in names:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                raise ValueError("env_vars must be names of environment variables")
            if re.match(r"(?i)anthropic|openrouter", name):
                raise ValueError(f"{name} pays for the models and is never sent to an API")
        return names

    def skip_reason(self) -> str | None:
        """Why a keyed API cannot run now. Never mentions the value."""
        for name in self.env_vars:
            value = os.environ.get(name)
            if not value:
                return f"{name} is not set"
            if self.key_prefix and not value.startswith(self.key_prefix):
                return f"{name} is not a test-mode key (expected prefix {self.key_prefix})"
        return None

    def credentials(self) -> dict[str, str]:
        return {n: os.environ[n] for n in self.env_vars if os.environ.get(n)}


def load_suite(settings: Settings) -> list[ApiEntry]:
    path = settings.evals / "suite.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"{path} not found; run this from a docs2connector checkout")
    return [ApiEntry.model_validate(a) for a in yaml.safe_load(path.read_text())]


def select(suite: list[ApiEntry], ids: str | None, tier: int = 1) -> list[ApiEntry]:
    if not ids:
        return [a for a in suite if a.tier == tier]
    by_id = {a.id: a for a in suite}
    wanted = [i.strip() for i in ids.split(",") if i.strip()]
    unknown = [i for i in wanted if i not in by_id]
    if unknown:
        raise ValueError(f"unknown APIs {unknown}; known: {', '.join(by_id)}")
    return [by_id[i] for i in wanted]


def adhoc_entry(docs_url: str, name: str | None, hosts: list[str], env: list[str]) -> ApiEntry:
    """An entry for `d2c build <docs-url>` on an API outside the suite."""
    host = urlsplit(docs_url).hostname or "api"
    words = [w for w in host.split(".") if w not in ("www", "docs", "api", "developer", "com")]
    slug = re.sub(r"[^a-z0-9_-]", "-", (name or words[0] if words or name else host).lower())
    return ApiEntry(id=slug, name=name or slug, docs_url=docs_url, hosts=hosts, env_vars=env)


def fetch_docs(api: ApiEntry) -> docs.Snapshot:
    parts = [docs.fetch(u) for u in [api.docs_url, *api.extra_docs]]
    if len(parts) == 1:
        return parts[0]
    text = "\n\n".join(f"<!-- source: {p.url} -->\n{p.text}" for p in parts)
    kinds = {p.docs_type for p in parts}
    return docs.make_snapshot(api.docs_url, kinds.pop() if len(kinds) == 1 else "mixed", text)


def snapshot_dirs(settings: Settings) -> tuple[Path, Path]:
    return settings.evals / "snapshots", settings.state / "snapshots"


def get_docs(settings: Settings, api: ApiEntry, *, refresh: bool = False) -> docs.Snapshot:
    """The frozen snapshot if there is one, otherwise fetch and store it."""
    committed, private = snapshot_dirs(settings)
    if not refresh:
        for directory in (committed, private):
            found = docs.load(directory, api.id)
            if found:
                return found
    snap = fetch_docs(api)
    meta = committed / f"{api.id}.json"
    if not refresh and meta.is_file():
        frozen = json.loads(meta.read_text())["sha256"]
        if frozen != snap.sha256:
            log.warning("%s docs changed since the frozen snapshot (hash only is kept)", api.id)
    docs.save(snap, private, api.id)
    if _is_suite_api(settings, api.id) and (refresh or not meta.is_file()):
        docs.save(snap, committed, api.id, with_text=api.snapshot == "commit")
    return snap


def _is_suite_api(settings: Settings, api_id: str) -> bool:
    path = settings.evals / "suite.yaml"
    return path.is_file() and any(a.id == api_id for a in load_suite(settings))


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
