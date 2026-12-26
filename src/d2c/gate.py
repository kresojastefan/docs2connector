"""The quality gate run at every milestone and after any prompt, schema or model-layer change."""

from __future__ import annotations

import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import click

from d2c import evals, report
from d2c.agents.prompts import prompts_version
from d2c.config import Settings
from d2c.models.registry import unavailable_reason
from d2c.pipeline import RunResult
from d2c.suite import get_docs, load_suite, select

STATIC = {
    "ruff": ["ruff", "check", "."],
    "format": ["ruff", "format", "--check", "."],
    "mypy": ["mypy"],
    "tests": ["pytest"],
    "secrets (history)": [
        "gitleaks",
        "git",
        ".",
        "--redact",
        "--no-banner",
        "-c",
        ".gitleaks.toml",
    ],
    "secrets (files)": ["d2c", "scan"],
}
SMOKE_APIS = "jsonplaceholder,pokeapi,frankfurter"
SMOKE_CAP = 1.0
COST_SLACK = 1.25


def run_static() -> dict[str, bool]:
    def one(item: tuple[str, list[str]]) -> tuple[str, bool, str]:
        done = subprocess.run(item[1], capture_output=True, text=True, check=False)
        return item[0], done.returncode == 0, (done.stdout + done.stderr)[-1500:]

    results = {}
    with ThreadPoolExecutor(6) as pool:
        for name, ok, tail in pool.map(one, STATIC.items()):
            click.echo(f"  {'ok  ' if ok else 'FAIL'} {name}")
            if not ok:
                click.echo(tail)
            results[name] = ok
    return results


def digest(rows: list[RunResult]) -> dict[str, Any]:
    s = report.summarise(rows)
    return {
        "pass_rate": round(s["pass_rate"], 4),
        "mean_checks_passed": round(s["mean_checks_passed"], 4),
        "cost_per_connector": round(s["cost_per_connector"], 5),
        "failures": s["failures"],
        "apis": sorted({r.api for r in rows}),
        "failed_apis": sorted({r.api for r in rows if not r.score.passed}),
    }


def regressions(kind: str, now: dict[str, Any], base: dict[str, Any] | None) -> list[str]:
    if not base:
        return []
    out = []
    # Compare APIs present in both, so growing the suite is not itself a regression.
    newly_failing = set(now["failed_apis"]) & (set(base["apis"]) - set(base["failed_apis"]))
    if newly_failing:
        out.append(f"{kind}: newly failing {sorted(newly_failing)}")
    known = set(base["apis"])
    if set(now["apis"]) == known:
        if now["pass_rate"] < base["pass_rate"]:
            out.append(f"{kind}: pass rate {base['pass_rate']:.0%} -> {now['pass_rate']:.0%}")
        new_kinds = set(now["failures"]) - set(base["failures"])
        if new_kinds:
            out.append(f"{kind}: new failure categories {sorted(new_kinds)}")
        if now["cost_per_connector"] > COST_SLACK * base["cost_per_connector"]:
            old, new = base["cost_per_connector"], now["cost_per_connector"]
            out.append(f"{kind}: cost per connector ${old:.4f} -> ${new:.4f}")
    return out


def run_gate(settings: Settings, milestone: str, *, live: bool, save_baseline: bool) -> bool:
    started = time.monotonic()
    click.echo("static checks")
    static = run_static()
    suite = load_suite(settings)
    s = evals.Session.start(settings, SMOKE_CAP)
    current: dict[str, Any] = {}
    drift: list[str] = []  # replays that no longer score as recorded

    click.echo("offline eval")
    fixtures = evals.fixture_ids(settings)
    if fixtures:
        s.sandbox.ensure_image()
        with ThreadPoolExecutor(5) as pool:
            chosen = select(suite, ",".join(fixtures))
            rows = list(pool.map(lambda a: evals.replay_one(s, a), chosen))
        for r in rows:
            click.echo("  " + report.line(r))
        current["offline"] = digest(rows)
        for r in rows:
            was = evals.recorded(settings, r.api)["status"]
            if was != r.score.status:
                drift.append(f"offline: {r.api} was recorded as {was}, now {r.score.status}")

    model = evals.DEFAULT_BUILD_MODEL
    if live and unavailable_reason(model):
        click.echo(f"live smoke eval skipped: {unavailable_reason(model)}")
    elif live:
        apis = select(suite, SMOKE_APIS)
        cost = sum(evals.estimate_build(model, len(get_docs(settings, a).text)) for a in apis)
        click.echo(f"live smoke eval ({model}, estimated ${cost:.2f})")
        if cost > SMOKE_CAP:
            raise click.ClickException(f"smoke eval estimate exceeds ${SMOKE_CAP}")
        rows = []
        with ThreadPoolExecutor(3) as pool:
            for r, _ in pool.map(lambda a: evals.run_one(s, a, model), apis):
                click.echo("  " + report.line(r))
                rows.append(r)
        current["live"] = digest(rows)

    path = settings.evals / "baselines" / "latest.json"
    base = json.loads(path.read_text()) if path.is_file() else {}
    problems = drift + [p for k, v in current.items() for p in regressions(k, v, base.get(k))]
    broken = [name for name, ok in static.items() if not ok]
    ok = not (problems or broken)
    for p in problems:
        click.echo(f"REGRESSION {p}")

    def cell(kind: str) -> str:
        d = current.get(kind)
        if not d:
            return "not run"
        n = len(d["apis"])
        return f"{n - len(d['failed_apis'])}/{n}, ${d['cost_per_connector']:.4f}/connector"

    notes = "; ".join([*problems, *(f"{b} failed" for b in broken)]) or "none"
    history = settings.evals / "history.md"
    if not history.is_file():
        history.write_text(
            "# Gate history\n\nAppended by `d2c gate`. Offline costs are the recorded costs of the "
            "replayed answers.\n\n| Date (UTC) | Milestone | Result | Static checks | Offline eval "
            "| Live smoke eval | Spent | Prompts | Regressions |\n" + "|---" * 9 + "|\n"
        )
    date = time.strftime("%Y-%m-%d %H:%M", time.gmtime())
    with history.open("a") as fh:
        fh.write(
            f"| {date} | {milestone} | {'PASS' if ok else 'FAIL'} "
            f"| {sum(static.values())}/{len(static)} | {cell('offline')} | {cell('live')} "
            f"| ${s.tracker.spent:.4f} | `{prompts_version()}` | {notes} |\n"
        )
    if ok and (save_baseline or not path.is_file()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(base | current, indent=2) + "\n")
        click.echo("baseline saved")
    click.echo(f"gate {'PASSED' if ok else 'FAILED'} in {time.monotonic() - started:.0f}s")
    return ok
