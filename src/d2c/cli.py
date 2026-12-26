from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import click
import httpx

from d2c import __version__, evals, report
from d2c.agents.prompts import prompts_version
from d2c.config import Settings, load_env
from d2c.cost import CostCapExceeded, ledger_total
from d2c.models import ModelError
from d2c.models.registry import resolve, unavailable_reason
from d2c.netguard import BlockedURL, host_of
from d2c.pipeline import Pipeline, RunResult, Stop
from d2c.redact import scrub_text
from d2c.sandbox import SandboxError
from d2c.sandbox.runner import stop_all
from d2c.suite import ApiEntry, adhoc_entry, get_docs, load_suite, select


class SafeGroup(click.Group):
    """Expected errors become one clean, scrubbed line instead of a traceback."""

    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except (
            ModelError,
            SandboxError,
            Stop,
            CostCapExceeded,
            BlockedURL,
            httpx.HTTPError,
            FileNotFoundError,
            ValueError,
        ) as e:
            raise click.ClickException(scrub_text(str(e))) from None
        except (click.ClickException, click.Abort, click.exceptions.Exit):
            raise
        except Exception:  # a bug: show the traceback, but not the secrets that may be in it
            raise click.ClickException(scrub_text(traceback.format_exc())) from None


def _clean_up_when_stopped() -> None:
    """A closed terminal or a cancelled job must not leave generated code running."""

    def end(number: int, _: object) -> None:
        stop_all()
        os._exit(128 + number)

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):  # Windows has no SIGHUP
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) == signal.SIG_DFL:
                signal.signal(number, end)


@click.group(cls=SafeGroup)
@click.version_option(__version__, prog_name="d2c")
@click.option("-v", "--verbose", is_flag=True, help="Show progress logs.")
@click.pass_context
def main(ctx: click.Context, verbose: bool) -> None:
    """Turn API documentation into working, independently tested connectors."""
    load_env()
    _clean_up_when_stopped()
    level = logging.INFO if verbose else logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("anthropic").setLevel(logging.WARNING)
    ctx.obj = Settings()


def need_model(model: str) -> str:
    model = resolve(model)
    reason = unavailable_reason(model)
    if reason:
        raise click.ClickException(f"{model} cannot be used: {reason}")
    return model


def runnable(apis: list[ApiEntry]) -> list[ApiEntry]:
    keep = []
    for api in apis:
        reason = api.skip_reason()
        if reason:
            click.echo(f"skipping {api.id}: {reason}")
        else:
            keep.append(api)
    return keep


def show(r: RunResult) -> None:
    click.echo(report.line(r))


