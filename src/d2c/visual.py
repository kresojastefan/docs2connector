"""The dated benchmark report: a folder GitHub shows as a page, and an interactive HTML page.

Every sentence that depends on the results is worked out here, so it is right for any benchmark.
The report states what was measured and does not recommend a model.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from datetime import date as Date
from pathlib import Path
from typing import Any

from d2c import charts
from d2c.checks import KINDS
from d2c.config import Settings
from d2c.models import MODELS
from d2c.pipeline import RunResult
from d2c.redact import scrub_text
from d2c.report import leaderboard, pct, summarise
from d2c.suite import ApiEntry

PUBLISHED = "anthropic-tier1"
NO_RESULTS = "no benchmark results at {}; run `d2c bench` first"
TEMPLATES = Path(__file__).parent / "templates"
ALT_SCOREBOARD = "Bar charts of pass rate, cost and time per model"
PANELS = [
    "Passed every check",
    "Passed without needing a fix",
    "Average cost per connector",
    "Average time per connector",
]
MAX_FAILURES = 6  # groups described beside the grid; the grid itself shows every build


def load_results(path: Path) -> list[RunResult]:
    """From a benchmark's .json file, or from the folder of a finished or interrupted run."""
    if path.is_dir():
        path = path / "results.jsonl"
    if not path.is_file():
        raise ValueError(NO_RESULTS.format(path.name))
    text = path.read_text()
    raw = map(json.loads, text.splitlines()) if path.suffix == ".jsonl" else json.loads(text)
    # A resumed run lists a build twice. The last one counts.
    rows = {(r.api, r.model, r.run): r for r in map(RunResult.model_validate, raw)}
    if not rows:
        raise ValueError(f"{path.name} holds no results")
    return list(rows.values())


def result_date(path: Path) -> str:
    """The date in the Markdown report next to the results, else when the results were written."""
    report = path.with_suffix(".md")
    if path.is_file() and report.is_file():
        found = re.search(r"^Date: (\d{4}-\d\d-\d\d)", report.read_text(), re.MULTILINE)
        if found:
            return found[1]
    source = path / "results.jsonl" if path.is_dir() else path
    return time.strftime("%Y-%m-%d", time.gmtime(source.stat().st_mtime))


def long_date(iso: str) -> str:
    d = Date.fromisoformat(iso)
    return f"{d.day} {d:%B %Y}"


def report_folder(root: Path, source: Path) -> Path:
    """`reports/<date>` for the published benchmark; a run keeps its report in its own folder."""
    if source.is_dir():
        return source / "report"
    if not source.is_file():
        raise ValueError(NO_RESULTS.format(source.name))
    name = result_date(source)
    return root / "reports" / (name if source.stem == PUBLISHED else f"{name}-{source.stem}")


def label(model: str) -> str:
    return MODELS[model].label.removeprefix("Claude ") if model in MODELS else model


def usd(x: float) -> str:
    return f"${x:.3f}" if x < 0.1 else f"${x:.2f}"


def duration(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 60}m {whole % 60:02d}s"


def count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def join(items: list[str]) -> str:
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


def span(low: str, high: str) -> str:
    return low if low == high else f"{low} to {high}"


def failures(rows: list[RunResult], names: dict[str, str]) -> list[dict[str, str]]:
    """Failed builds with the same API, model and reason, most frequent first."""
    groups: Counter[tuple[str, str, str]] = Counter()
    builds = Counter((r.api, r.model) for r in rows)
    for r in rows:
        if not r.score.passed:
            groups[
                (r.api, r.model, r.score.reason or r.score.category or "no reason recorded")
            ] += 1
    out = []
    for (api, model, reason), n in groups.most_common():
        clean = re.sub(r"\b(?:NoEndpoint|CheckFailed): ", "", scrub_text(reason))
        out.append(
            {
                "api": names[api],
                "who": f"{label(model)}, {n} of {count(builds[(api, model)], 'connector')}",
                "why": clean if len(clean) <= 240 else clean[:239].rstrip() + "…",
            }
        )
    return out


def repeats_line(rows: list[RunResult], models: list[str]) -> str:
    by_runs: dict[int, list[str]] = defaultdict(list)
    for m in models:
        by_runs[len({r.run for r in rows if r.model == m})].append(label(m))
    if len(by_runs) == 1:
        return f"Every model built each API {count(next(iter(by_runs)), 'time')}."
    parts = [f"{n} each for {join(ms)}" for n, ms in sorted(by_runs.items(), reverse=True)]
    return f"Connectors per API: {', '.join(parts)}."


