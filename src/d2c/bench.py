"""The multi-model benchmark."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import click
import yaml

from d2c import evals, readme, report, visual
from d2c.agents.prompts import prompts_version
from d2c.checks import load_checks
from d2c.config import Settings
from d2c.models.registry import resolve, unavailable_reason
from d2c.pipeline import RunResult
from d2c.suite import ApiEntry, get_docs, load_suite


@dataclass(frozen=True)
class Entry:
    model: str
    runs: int


def load_profile(settings: Settings, name: str) -> list[Entry]:
    path = settings.root / "bench_profiles.yaml"
    profiles = yaml.safe_load(path.read_text())
    if name not in profiles:
        raise ValueError(f"unknown profile {name!r}; known: {', '.join(profiles)}")
    return [Entry(m["id"], int(m.get("runs", 3))) for m in profiles[name]["models"]]


def available(entries: list[Entry]) -> list[Entry]:
    keep = []
    for e in entries:
        reason = unavailable_reason(e.model)
        if reason:
            click.echo(f"skipping {e.model}: {reason}")
        else:
            keep.append(e)
    return keep


def estimate(settings: Settings, entries: list[Entry], apis: list[ApiEntry]) -> float:
    total = 0.0
    chars = {a.id: len(get_docs(settings, a).text) for a in apis}
    for e in entries:
        cost = e.runs * sum(evals.estimate_build(e.model, chars[a.id]) for a in apis)
        click.echo(f"  {e.model:<20} {len(apis)} APIs x {e.runs} run(s)  ~${cost:.2f}")
        total += cost
    return total


def run_bench(
    s: evals.Session, entries: list[Entry], apis: list[ApiEntry], out: Path, workers: int
) -> list[RunResult]:
    """Results are appended as they finish, so an interrupted run keeps what it has.

    Model answers are cached, so running the same command again resumes without paying twice.
    """
    out.mkdir(parents=True, exist_ok=True)
    log = out / "results.jsonl"

    def job(api: ApiEntry, model: str, n: int) -> RunResult:
        return evals.run_one(s, api, model, run=n, out=out)[0]

    def done(r: RunResult) -> None:
        with log.open("a") as fh:
            fh.write(r.model_dump_json() + "\n")
        click.echo(report.line(r))

    # API by API across models, so workers rarely wait for the same API.
    most = max(e.runs for e in entries)
    jobs = [
        partial(job, api, e.model, n)
        for n in range(most)
        for e in entries
        if n < e.runs
        for api in apis
    ]
    return evals.parallel(jobs, workers, done)


def write_report(
    settings: Settings, rows: list[RunResult], *, profile: str, tier: int, spent: float
) -> Path:
    provenance = sorted({r.checks_provenance for r in rows})
    writers = sorted({r.checks_written_by for r in rows})
    review = "Official checks were auto-generated and validated against the live APIs."
    if provenance == ["human-reviewed"]:
        review += " A person has reviewed all of them."
    elif "human-reviewed" in provenance:
        review += " A person has reviewed some of them."
    date = time.strftime("%Y-%m-%d", time.gmtime())
    capped = [r for r in rows if r.score.category == "cost_cap"]
    text = "\n".join(
        [
            f"# Benchmark: profile `{profile}`, tier {tier}",
            "",
            f"Date: {date}. Prompts version: `{prompts_version()}`. "
            f"Checks written by: {', '.join(f'`{w}`' for w in writers)}. {review}",
            "",
            report.leaderboard(rows),
            "",
            "Passed means every official check passed, at the first try or within the retry cap. "
            "± is the standard deviation of the pass rate between repeats.",
            "",
            "## Per API",
            "",
            report.matrix(rows),
            "",
            "`pass*` needed at least one QA retry. Comma-separated values are repeats.",
            "",
            f"Total nominal model cost: ${sum(r.cost_usd for r in rows):.2f}.",
            *([f"\n{len(capped)} runs were stopped by the cost cap."] if capped else []),
            "",
        ]
    )
    folder = settings.root / "benchmarks"
    folder.mkdir(exist_ok=True)
    stem = f"{profile}-tier{tier}"
    (folder / f"{stem}.md").write_text(text)
    slim = [r.model_dump(exclude={"score": {"checks"}}) for r in rows]
    (folder / f"{stem}.json").write_text(json.dumps(slim, indent=1) + "\n")
    results = folder / f"{stem}.json"
    dated = visual.report_folder(settings.root, results)
    visual.write(settings, results, dated, load_suite(settings))
    if (settings.root / "README.md").is_file() and profile != "custom":
        readme.update(settings.root)
    return folder / f"{stem}.md"


def parse_models(models: str, runs: int | None) -> list[Entry]:
    return [Entry(resolve(m.strip()), runs or 3) for m in models.split(",") if m.strip()]


def require_checks(settings: Settings, apis: list[ApiEntry]) -> None:
    missing = [a.id for a in apis if load_checks(settings.checks, a.id) is None]
    if missing:
        raise ValueError(
            f"no frozen checks for {', '.join(missing)}; run `d2c checks regenerate` first"
        )
