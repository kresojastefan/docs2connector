"""Aggregation and tables for eval and benchmark results."""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import mean, pstdev
from typing import Any

from d2c.models import MODELS
from d2c.pipeline import RunResult


def _rate(rows: list[RunResult], ok: Any) -> float:
    return sum(bool(ok(r)) for r in rows) / len(rows) if rows else 0.0


def checks_share(r: RunResult) -> float:
    return r.score.checks_passed / r.score.checks_total if r.score.checks_total else 0.0


def summarise(rows: list[RunResult]) -> dict[str, Any]:
    """Headline metrics for a group of runs."""
    held = [r for r in rows if r.held_out]
    by_run: dict[int, list[RunResult]] = defaultdict(list)
    for r in rows:
        by_run[r.run].append(r)
    rates = [_rate(g, lambda r: r.score.passed) for g in by_run.values()]
    return {
        "runs": len(rows),
        "apis": len({r.api for r in rows}),
        "repeats": len(by_run),
        "pass_rate": _rate(rows, lambda r: r.score.passed),
        "pass_rate_stdev": pstdev(rates) if len(rates) > 1 else None,
        "first_try_rate": _rate(rows, lambda r: r.score.status == "PASS_FIRST_TRY"),
        "mean_checks_passed": mean(checks_share(r) for r in rows) if rows else 0.0,
        "held_out_pass_rate": _rate(held, lambda r: r.score.passed) if held else None,
        "cost_per_connector": mean(r.cost_usd for r in rows) if rows else 0.0,
        "seconds_per_connector": mean(r.seconds for r in rows) if rows else 0.0,
        "failures": dict(Counter(r.score.category for r in rows if r.score.category)),
    }


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def leaderboard(rows: list[RunResult]) -> str:
    groups: dict[str, list[RunResult]] = defaultdict(list)
    for r in rows:
        groups[r.model].append(r)
    table = [(m, summarise(g)) for m, g in groups.items()]
    table.sort(key=lambda t: (-t[1]["pass_rate"], t[1]["cost_per_connector"]))
    out = [
        "| Model | Passed | First try | Checks passed | Held-out passed | Cost / connector "
        "| Time / connector | Runs |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for model, s in table:
        label = MODELS[model].label if model in MODELS else model
        spread = f" ± {100 * s['pass_rate_stdev']:.0f}" if s["pass_rate_stdev"] is not None else ""
        out.append(
            f"| {label} (`{model}`) | {pct(s['pass_rate'])}{spread} | {pct(s['first_try_rate'])} "
            f"| {pct(s['mean_checks_passed'])} | {pct(s['held_out_pass_rate'])} "
            f"| ${s['cost_per_connector']:.3f} | {s['seconds_per_connector']:.0f}s "
            f"| {s['apis']} APIs x {s['repeats']} |"
        )
    return "\n".join(out)


SHORT = {
    "PASS_FIRST_TRY": "pass",
    "PASS_AFTER_RETRIES": "pass*",
    "PARTIAL": "partial",
    "FAIL": "fail",
}


def matrix(rows: list[RunResult]) -> str:
    models = list(dict.fromkeys(r.model for r in rows))
    cells: dict[tuple[str, str], list[str]] = defaultdict(list)
    held = {r.api for r in rows if r.held_out}
    for r in sorted(rows, key=lambda r: r.run):
        text = SHORT[r.score.status]
        if not r.score.passed:
            text += f" {r.score.checks_passed}/{r.score.checks_total} ({r.score.category})"
        cells[(r.api, r.model)].append(text)
    names = [MODELS[m].label if m in MODELS else m for m in models]
    out = ["| API | " + " | ".join(names) + " |", "|---" * (len(models) + 1) + "|"]
    for api in dict.fromkeys(r.api for r in rows):
        mark = " (held out)" if api in held else ""
        row = [", ".join(cells[(api, m)]) or "-" for m in models]
        out.append(f"| {api}{mark} | " + " | ".join(row) + " |")
    return "\n".join(out)


def line(r: RunResult) -> str:
    text = (
        f"{r.api:<16} {r.model:<18} run {r.run}  {r.score.status:<18} "
        f"{r.score.checks_passed}/{r.score.checks_total} checks  loops {r.loops}  "
        f"${r.cost_usd:.4f}  {r.seconds:.0f}s"
    )
    if not r.score.passed:
        text += f"\n    {r.score.category}: {r.score.reason[:300]}"
    return text