@main.command()
@click.argument("docs_url")
@click.option("--name", help="Short name for the API (default: from the URL).")
@click.option("--model", default=evals.DEFAULT_BUILD_MODEL, show_default=True)
@click.option("--examiner-model", default=evals.DEFAULT_EXAMINER_MODEL, show_default=True)
@click.option("--host", "hosts", multiple=True, help="API host the sandbox may reach. Repeatable.")
@click.option("--env", "env", multiple=True, help="Env var NAME holding a credential. Repeatable.")
@click.option("--out", type=click.Path(path_type=Path), help="Default: ./connectors/<name>")
@click.option("--require-review", is_flag=True, help="Pause until you have reviewed the checks.")
@click.option("--cost-cap", type=float, default=2.0, show_default=True, help="USD for this build.")
@click.option("--dry-run", is_flag=True, help="Estimate the cost and stop.")
@click.pass_obj
def build(
    settings: Settings,
    docs_url: str,
    name: str | None,
    model: str,
    examiner_model: str,
    hosts: tuple[str, ...],
    env: tuple[str, ...],
    out: Path | None,
    require_review: bool,
    cost_cap: float,
    dry_run: bool,
) -> None:
    """Build and score a connector from a documentation URL (or the id of a suite API)."""
    known = {a.id: a for a in load_suite(settings)} if _in_checkout(settings) else {}
    api = known.get(docs_url) or adhoc_entry(docs_url, name, list(hosts), list(env))
    if api.env_vars and not api.hosts:
        raise click.UsageError("--env needs --host, so the credential only goes to a host you name")
    reason = api.skip_reason()
    if reason:
        raise click.ClickException(reason)
    click.echo(f"[1/4] reading docs: {api.docs_url}")
    snapshot = get_docs(settings, api)
    model, examiner_model = resolve(model), resolve(examiner_model)
    cost = evals.estimate_build(model, len(snapshot.text))
    cost += evals.estimate_checks(examiner_model, len(snapshot.text))
    click.echo(f"      {len(snapshot.text):,} characters, estimated cost ${cost:.2f}")
    if dry_run:
        return
    need_model(model)
    need_model(examiner_model)
    s = evals.Session.start(settings, cost_cap)
    if not api.hosts:
        client = evals.ModelClient(s.tracker, settings.llm_cache)
        spec = evals.discover(client, model, snapshot, set())
        api = api.model_copy(update={"hosts": [host_of(spec.api.base_url)]})
        click.echo(f"      API host: {api.hosts[0]}")
    click.echo(f"[2/4] official checks ({examiner_model})")
    checks = evals.ensure_checks(s, api, snapshot, examiner_model)
    click.echo(
        f"      {len(checks.checks)} checks frozen in {short(settings.checks)}/{api.id}.yaml"
    )
    if require_review and checks.provenance != "human-reviewed":
        from d2c.review import review

        if not sys.stdin.isatty():
            click.echo(f"Paused. Run `d2c checks review {api.id}`, then this command again.")
            raise SystemExit(3)
        checks = review(settings, api.id)
    click.echo(f"[3/4] discover, build, test ({model})")
    result, pipe = evals.run_one(s, api, model)
    click.echo("[4/4] official score")
    show(result)
    target = out or settings.connectors / api.id
    if result.score.status == "FAIL":
        target = settings.runs / "failed" / api.id
    publish(target, api, pipe, result, snapshot.sha256)
    click.echo(f"\nconnector: {short(target)}/connector.py")
    cached = ", the rest came from the cache" if s.tracker.spent < s.tracker.nominal else ""
    click.echo(f"spent now: ${s.tracker.spent:.4f}{cached}")
    if not result.score.passed:
        raise SystemExit(1)


def short(path: Path) -> str:
    """Relative to the current folder, so output can be shared without naming the home folder."""
    return str(path.relative_to(Path.cwd())) if path.is_relative_to(Path.cwd()) else str(path)


def _in_checkout(settings: Settings) -> bool:
    return (settings.evals / "suite.yaml").is_file()


def publish(
    target: Path, api: ApiEntry, pipe: Pipeline, result: RunResult, docs_sha256: str
) -> None:
    """Write the files that make up a finished connector."""
    target.mkdir(parents=True, exist_ok=True)
    (target / "connector.py").write_text(pipe.source)
    if pipe.spec:
        (target / "spec.json").write_text(pipe.spec.model_dump_json(indent=2) + "\n")
    meta = {
        "api": api.model_dump(exclude_defaults=True),
        "status": result.score.status,
        "checks": f"{result.score.checks_passed}/{result.score.checks_total}",
        "checks_digest": result.checks_digest,
        "docs_sha256": docs_sha256,
        "checks_provenance": result.checks_provenance,
        "checks_written_by": result.checks_written_by,
        "built_by": result.model,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "retries": result.loops,
        "cost_usd": result.cost_usd,
    }
    (target / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")


@main.command("eval")
@click.option("--apis", help="Comma-separated API ids (default: all of Tier 1).")
@click.option("--tier", type=click.Choice(["1", "2"]), default="1", show_default=True)
@click.option("--model", default=evals.DEFAULT_BUILD_MODEL, show_default=True)
@click.option("--runs", default=1, show_default=True)
@click.option("--offline", is_flag=True, help="Replay recorded fixtures: no keys, no network.")
@click.option("--record", is_flag=True, help="Save scrubbed recordings for --offline.")
@click.option("--cost-cap", type=float, default=2.0, show_default=True)
@click.option("--dry-run", is_flag=True)
@click.option("--workers", default=4, show_default=True)
@click.pass_obj
def eval_cmd(
    settings: Settings,
    apis: str | None,
    tier: str,
    model: str,
    runs: int,
    offline: bool,
    record: bool,
    cost_cap: float,
    dry_run: bool,
    workers: int,
) -> None:
    """Score the pipeline on the suite with one model."""
    suite = load_suite(settings)
    s = evals.Session.start(settings, cost_cap)
    if offline:
        raise SystemExit(0 if run_offline(s, suite, apis, workers) else 1)
    chosen = runnable(select(suite, apis, int(tier)))
    model = resolve(model)
    estimate = 0.0
    for api in chosen:
        estimate += runs * evals.estimate_build(model, len(get_docs(settings, api).text))
    click.echo(f"{len(chosen)} APIs x {runs} with {model}, estimated ${estimate:.2f}")
    if dry_run or not chosen:
        return
    need_model(model)
    out = settings.runs / f"eval-{time.strftime('%Y%m%d-%H%M%S')}"

    def job(api: ApiEntry, n: int) -> RunResult:
        return evals.run_one(s, api, model, run=n, record=record and n == 0, out=out)[0]

    jobs = [partial(job, api, n) for n in range(runs) for api in chosen]
    rows = evals.parallel(jobs, workers, show)
    click.echo(
        "\n" + report.leaderboard(rows) + f"\n\nspent ${s.tracker.spent:.4f}; files in {short(out)}"
    )


def run_offline(s: evals.Session, suite: list[ApiEntry], ids: str | None, workers: int) -> bool:
    """True when every replay scores exactly as it did when it was recorded."""
    have = evals.fixture_ids(s.settings)
    wanted = [i for i in (ids.split(",") if ids else have) if i in have]
    if not wanted:
        raise click.ClickException("no recorded fixtures found")
    s.sandbox.ensure_image()
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(lambda a: evals.replay_one(s, a), select(suite, ",".join(wanted))))
    drift = []
    for r in rows:
        show(r)
        was = evals.recorded(s.settings, r.api)
        if was["prompts"] != prompts_version():
            click.echo("    note: prompts have changed since this was recorded")
        if was["status"] != r.score.status:
            drift.append(f"{r.api} was {was['status']}, now {r.score.status}")
    passed = sum(r.score.passed for r in rows)
    click.echo(f"\noffline: {passed}/{len(rows)} passed, no model calls, no network")
    click.echo(f"differs from the recording: {'; '.join(drift) or 'nothing'}")
    return not drift