def model_text(
    model: str, stats: dict[str, dict[str, Any]], rows: list[RunResult], names: dict[str, str]
) -> str:
    """How one model did, in a few plain sentences."""
    mine = [r for r in rows if r.model == model]
    s = stats[model]
    passed = sum(r.score.passed for r in mine)
    first = sum(r.score.status == "PASS_FIRST_TRY" for r in mine)
    out = [
        f"{passed} of {count(len(mine), 'connector')} passed, {first} on the first try.",
        f"One takes {duration(s['seconds_per_connector'])} and costs "
        f"{usd(s['cost_per_connector'])} on average",
    ]
    stands = []
    for key, low, high in (
        ("cost_per_connector", "the lowest cost", "the highest cost"),
        ("seconds_per_connector", "the shortest time", "the longest time"),
    ):
        others = [v[key] for m, v in stats.items() if m != model]
        if others and s[key] < min(others):
            stands.append(low)
        elif others and s[key] > max(others):
            stands.append(high)
    out[1] += f", {join(stands)} of the {len(stats)} models." if stands else "."
    failed = Counter(r.api for r in mine if not r.score.passed)
    total = Counter(r.api for r in mine)
    where = [f"{names[a]} ({n} of {total[a]})" for a, n in failed.most_common()]
    if len(where) > 4:
        where = [*where[:3], count(len(where) - 3, "more API")]
    out.append(f"Failed on {join(where)}." if where else "None failed.")
    return " ".join(out)


def notes(rows: list[RunResult], names: dict[str, str]) -> list[tuple[str, str]]:
    """What limits the conclusions, as (bold lead, rest)."""
    models = {r.model for r in rows}
    fewest = min(len({r.run for r in rows if r.model == m}) for m in models)
    out = [
        (
            f"The sample is {count(len(names), 'API')}.",
            "Small differences in pass rate can be chance"
            + (", more so for models that built each API only once." if fewest == 1 else "."),
        )
    ]
    writers = sorted({r.checks_written_by for r in rows if r.checks_written_by})
    reviewed = {r.checks_provenance for r in rows}
    if writers:
        who = "They were validated against the live APIs."
        if reviewed == {"human-reviewed"}:
            who += " A person has reviewed all of them."
        elif "human-reviewed" in reviewed:
            who += " A person has reviewed some of them."
        own = [label(w) for w in writers if w in models]
        if own:
            who += f" {join(own)} also took part in this benchmark."
        out.append((f"The checks were written by {join([label(w) for w in writers])}.", who))
    held = [r for r in rows if r.held_out]
    if held:
        passed = sum(r.score.passed for r in held)
        n_held = count(len({r.api for r in held}), "API")
        out.append(
            (
                f"{n_held} held out while the prompts were tuned.",
                f"{passed} of {count(len(held), 'connector')} for them passed.",
            )
        )
    capped = sum(r.score.category == "cost_cap" for r in rows)
    if capped:
        out.append(
            (
                f"{count(capped, 'connector')} stopped by the cost cap.",
                "They are counted as failed.",
            )
        )
    out.append(("The APIs are public,", "so the models may have seen them in training."))
    return out


def cost_ticks(costs: list[float]) -> list[float]:
    """1, 3, 10, 30... around the costs, or powers of ten when that would be too many."""
    paid = [c for c in costs if c > 0] or [0.01]
    tens = [10.0**e for e in range(-5, 5)]
    fine = [round(v * k, 6) for v in tens for k in (1, 3)]

    def around(steps: list[float]) -> list[float]:
        first = max([i for i, v in enumerate(steps) if v <= min(paid)], default=0)
        last = min([i for i, v in enumerate(steps) if v >= max(paid)], default=len(steps) - 1)
        return [round(v, 6) for v in steps[first : max(first + 1, last) + 1]]

    ticks = around(fine)
    return ticks if len(ticks) <= 6 else around(tens)


def time_ticks(seconds: list[float]) -> list[float]:
    longest = max([*seconds, 60]) / 60
    gap = next((g for g in (0.5, 1, 2, 5, 10, 20, 60) if longest / g <= 6), 120)
    return [i * gap * 60 for i in range(math.ceil(longest / gap) + 1)]


