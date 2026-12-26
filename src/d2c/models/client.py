"""ModelClient: caching, cost tracking, recording and replay around a provider."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import TypeVar

from pydantic import ValidationError

from d2c.cost import CostTracker, Usage
from d2c.models.base import Completion, ModelError, ModelProvider, Refusal, Request
from d2c.models.registry import provider_for
from d2c.redact import scrub_text

log = logging.getLogger("d2c.models")
T = TypeVar("T")


class Recorder:
    """Writes each answer to <dir>/<role>-<n>.json so a run can be replayed without a key."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._n: dict[str, int] = defaultdict(int)

    def save(self, role: str, request: Request, completion: Completion) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{role}-{self._n[role]}.json"
        self._n[role] += 1
        data = {
            "model": completion.model,
            "prompt_sha": request_key(request, 0)[:16],
            "stop_reason": completion.stop_reason,
            "usage": asdict(completion.usage),
            "text": scrub_text(completion.text),
        }
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


class Replayer:
    """Serves recorded answers in order, per role. Needs no key and costs nothing."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._n: dict[str, int] = defaultdict(int)

    def load(self, role: str, request: Request) -> Completion:
        path = self.directory / f"{role}-{self._n[role]}.json"
        self._n[role] += 1
        if not path.is_file():
            raise ModelError(f"no recorded answer {path.name}; re-record this fixture")
        data = json.loads(path.read_text())
        return Completion(
            data["text"], Usage(**data["usage"]), data["model"], data["stop_reason"], cached=True
        )


def request_key(request: Request, salt: int) -> str:
    blob = json.dumps(asdict(request) | {"salt": salt}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


class ModelClient:
    def __init__(
        self,
        tracker: CostTracker,
        cache_dir: Path | None = None,
        *,
        salt: int = 0,
        recorder: Recorder | None = None,
        replayer: Replayer | None = None,
        provider: ModelProvider | None = None,
    ) -> None:
        self.tracker = tracker
        self.cache_dir = cache_dir
        self.salt = salt
        self.recorder = recorder
        self.replayer = replayer
        self._provider = provider
        self.saved_seconds = 0.0  # model time skipped thanks to the cache

    def complete(self, role: str, request: Request) -> Completion:
        if self.replayer:
            done = self.replayer.load(role, request)
            self.tracker.note_cached(done.model, done.usage)
            return done
        path = None
        if self.cache_dir:
            key = request_key(request, self.salt)
            path = self.cache_dir / key[:2] / f"{key}.json"
        data = json.loads(path.read_text()) if path and path.is_file() else {}
        if "seconds" in data:
            usage = Usage(**data["usage"])
            done = Completion(
                data["text"], usage, data["model"], data["stop_reason"], True, data["seconds"]
            )
            self.tracker.note_cached(done.model, usage)
            self.saved_seconds += done.seconds
        else:
            self.tracker.check()
            provider = self._provider or provider_for(request.model)
            started = time.monotonic()
            done = provider.complete(request)
            done = replace(done, seconds=round(time.monotonic() - started, 2))
            cost = self.tracker.add(request.model, done.usage, role)
            log.info("%s %s $%.4f stop=%s", role, request.model, cost, done.stop_reason)
            if path and done.stop_reason == "end_turn":
                path.parent.mkdir(parents=True, exist_ok=True)
                data = asdict(done)
                data.pop("cached")
                path.write_text(json.dumps(data))
        if done.stop_reason == "refusal":
            raise Refusal(f"{request.model} declined the {role} request")
        if done.stop_reason == "max_tokens":
            raise ModelError(f"{role} answer from {request.model} was cut off at max_tokens")
        if self.recorder:
            self.recorder.save(role, request, done)
        return done

    def structured(
        self, role: str, request: Request, parse: Callable[[str], T], attempts: int = 3
    ) -> T:
        """Ask, parse, and on a parse/validation failure ask again with the error attached."""
        current = request
        error = ""
        for _ in range(attempts):
            text = self.complete(role, current).text
            try:
                return parse(text)
            except (ValueError, ValidationError) as e:
                error = str(e)[:3000]
                log.info("%s answer rejected: %s", role, scrub_text(error[:200]))
                current = replace(
                    request,
                    prompt=f"{request.prompt}\n\nYour previous answer was:\n{text}\n\n"
                    f"It was rejected by validation:\n{error}\n\n"
                    "Return the complete corrected answer in the same format.",
                )
        raise ModelError(f"{role} gave no valid answer after {attempts} attempts: {error[:500]}")


def extract_block(text: str, lang: str) -> str:
    """The last fenced block of `lang`, or the whole text when there is no fence."""
    blocks = re.findall(rf"```{lang}[^\n]*\n(.*?)\n?```", text, flags=re.S)
    if blocks:
        return str(max(blocks, key=len))
    if "```" in text:
        raise ValueError(f"expected one ```{lang} block")
    return text.strip()