@main.command()
@click.argument("api", required=False)
def demo(api: str | None) -> None:
    """Watch a recorded build from docs to scored connector. Needs Docker, but no key."""
    settings = Settings()
    s = evals.Session.start(settings)
    entry = select(load_suite(settings), api or "jsonplaceholder")[0]
    if entry.id not in evals.fixture_ids(settings):
        raise click.ClickException(f"no recording for {entry.id}")
    s.sandbox.ensure_image()
    click.echo(f"Replaying a recorded build of {entry.name} ({entry.docs_url})")
    result = evals.replay_one(s, entry)
    for c in result.score.checks:
        click.echo(f"  {'ok  ' if c['passed'] else 'FAIL'} {c['kind']:<16} {c['id']}")
    show(result)


@main.group()
def checks() -> None:
    """Review or regenerate the frozen official checks."""


@checks.command("review")
@click.argument("api")
@click.pass_obj
def checks_review(settings: Settings, api: str) -> None:
    """Step through an API's checks: keep, edit or drop each, then approve."""
    from d2c.review import review

    review(settings, api)


@checks.command("regenerate")
@click.argument("api")
@click.option("--examiner-model", default=evals.DEFAULT_EXAMINER_MODEL, show_default=True)
@click.option("--refresh-docs", is_flag=True, help="Fetch the docs again first.")
@click.option("--cost-cap", type=float, default=2.0, show_default=True)
@click.option("--missing-only", is_flag=True, help="Leave existing check files alone.")
@click.pass_obj
def checks_regenerate(
    settings: Settings,
    api: str,
    examiner_model: str,
    refresh_docs: bool,
    cost_cap: float,
    missing_only: bool,
) -> None:
    """Write new official checks for API (comma-separated ids, or `all` for Tier 1)."""
    model = need_model(examiner_model)
    s = evals.Session.start(settings, cost_cap)
    chosen = runnable(select(load_suite(settings), None if api == "all" else api))

    def one(entry: ApiEntry) -> str:
        try:
            snap = get_docs(settings, entry, refresh=refresh_docs)
            made = evals.ensure_checks(s, entry, snap, model, regenerate=not missing_only)
        except (ModelError, ValueError) as e:
            return f"{entry.id}: FAILED {scrub_text(str(e))}"
        dropped = f"; discarded {', '.join(made.discarded)}" if made.discarded else ""
        kinds = ", ".join(c.kind for c in made.checks)
        return f"{entry.id} v{made.version}: {len(made.checks)} checks ({kinds}){dropped}"

    with ThreadPoolExecutor(5) as pool:
        for text in pool.map(one, chosen):
            click.echo(text)
    click.echo(f"spent ${s.tracker.spent:.4f}")