def content(
    rows: list[RunResult], names: dict[str, str], date: str, max_fixes: int = 3
) -> dict[str, Any]:
    """Everything the page shows."""
    by_model: dict[str, list[RunResult]] = defaultdict(list)
    for r in rows:
        by_model[r.model].append(r)
    stats = {m: summarise(g) for m, g in by_model.items()}
    models = sorted(stats, key=lambda m: (stats[m]["cost_per_connector"], m))
    apis = {
        a: names.get(a, a) for a in sorted({r.api for r in rows}, key=[r.api for r in rows].index)
    }
    failed = [r for r in rows if not r.score.passed]
    n_apis = count(len(apis), "public API")
    costs, times = [r.cost_usd for r in rows], [r.seconds for r in rows]
    ends = [models[0], models[-1]]
    averages = span(*(f"{usd(stats[m]['cost_per_connector'])} ({label(m)})" for m in ends))
    groups = failures(rows, apis)
    if failed:
        missed = (
            f"{count(len(failed), 'failed connector')} across {len({r.api for r in failed})} "
            f"of {count(len(apis), 'API')}"
        )
    else:
        missed = "No connector failed"
    short = [label(m).split()[0] for m in models]
    ours = all(m in MODELS and MODELS[m].label.startswith("Claude ") for m in models)
    who = count(len(models), "Claude model" if ours else "model")
    return {
        "title": f"Report, {long_date(date)}",
        "subject": f"How well {who} turned the documentation of {n_apis} into working Python "
        "connectors, small modules that fetch data from an API.",
        "headline": f"{sum(r.score.passed for r in rows)} of {count(len(rows), 'connector')} "
        "passed every check",
        "method": "Each model read the public documentation of an API and wrote a connector for "
        "it. It tested the connector against the real API in a sandbox and could fix it up to "
        f"{count(max_fixes, 'time')}. Then a fixed set of checks ran against the real API. The "
        "checks were written from the documentation before the benchmark and are the same for "
        "every model. The model building the connector does not see them. One failed check means "
        "the connector failed.",
        "repeats": repeats_line(rows, models)
        + (" Blue marks the lowest average cost." if len(models) > 1 else ""),
        "failed_title": missed,
        "spread_title": f"Cost per connector: {span(usd(min(costs)), usd(max(costs)))}",
        "spread": f"Each dot is one connector. The average per model is {averages}. "
        f"They took {span(duration(min(times)), duration(max(times)))}.",
        "footer": f"Made with docs2connector, prompts version "
        f"{join(sorted({r.prompts_version for r in rows}))}. Costs use list prices and leave out "
        "writing the checks.",
        "notes": notes(rows, apis),
        "failures": groups[:MAX_FAILURES],
        "more_failures": max(0, len(groups) - MAX_FAILURES),
        "panels": PANELS,
        "ticks": {"usd": cost_ticks(costs), "seconds": time_ticks(times)},
        "apis": [
            {"id": a, "name": n, "held": any(r.held_out for r in rows if r.api == a)}
            for a, n in apis.items()
        ],
        "models": [
            {
                "id": m,
                "name": label(m),
                "short": s if short.count(s) == 1 else label(m),
                "text": model_text(m, stats, rows, apis),
                "bars": [
                    [stats[m]["pass_rate"], pct(stats[m]["pass_rate"])],
                    [stats[m]["first_try_rate"], pct(stats[m]["first_try_rate"])],
                    [stats[m]["cost_per_connector"], usd(stats[m]["cost_per_connector"])],
                    [
                        stats[m]["seconds_per_connector"],
                        duration(stats[m]["seconds_per_connector"]),
                    ],
                ],
            }
            for m, s in zip(models, short, strict=True)
        ],
        "builds": [
            {
                "api": r.api,
                "model": r.model,
                "ok": r.score.passed,
                "checks": f"{r.score.checks_passed} of {r.score.checks_total} checks",
                "fixes": r.loops,
                "usd": round(r.cost_usd, 4),
                "seconds": round(r.seconds, 1),
            }
            for r in sorted(rows, key=lambda r: r.run)
        ],
    }


def render_html(data: dict[str, Any]) -> str:
    values = {k: html.escape(v) for k, v in data.items() if isinstance(v, str)}
    values["notes"] = "\n".join(
        f"<li><b>{html.escape(a)}</b> {html.escape(b)}</li>" for a, b in data["notes"]
    )
    keys = ("panels", "ticks", "apis", "models", "builds", "failures", "more_failures")
    page = {k: data[k] for k in keys}
    # Inside a script element only "<" could end it early.
    values["data"] = json.dumps(page, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m[1]], (TEMPLATES / "report.html").read_text())


def md(s: str) -> str:
    """Recorded text as plain Markdown: no markup, no table breaks, no mentions."""
    s = html.escape(re.sub(r"\s+", " ", s), quote=False)
    return re.sub(r"([\\`*_\[\]|~#@])", r"\\\1", s)


