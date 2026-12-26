"""Paths and settings. Everything is relative to the current project directory."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

# Extracted-docs budget handed to agents. Longer docs are cut, and the cut is recorded and logged.
MAX_DOC_CHARS = 90_000


log = logging.getLogger("d2c.config")
# A .env may come with a folder someone else made, so it can supply credentials and nothing else:
# no variable that redirects traffic (ANTHROPIC_BASE_URL, HTTPS_PROXY, DOCKER_HOST) or loads code.
CREDENTIAL = re.compile(
    r"^(?!DOCKER_|PYTHON|LD_|DYLD_)[A-Z][A-Z0-9_]*"
    r"(KEY|TOKEN|SECRET|PASSWORD|PASS|PAT|ID|SID|USER|USERNAME|EMAIL|LOGIN)$"
)


def load_env(path: Path | None = None) -> None:
    """Load credentials from .env. Real environment variables win. Values are never printed."""
    path = path or Path.cwd() / ".env"
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        value = value.strip().strip("'\"")
        name = name.strip()
        if not CREDENTIAL.match(name):
            log.warning("%s in .env is ignored: only credentials are read from it", name[:60])
        elif value:
            os.environ.setdefault(name, value)


@dataclass
class Settings:
    root: Path = field(default_factory=Path.cwd)
    max_retries: int = 3  # QA -> build/discovery repair loops
    test_timeout_s: int = 90  # one sandbox run
    build_timeout_s: int = 900  # one whole connector
    cost_cap_usd: float = 10.0

    @property
    def state(self) -> Path:
        return self.root / ".d2c"

    @property
    def llm_cache(self) -> Path:
        return self.state / "cache" / "llm"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def evals(self) -> Path:
        return self.root / "evals"

    @property
    def checks(self) -> Path:
        return self.evals / "checks"

    @property
    def connectors(self) -> Path:
        return self.root / "connectors"