@main.command()
@click.pass_obj
def spend(settings: Settings) -> None:
    """Total model spend recorded in this folder."""
    click.echo(f"${ledger_total(settings.state / 'ledger.jsonl'):.4f}")


@main.command("clean")
@click.pass_obj
def clean(settings: Settings) -> None:
    """Delete run outputs in ./runs. The answer cache and spend ledger are kept."""
    if settings.runs.is_dir() and click.confirm(f"Delete {settings.runs}?"):
        shutil.rmtree(settings.runs)


@main.command()
@click.option("--profile", default="anthropic", show_default=True)
@click.option("--models", help="Comma-separated model ids; overrides the profile.")
@click.option("--runs", type=int, help="Repeats per API; overrides the profile.")
@click.option("--apis", help="Comma-separated API ids (default: all of the tier).")
@click.option("--tier", type=click.Choice(["1", "2"]), default="1", show_default=True)
@click.option("--cost-cap", type=float, default=10.0, show_default=True, help="USD for the run.")
@click.option("--workers", default=6, show_default=True)
@click.option("--dry-run", is_flag=True, help="Estimate the cost and stop.")
@click.option("--resume", type=click.Path(path_type=Path), help="Output folder to write into.")
@click.pass_obj
def bench(
    settings: Settings,
    profile: str,
    models: str | None,
    runs: int | None,
    apis: str | None,
    tier: str,
    cost_cap: float,
    workers: int,
    dry_run: bool,
    resume: Path | None,
) -> None:
    """Benchmark several models on the suite and write a leaderboard."""
    from d2c import bench as b

    entries = b.parse_models(models, runs) if models else b.load_profile(settings, profile)
    if runs:
        entries = [b.Entry(e.model, runs) for e in entries]
    entries = b.available(entries)
    chosen = runnable(select(load_suite(settings), apis, int(tier)))
    if not entries or not chosen:
        raise click.ClickException("nothing to run")
    b.require_checks(settings, chosen)
    total = b.estimate(settings, entries, chosen)
    click.echo(f"estimated ${total:.2f}, cost cap ${cost_cap:.2f}")
    if dry_run:
        return
    label = "custom" if models else profile
    s = evals.Session.start(settings, cost_cap)
    s.sandbox.ensure_image()
    out = resume or settings.runs / f"bench-{time.strftime('%Y%m%d-%H%M%S')}"
    rows = b.run_bench(s, entries, chosen, out, workers)
    path = b.write_report(settings, rows, profile=label, tier=int(tier), spent=s.tracker.spent)
    click.echo("\n" + report.leaderboard(rows) + "\n\n" + report.matrix(rows))
    click.echo(f"\nspent ${s.tracker.spent:.2f}; report {short(path)}; run files {short(out)}")


@main.command("report")
@click.argument("results", type=click.Path(path_type=Path), required=False)
@click.option("--out", type=click.Path(path_type=Path), help="Folder; default: reports/<date>.")
@click.pass_obj
def report_cmd(settings: Settings, results: Path | None, out: Path | None) -> None:
    """Turn benchmark results into a dated report with charts. No model calls, no network."""
    from d2c import visual

    source = results or settings.root / "benchmarks" / f"{visual.PUBLISHED}.json"
    folder = out or visual.report_folder(settings.root, source)
    suite = load_suite(settings) if _in_checkout(settings) else []
    n = visual.write(settings, source, folder, suite)
    click.echo(f"{n} builds; report in {short(folder)}: README.md and report.html")