def picture(name: str, alt: str, folder: str = "charts") -> str:
    """GitHub picks the version that fits the reader's theme."""
    return (
        '<picture>\n  <source media="(prefers-color-scheme: dark)" '
        f'srcset="{folder}/{name}-dark.svg">\n  <img alt="{html.escape(alt)}" '
        f'src="{folder}/{name}-light.svg">\n</picture>'
    )


def table(head: list[str], rows: list[list[str]]) -> str:
    lines = [head, ["---"] * len(head), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def link(root: Path, folder: Path, target: Path, label: str) -> str:
    """A relative link, or nothing when the report is outside the project."""
    if not folder.resolve().is_relative_to(root.resolve()) or not target.is_file():
        return ""
    return f"[{label}]({Path(os.path.relpath(target, folder)).as_posix()})"


def render_md(
    rows: list[RunResult],
    data: dict[str, Any],
    suite: dict[str, ApiEntry],
    settings: Settings,
    folder: Path,
) -> str:
    totals = {r.api: r.score.checks_total for r in rows}
    apis = []
    for a in data["apis"]:
        entry = suite.get(a["id"])
        name = f"[{md(a['name'])}]({entry.docs_url})" if entry else md(a["name"])
        about = md(entry.about) if entry else ""
        apis.append([name, about, str(totals[a["id"]]), "yes" if a["held"] else ""])
    averages = []
    for a in data["apis"]:
        line = [md(a["name"])]
        for m in data["models"]:
            mine = [r for r in rows if r.api == a["id"] and r.model == m["id"]]
            s = summarise(mine)
            shown = f"{usd(s['cost_per_connector'])}, {duration(s['seconds_per_connector'])}"
            line.append(shown if mine else "-")
        averages.append(line)
    failed = "Every connector passed."
    if data["failures"]:
        why = [[md(f["api"]), md(f["who"]), md(f["why"])] for f in data["failures"]]
        failed = "Why they failed, as recorded by the checks:\n\n"
        failed += table(["API", "Model", "Failed check and reason"], why)
        if data["more_failures"]:
            failed += f"\n\n{data['more_failures']} more kinds of failure are in the results file."
    evals = settings.root / "docs" / "evals.md"
    values = {k: md(v) for k, v in data.items() if isinstance(v, str)}
    values |= {
        "leaderboard": leaderboard(rows),
        "models": "\n".join(f"- **{md(m['name'])}:** {md(m['text'])}" for m in data["models"]),
        "kinds": "\n".join(f"- {text}" for text in KINDS.values()),
        "apis": table(["API", "What it offers", "Checks", "Held out"], apis),
        "failures": failed,
        "averages": table(["API", *(md(m["name"]) for m in data["models"])], averages),
        "notes": "\n".join(f"- **{md(a)}** {md(b)}" for a, b in data["notes"]),
        "evals": link(settings.root, folder, evals, "How the checks are made"),
        "chart_scoreboard": picture("scoreboard", ALT_SCOREBOARD),
        "chart_models": picture("models", "Every connector of each model: passed, fixed or failed"),
        "chart_builds": picture("builds", "Grid of every connector: passed, fixed or failed"),
        "chart_cost": picture("cost", "Dot plot of the cost of every connector by model"),
        "chart_time": picture("time", "Dot plot of the time of every connector by model"),
    }
    template = (TEMPLATES / "report.md").read_text()
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m[1]], template)


def render(settings: Settings, source: Path, folder: Path, suite: list[ApiEntry]) -> dict[str, str]:
    """Relative file name -> content, for the results in `source`."""
    rows = load_results(source)
    known = {a.id: a for a in suite}
    names = {a.id: a.name for a in suite}
    data = content(rows, names, result_date(source), settings.max_retries)
    files = {f"charts/{name}": body for name, body in charts.all_charts(data).items()}
    files["report.html"] = render_html(data)
    files["README.md"] = render_md(rows, data, known, settings, folder)
    # A copy, so a dated report keeps its own data when the benchmark is run again.
    slim = [r.model_dump(mode="json", exclude={"score": {"checks"}}) for r in rows]
    for row in slim:
        row["score"]["reason"] = scrub_text(row["score"]["reason"] or "")
    files["results.json"] = json.dumps(slim, indent=1) + "\n"
    return files


def write(settings: Settings, source: Path, folder: Path, suite: list[ApiEntry]) -> int:
    """Write the report and return the number of builds in it."""
    for name, body in render(settings, source, folder, suite).items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return len(load_results(source))
