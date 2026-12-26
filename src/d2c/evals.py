"""Running the suite: live, recorded or replayed."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from d2c.agents import discover, examine
from d2c.agents.prompts import prompts_version
from d2c.checks import CheckFile, freeze, load_checks
from d2c.config import Settings
from d2c.cost import PRICES, CostTracker, Usage, cost_usd
from d2c.docs import Snapshot, make_snapshot
from d2c.models import ModelClient, Recorder, Replayer
from d2c.pipeline import HttpTape, Pipeline, RunResult
from d2c.rawapi import RawAPI
from d2c.sandbox import Sandbox
from d2c.suite import ApiEntry, get_docs

__all__ = ["ModelClient", "Session", "discover", "ensure_checks", "run_one"]

log = logging.getLogger("d2c.evals")
DEFAULT_BUILD_MODEL = "claude-haiku-5-5"
DEFAULT_EXAMINER_MODEL = "claude-sonnet-5-6"


@dataclass
class Session:
    """Shared state for one command."""

    settings: Settings
    tracker: CostTracker
    sandbox: Sandbox
    # One sandbox at a time per API, so parallel runs stay polite.
    api_locks: dict[str, threading.Lock] = field(default_factory=dict)

    @classmethod
    def start(cls, settings: Settings, cap: float | None = None) -> Session:
        ledger = settings.state / "ledger.jsonl"
        tracker = CostTracker(cap_usd=settings.cost_cap_usd if cap is None else cap, ledger=ledger)
        return cls(settings, tracker, Sandbox(settings.state / "sandbox-audit.jsonl"))


def ensure_checks(
    s: Session, api: ApiEntry, snapshot: Snapshot, examiner: str, *, regenerate: bool = False
) -> CheckFile:
    """The frozen checks for an API, generated once if there are none."""
    current = load_checks(s.settings.checks, api.id)
    if current and not regenerate:
        return current
    version = current.version + 1 if current else 1
    client = ModelClient(s.tracker, s.settings.llm_cache, salt=version - 1)
    raw = RawAPI(set(api.hosts), api.min_interval)
    made = examine(client, examiner, api.id, snapshot, raw, api.env_vars)
    made = made.model_copy(update={"version": version})
    freeze(s.settings.checks, made)
    return made


def run_one(
    s: Session,
    api: ApiEntry,
    model: str,
    *,
    run: int = 0,
    record: bool = False,
    out: Path | None = None,
) -> tuple[RunResult, Pipeline]:
    snapshot = get_docs(s.settings, api)
    checks = load_checks(s.settings.checks, api.id)
    if checks is None:
        raise ValueError(f"{api.id} has no frozen checks; run `d2c checks regenerate {api.id}`")
    fixture = s.settings.evals / "fixtures" / api.id
    recorder = Recorder(fixture / "llm") if record else None
    if record and (fixture / "llm").is_dir():
        for old in (fixture / "llm").glob("*.json"):
            old.unlink()
    client = ModelClient(s.tracker.child(), s.settings.llm_cache, salt=run, recorder=recorder)
    pipe = Pipeline(s.settings, client, s.sandbox, model)
    pipe.tape = HttpTape("record" if record else "live")
    pipe.allow_derived_hosts = not api.env_vars
    pipe.api_lock = s.api_locks.setdefault(api.id, threading.Lock())
    result = pipe.run(api, snapshot, checks, run)
    if record:
        pipe.tape.save(fixture / "http.json")
        meta = {
            "model": model,
            "status": result.score.status,
            "checks": checks.digest(),
            "prompts": prompts_version(),
        }
        (fixture / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    if out:
        pipe.save(out / api.id / f"{model}-{run}", result)
    return result, pipe


def fixture_ids(settings: Settings) -> list[str]:
    root = settings.evals / "fixtures"
    return sorted(p.parent.name for p in root.glob("*/meta.json"))


def recorded(settings: Settings, api_id: str) -> dict[str, str]:
    path = settings.evals / "fixtures" / api_id / "meta.json"
    data: dict[str, str] = json.loads(path.read_text())
    return data


def replay_one(s: Session, api: ApiEntry) -> RunResult:
    """The full pipeline from recordings: no key, no network, deterministic."""
    fixture = s.settings.evals / "fixtures" / api.id
    meta = recorded(s.settings, api.id)
    checks = load_checks(s.settings.checks, api.id)
    if checks is None:
        raise ValueError(f"{api.id} has no frozen checks")
    snapshot = _offline_docs(s.settings, api, checks)
    client = ModelClient(CostTracker(), replayer=Replayer(fixture / "llm"))
    pipe = Pipeline(s.settings, client, s.sandbox, meta["model"])
    rows = json.loads((fixture / "http.json").read_text())
    pipe.tape = HttpTape("replay", {f"{r['method']} {r['url']}": r for r in rows})
    return pipe.run(api.model_copy(update={"env_vars": []}), snapshot, checks)


def _offline_docs(settings: Settings, api: ApiEntry, checks: CheckFile) -> Snapshot:
    path = settings.evals / "snapshots" / f"{api.id}.txt"
    text = path.read_text() if path.is_file() else ""
    snap = make_snapshot(checks.docs_url, "html", text)
    if path.is_file():
        meta = json.loads(path.with_suffix(".json").read_text())
        return Snapshot(**meta, text=text)
    return snap


def parallel(
    jobs: Iterable[Callable[[], RunResult]], workers: int, on_done: Callable[[RunResult], None]
) -> list[RunResult]:
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for future in [pool.submit(job) for job in jobs]:
            r = future.result()
            on_done(r)
            results.append(r)
    return results


# Token counts per stage besides the docs themselves: (input, output). Calibrated on the first
# 15 recorded builds, then rounded up. Bigger models write noticeably less per stage than Haiku.
STAGES = {"discovery": (4_000, 7_000), "build": (7_000, 9_000), "qa": (17_000, 6_000)}
LOOP = (45_000, 14_000)  # triage + repair
EXPECTED_LOOPS = 0.4
BIG_MODEL_OUTPUT = 0.65


def estimate_build(model: str, doc_chars: int) -> float:
    if model not in PRICES:
        return 0.0
    docs_tokens = int(doc_chars / 3.2)
    scale = 1.0 if "haiku" in model else BIG_MODEL_OUTPUT
    fixed = sum(cost_usd(model, Usage(i, int(o * scale))) for i, o in STAGES.values())
    loop = EXPECTED_LOOPS * cost_usd(model, Usage(LOOP[0], int(LOOP[1] * scale)))
    return fixed + loop + cost_usd(model, Usage(docs_tokens, 0))


def estimate_checks(model: str, doc_chars: int) -> float:
    return 1.4 * cost_usd(model, Usage(int(doc_chars / 3.2) + 4_000, 9_000))
