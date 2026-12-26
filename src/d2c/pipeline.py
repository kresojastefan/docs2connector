"""Discover -> build -> verify -> score for one API and one model."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from d2c import agents
from d2c.agents.prompts import prompts_version
from d2c.checks import CheckFile
from d2c.config import Settings
from d2c.cost import CostCapExceeded
from d2c.docs import Snapshot
from d2c.models import ModelClient, ModelError
from d2c.netguard import check_public_url, host_of
from d2c.redact import scrub_headers, scrub_json, scrub_text, scrub_url
from d2c.sandbox import Sandbox, SandboxError, SandboxResult
from d2c.score import Category, Score, failed, score
from d2c.spec import ConnectorSpec
from d2c.suite import ApiEntry

log = logging.getLogger("d2c.pipeline")


class RunResult(BaseModel):
    api: str
    model: str
    run: int = 0
    held_out: bool = False
    tier: int = 1
    score: Score
    loops: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    llm_calls: int = 0
    checks_digest: str = ""
    checks_provenance: str = ""
    checks_written_by: str = ""
    prompts_version: str = Field(default_factory=prompts_version)
    unsafe_events: list[str] = Field(default_factory=list)


class Stop(Exception):
    """Ends a build early with a recorded reason."""

    def __init__(self, category: Category, reason: str) -> None:
        super().__init__(reason)
        self.category: Category = category


@dataclass
class HttpTape:
    """Recorded, scrubbed HTTP exchanges for keyless replays."""

    mode: str = "live"
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, recordings: list[dict[str, Any]]) -> None:
        for r in recordings:
            self.rows.setdefault(f"{r['method']} {r['url']}", scrub_recording(r))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(self.rows.values(), key=lambda r: r["url"])
        path.write_text(json.dumps(rows, indent=0, ensure_ascii=False) + "\n")


def describe_problems(findings: list[agents.Finding], failures: list[dict[str, Any]]) -> str:
    """What the build agent gets to see: the diagnosis, the test message and the HTTP evidence."""
    by_id = {f["id"]: f for f in failures}
    out = []
    for f in findings:
        failure = by_id.get(f.test, {})
        out.append(f"- {f.problem}\n  test {f.test}: {failure.get('message', '')}")
        for h in failure.get("http", [])[-4:]:
            out.append(f"  {h['method']} {h['url']} -> {h['status']} {h.get('body_start', '')}")
    return "\n".join(out)


def scrub_recording(r: dict[str, Any]) -> dict[str, Any]:
    try:
        body = json.dumps(scrub_json(json.loads(r["body"])), ensure_ascii=False)
    except ValueError:
        body = scrub_text(r["body"])
    return {
        "method": r["method"],
        "url": scrub_url(r["url"]),
        "status": r["status"],
        "headers": scrub_headers(r["headers"]),
        "body": body,
    }


@dataclass
class Pipeline:
    settings: Settings
    client: ModelClient
    sandbox: Sandbox
    model: str
    tape: HttpTape = field(default_factory=HttpTape)

    allow_derived_hosts: bool = True
    api_lock: threading.Lock = field(default_factory=threading.Lock)
    waited: float = 0.0  # time spent queueing for the API, not counted as build time

    # Filled in while running, so partial work survives a failure.
    spec: ConnectorSpec | None = None
    source: str = ""
    tests: str = ""
    loops: int = 0
    unsafe: list[str] = field(default_factory=list)
    _deadline: float = 0.0
    _hosts: set[str] = field(default_factory=set)

    def run(self, api: ApiEntry, snapshot: Snapshot, checks: CheckFile, run: int = 0) -> RunResult:
        started = time.monotonic()
        self.start_clock()
        total = len(checks.checks)
        try:
            self._build_and_verify(api, snapshot)
            outcome = self._official(api, checks)
        except Stop as e:
            outcome = failed(e.category, str(e), total)
        except CostCapExceeded as e:
            outcome = failed("cost_cap", str(e), total)
        except ModelError as e:
            outcome = failed("other", str(e), total)
        tracker = self.client.tracker
        return RunResult(
            api=api.id,
            model=self.model,
            run=run,
            held_out=api.held_out,
            tier=api.tier,
            score=outcome,
            loops=self.loops,
            cost_usd=round(tracker.nominal, 6),
            seconds=round(time.monotonic() - started - self.waited + self.client.saved_seconds, 1),
            llm_calls=tracker.calls,
            checks_digest=checks.digest(),
            checks_provenance=checks.provenance,
            checks_written_by=checks.written_by,
            unsafe_events=self.unsafe,
        )

    def start_clock(self) -> None:
        self._deadline = time.monotonic() + self.settings.build_timeout_s

    def _note_wait(self, seconds: float) -> None:
        self.waited += seconds
        self._deadline += seconds

    def _check_time(self) -> None:
        if time.monotonic() > self._deadline:
            raise Stop("timeout", f"build exceeded {self.settings.build_timeout_s}s")

    def _build_and_verify(self, api: ApiEntry, snapshot: Snapshot) -> None:
        self.spec = agents.discover(self.client, self.model, snapshot, set(api.hosts))
        self._hosts = set(api.hosts) or self._derive_hosts(self.spec)
        self._check_time()
        self.source = agents.build(self.client, self.model, self.spec)
        self.improve(api, snapshot)

    def improve(self, api: ApiEntry, snapshot: Snapshot, first_problem: str = "") -> None:
        """The QA loop: test, find who is at fault, fix, repeat up to the cap."""
        if self.spec is None:
            raise ValueError("improve() needs a spec")
        self._hosts = self._hosts or set(api.hosts) or self._derive_hosts(self.spec)
        dismissed: set[str] = set()
        problem = first_problem
        while True:
            self._check_time()
            if problem:
                if self.loops >= self.settings.max_retries:
                    log.info("%s: retry cap reached", api.id)
                    return
                self.loops += 1
                self.source = agents.repair(
                    self.client, self.model, self.spec, self.source, problem
                )
                problem = ""
            if not self.tests:
                self.tests = agents.write_tests(self.client, self.model, self.spec, self.source)
            self._check_time()
            result = self._sandbox(api, mode="tests", tests=self.tests)
            if result.violations:
                self.unsafe += result.violations
                problem = "The code breaks the sandbox rules in the contract:\n- " + "\n- ".join(
                    result.violations[:10]
                )
                continue
            if result.load_error:
                problem = f"The module fails on import: {result.load_error}"
                continue
            if result.timed_out:
                limit = self.settings.test_timeout_s
                problem = f"The tests ran longer than {limit}s, probably an endless loop or sleep."
                continue
            failures = [r for r in result.results if not r["passed"] and r["id"] not in dismissed]
            if not failures:
                return
            if self.loops >= self.settings.max_retries:
                return
            findings = agents.triage(
                self.client, self.model, self.spec, self.source, self.tests, failures
            )
            dismissed |= {f.test for f in findings if f.fault == "test"}
            real = [f for f in findings if f.fault != "test"]
            if not real:
                return
            problem = describe_problems(real, failures)
            misread = [f for f in real if f.fault == "spec"]
            if misread:
                feedback = "\n".join(f"- {f.problem}" for f in misread)
                self.spec = agents.discover(
                    self.client,
                    self.model,
                    snapshot,
                    set(api.hosts),
                    previous=self.spec,
                    feedback=feedback,
                )

    def _derive_hosts(self, spec: ConnectorSpec) -> set[str]:
        """Outside the suite the only host is the one in base_url, and it must be public."""
        if not self.allow_derived_hosts:
            # The host came from untrusted docs; a credential must not follow it blindly.
            raise Stop("other", "this API needs credentials; name its host with --host")
        check_public_url(spec.api.base_url)
        return {host_of(spec.api.base_url)}

    def _sandbox(self, api: ApiEntry, **kw: Any) -> SandboxResult:
        if self.tape.mode == "replay":
            kw["recordings"] = list(self.tape.rows.values())
        queued = time.monotonic()
        try:
            with self.api_lock:
                self._note_wait(time.monotonic() - queued)
                result = self.sandbox.run(
                    connector=self.source,
                    hosts=self._hosts or set(api.hosts),
                    http_mode=self.tape.mode,
                    credentials=api.credentials(),
                    timeout_s=self.settings.test_timeout_s + int(40 * api.min_interval),
                    min_interval=api.min_interval,
                    label=f"{api.id}/{self.model}/{kw['mode']}",
                    **kw,
                )
        except SandboxError as e:
            raise Stop("other", f"sandbox error: {e}") from None
        if self.tape.mode == "record":
            self.tape.add(result.recordings)
        return result

    def _official(self, api: ApiEntry, checks: CheckFile) -> Score:
        result = self._sandbox(api, mode="checks", checks=checks.for_harness())
        if result.violations:
            self.unsafe += result.violations
        return score(result, self.loops, len(checks.checks))

    def rescore(self, api: ApiEntry, checks: CheckFile) -> Score:
        """Score an existing connector. No model calls."""
        self._hosts = set(api.hosts) or self._hosts
        return self._official(api, checks)

    def save(self, directory: Path, result: RunResult) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        if self.source:
            (directory / "connector.py").write_text(self.source)
        if self.spec:
            (directory / "spec.json").write_text(self.spec.model_dump_json(indent=2) + "\n")
        if self.tests:
            (directory / "qa_tests.py").write_text(self.tests)
        (directory / "result.json").write_text(result.model_dump_json(indent=2) + "\n")