@main.command()
@click.argument("apis", required=False)
@click.option("--summarize", is_flag=True, help="Describe docs changes with a cheap model.")
@click.option("--history", type=click.Path(path_type=Path), default=Path("monitor/history.jsonl"))
@click.option("--status", type=click.Path(path_type=Path), default=Path("monitor/STATUS.md"))
@click.option("--accept-docs", is_flag=True, help="Treat today's docs as the new reference.")
@click.option("--strict", is_flag=True, help="Exit 1 if an API is broken or cannot be checked.")
@click.option("--env", multiple=True, help="Credential a connector outside the suite may use.")
@click.option("--host", multiple=True, help="API host that credential may be sent to.")
@click.pass_obj
def monitor(
    settings: Settings,
    apis: str | None,
    summarize: bool,
    history: Path,
    status: Path,
    accept_docs: bool,
    strict: bool,
    env: tuple[str, ...],
    host: tuple[str, ...],
) -> None:
    """Re-run the frozen checks for built connectors. Uses no model by default."""
    from d2c import monitor as m

    s = evals.Session.start(settings, 1.0)
    folders = m.connector_dirs(settings, apis.split(",") if apis else None)
    if not folders:
        raise click.ClickException("no built connectors found in ./connectors")
    ready = []
    for folder in folders:
        api = m.load_connector(s, folder)[0]
        reason = m.untrusted_credentials(settings, api, env, host) or api.skip_reason()
        if reason:
            click.echo(f"skipping {folder.name}: {reason}")
        else:
            ready.append(folder)
    s.sandbox.ensure_image()
    model = need_model(evals.DEFAULT_BUILD_MODEL) if summarize else None

    def check(folder: Path) -> m.MonitorRow | None:
        try:
            return m.monitor_one(s, folder, model, accept_docs)
        except (Stop, SandboxError) as e:  # says nothing about the API, so it is not recorded
            click.echo(f"{folder.name} could not be checked: {scrub_text(str(e))}")
            return None

    with ThreadPoolExecutor(5) as pool:
        checked = list(pool.map(check, ready))
    rows = [r for r in checked if r]
    m.append_history(history, rows)
    table = m.status_table(m.read_history(history))
    status.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    status.write_text(f"# Connector status\n\nLast check: {stamp}\n\n{table}\n")
    click.echo(table)
    broken = any(r.health in ("API_CHANGED", "API_BROKEN", "BLOCKED") for r in rows)
    if strict and (broken or None in checked):
        raise SystemExit(1)


@main.command()
@click.argument("api")
@click.option("--model", default=evals.DEFAULT_EXAMINER_MODEL, show_default=True)
@click.option("--cost-cap", type=float, default=2.0, show_default=True)
@click.option("--env", multiple=True, help="Credential a connector outside the suite may use.")
@click.option("--host", multiple=True, help="API host that credential may be sent to.")
@click.pass_obj
def repair(
    settings: Settings,
    api: str,
    model: str,
    cost_cap: float,
    env: tuple[str, ...],
    host: tuple[str, ...],
) -> None:
    """Fix a degraded connector. The old one is kept unless every check passes."""
    from d2c import monitor as m

    model = need_model(model)
    s = evals.Session.start(settings, cost_cap)
    folder = m.connector_dirs(settings, [api])[0]
    reason = m.untrusted_credentials(settings, m.load_connector(s, folder)[0], env, host)
    if reason:
        raise click.ClickException(f"{api}: {reason}")
    replaced, result, message = m.repair_one(s, folder, model)
    click.echo(f"{api}: {message} ({result.checks_passed}/{result.checks_total} checks)")
    click.echo(f"spent ${s.tracker.spent:.4f}")
    if not result.passed:
        raise SystemExit(1)
    if replaced:
        click.echo(f"updated {short(folder)}")


@main.command()
@click.option("--milestone", default="manual", help="Label for evals/history.md.")
@click.option("--live/--no-live", default=True, help="Include the live smoke eval.")
@click.option("--save-baseline", is_flag=True, help="Store the results as the new baseline.")
@click.pass_obj
def gate(settings: Settings, milestone: str, live: bool, save_baseline: bool) -> None:
    """Tests, lint, types, secret scan, evals and a comparison with the baseline."""
    from d2c.gate import run_gate

    if not run_gate(settings, milestone, live=live, save_baseline=save_baseline):
        raise SystemExit(1)


@main.command()
def scan() -> None:
    """Look for key-shaped strings in every file git tracks or would add."""
    import subprocess

    from d2c.redact import KEY_PATTERNS

    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True, check=True
    )
    bad = []
    for name in listed.stdout.splitlines():
        path = Path(name)
        if path.is_file():
            text = path.read_text(errors="ignore")
            bad += [name for p in KEY_PATTERNS if p.search(text)]
    if bad:
        raise click.ClickException(f"key-shaped strings in: {', '.join(sorted(set(bad)))}")
    click.echo("no key-shaped strings found")


@main.command()
@click.option("--out", type=click.Path(path_type=Path), help="Write to a file.")
def schema(out: Path | None) -> None:
    """Print the connector spec's JSON Schema."""
    from d2c.spec import json_schema

    text = json.dumps(json_schema(), indent=2) + "\n"
    if out:
        out.write_text(text)
    else:
        click.echo(text, nl=False)
