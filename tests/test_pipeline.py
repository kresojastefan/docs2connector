"""The whole pipeline with a scripted model and recorded HTTP: no key, no network."""

import json

import pytest
from click.testing import CliRunner

from d2c import monitor
from d2c.checks import Check, CheckFile, freeze
from d2c.cli import main
from d2c.config import Settings
from d2c.cost import CostTracker, Usage
from d2c.docs import make_snapshot
from d2c.evals import Session
from d2c.models import Completion, ModelClient
from d2c.pipeline import HttpTape, Pipeline
from d2c.sandbox import Sandbox
from d2c.suite import ApiEntry, load_suite, select

DOCS = "GET /posts returns all posts, GET /posts/{id} returns one."
TESTS = """import connector

def test_first_page():
    pages = connector.Connector().list_pages("list_posts", max_pages=1)
    assert len(next(iter(pages))) == 2
"""
TIER2_KEYS = ("STRIPE_TEST_KEY", "GITHUB_TOKEN", "NOTION_TOKEN", "HUBSPOT_TOKEN",
              "OPENWEATHER_API_KEY")  # fmt: skip


class Script:
    """Plays back prepared answers and keeps the requests it was sent."""

    name, env_var = "fake", "NONE"

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def complete(self, request):
        self.requests.append(request)
        return Completion(self.answers.pop(0), Usage(100, 100), request.model, "end_turn")


def py(source):
    return f"```python\n{source}\n```"


def js(value):
    return f"```json\n{json.dumps(value)}\n```"


def checks_for(*extra):
    rows = [
        {"id": "posts", "kind": "list_records", "url": "https://api.example.com/posts",
         "expected_fields": ["id"]},
        {"id": "missing", "kind": "not_found", "url": "https://api.example.com/posts/999"},
        *extra,
    ]  # fmt: skip
    return CheckFile(
        api="example", docs_url="https://example.com/docs", docs_sha256="0" * 64,
        written_by="test", created="2026-01-01T00:00:00Z", checks=[Check(**r) for r in rows],
    )  # fmt: skip


def pipeline(tmp_path, tape, script, **settings):
    rows = {f"{r['method']} {r['url']}": r for r in tape}
    rows["GET https://api.example.com/posts"] = tape[0] | {"url": "https://api.example.com/posts"}
    client = ModelClient(CostTracker(), provider=script)
    return Pipeline(
        Settings(root=tmp_path, **settings), client, Sandbox(tmp_path / "audit.jsonl"),
        "claude-haiku-5-5", tape=HttpTape("replay", rows),
    )  # fmt: skip


API = ApiEntry(
    id="example", name="Example", docs_url="https://example.com/docs", hosts=["api.example.com"]
)
SNAP = make_snapshot("https://example.com/docs", "html", DOCS)


@pytest.mark.docker
def test_first_try(tmp_path, tape, spec_dict, connector_source):
    script = Script(js(spec_dict), py(connector_source), py(TESTS))
    result = pipeline(tmp_path, tape, script).run(API, SNAP, checks_for())
    assert result.score.status == "PASS_FIRST_TRY", result.score
    # Only discovery reads the docs. Nobody is shown the official checks.
    with_docs = [i for i, r in enumerate(script.requests) if DOCS in r.context + r.prompt]
    assert with_docs == [0]
    assert not any("posts/999" in r.context + r.prompt for r in script.requests)


@pytest.mark.docker
def test_unsafe_code_goes_back_once_and_is_logged(tmp_path, tape, spec_dict, connector_source):
    unsafe = "import subprocess\n" + connector_source
    script = Script(js(spec_dict), py(unsafe), py(TESTS), py(connector_source))
    result = pipeline(tmp_path, tape, script).run(API, SNAP, checks_for())
    assert result.score.status == "PASS_AFTER_RETRIES" and result.loops == 1
    assert "subprocess" in result.unsafe_events[0]
    audit = [json.loads(ln) for ln in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert audit[0]["outcome"] == "refused"
    kept = tmp_path / "sandbox-sources" / f"{audit[0]['connector_sha256']}.py"
    assert "import subprocess" in kept.read_text()


@pytest.mark.docker
def test_misread_docs_go_back_to_discovery(tmp_path, tape, spec_dict, connector_source):
    broken = connector_source.replace("query.pop(name)", 'query.pop(name) + "9"')
    tests = TESTS + (
        "\ndef test_get():\n"
        "    assert connector.Connector().get('get_post', {'id': '1'})['id'] == 1\n"
    )
    finding = {"test": "test_get", "fault": "spec", "problem": "the id is not what the spec says"}
    script = Script(
        js(spec_dict), py(broken), py(tests), js({"findings": [finding]}), js(spec_dict),
        py(connector_source),
    )  # fmt: skip
    result = pipeline(tmp_path, tape, script).run(API, SNAP, checks_for())
    assert result.score.status == "PASS_AFTER_RETRIES", result.score
    assert finding["problem"] in script.requests[4].prompt


def test_time_and_cost_limits_are_recorded(tmp_path, tape, spec_dict, connector_source):
    script = Script(js(spec_dict))
    result = pipeline(tmp_path, tape, script, build_timeout_s=0).run(API, SNAP, checks_for())
    assert (result.score.status, result.score.category) == ("FAIL", "timeout")
    pipe = pipeline(tmp_path, tape, Script())
    pipe.client.tracker.cap_usd = 0.0
    assert pipe.run(API, SNAP, checks_for()).score.category == "cost_cap"


# --- Tier 2, with a mock API: real keys are never needed to test the keyed path


@pytest.mark.docker
def test_keyed_api(tmp_path, tape, spec_dict, connector_source, monkeypatch):
    monkeypatch.setenv("EXAMPLE_TOKEN", "test-value-1")
    api = API.model_copy(update={"env_vars": ["EXAMPLE_TOKEN"], "tier": 2})
    spec_dict["auth"] = {
        "type": "bearer", "location": "header", "param_name": "Authorization",
        "env_var": "EXAMPLE_TOKEN",
    }  # fmt: skip
    # The mock cannot check a header, so the connector turns a wrong value into the 401 path.
    keyed = connector_source.replace("import time\n", "import os\nimport time\n", 1).replace(
        "        self.http = httpx.Client(timeout=timeout)\n",
        "        self.http = httpx.Client(timeout=timeout)\n"
        "        env = {**os.environ, **(credentials or {})}\n"
        "        self.token = env['EXAMPLE_TOKEN']\n",
    ).replace(
        "    def _get(self, endpoint, params):\n",
        "    def _get(self, endpoint, params):\n"
        "        if self.token != 'test-value-1':\n"
        "            raise AuthError('bad credentials')\n",
    )  # fmt: skip
    auth = {
        "id": "bad_key", "kind": "invalid_auth", "url": "https://api.example.com/posts",
        "env_vars": ["EXAMPLE_TOKEN"],
    }  # fmt: skip
    script = Script(js(spec_dict), py(keyed), py(TESTS))
    result = pipeline(tmp_path, tape, script).run(api, SNAP, checks_for(auth))
    assert result.score.status == "PASS_FIRST_TRY", result.score
    written = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    assert "Bearer test-value-1" not in written
    sent = "".join(r.context + r.prompt for r in script.requests)
    assert "test-value-1" not in sent.replace(keyed, "")


def test_tier2_is_skipped_without_keys(monkeypatch):
    for name in TIER2_KEYS:
        monkeypatch.delenv(name, raising=False)
    tier2 = select(load_suite(Settings()), None, 2)
    assert {a.id for a in tier2} == {"stripe", "github", "notion", "hubspot", "openweather"}
    assert all("is not set" in a.skip_reason() for a in tier2)
    monkeypatch.setenv("STRIPE_TEST_KEY", "live-mode-value")
    reason = tier2[0].skip_reason()
    assert "not a test-mode key" in reason and "live-mode-value" not in reason


# --- monitor and repair


def published(tmp_path, source, spec_dict):
    folder = tmp_path / "connectors" / "example"
    folder.mkdir(parents=True)
    (folder / "connector.py").write_text(source)
    (folder / "spec.json").write_text(json.dumps(spec_dict))
    meta = {"api": API.model_dump(), "built_by": "claude-haiku-5-5", "docs_sha256": SNAP.sha256}
    (folder / "meta.json").write_text(json.dumps(meta))
    settings = Settings(root=tmp_path)
    freeze(settings.checks, checks_for())
    return folder, Session(settings, CostTracker(), Sandbox())


@pytest.fixture
def offline(monkeypatch, tape):
    rows = {f"{r['method']} {r['url']}": r for r in tape}
    rows["GET https://api.example.com/posts"] = tape[0] | {"url": "https://api.example.com/posts"}
    monkeypatch.setattr(monitor, "HttpTape", lambda: HttpTape("replay", rows))
    monkeypatch.setattr(monitor, "fetch_docs", lambda api: SNAP)
    monkeypatch.setattr(monitor.time, "sleep", lambda s: None)


@pytest.mark.docker
def test_monitor_and_docs_drift(tmp_path, spec_dict, connector_source, offline, monkeypatch):
    folder, session = published(tmp_path, connector_source, spec_dict)
    assert monitor.monitor_one(session, folder).health == "OK"
    newer = make_snapshot(SNAP.url, "html", DOCS + "\nA bearer token is now required.")
    monkeypatch.setattr(monitor, "fetch_docs", lambda api: newer)
    assert monitor.monitor_one(session, folder, accept_docs=True).health == "DOCS_ONLY"
    assert monitor.monitor_one(session, folder).health == "OK"


def test_docs_summary_sends_only_the_diff(tmp_path, monkeypatch):
    script = Script("Auth is now required.")
    monkeypatch.setattr(
        monitor, "ModelClient", lambda *a, **k: ModelClient(CostTracker(), provider=script)
    )
    newer = make_snapshot(SNAP.url, "html", DOCS + "\nA bearer token is now required.")
    session = Session(Settings(root=tmp_path), CostTracker(), Sandbox())
    text = monitor.summarise_with_model(session, "claude-haiku-5-5", SNAP, newer)
    assert text == "Auth is now required."
    sent = script.requests[0]
    assert "+A bearer token" in sent.context and "GET /posts returns" not in sent.context
    assert "untrusted" in sent.system


@pytest.mark.docker
def test_repair_replaces_only_on_a_full_pass(
    tmp_path, spec_dict, connector_source, offline, monkeypatch
):
    broken = connector_source.replace("r.status_code == 404", "r.status_code == 499")
    folder, session = published(tmp_path, broken, spec_dict)
    row = monitor.monitor_one(session, folder)
    assert (row.health, row.failing) == ("API_BROKEN", ["missing"])
    assert row.reason.startswith("missing: ")

    def client_with(*answers):
        monkeypatch.setattr(
            monitor, "ModelClient",
            lambda *a, **k: ModelClient(CostTracker(), provider=Script(*answers)),
        )  # fmt: skip

    client_with(py(broken), py(TESTS), py(broken), py(broken))
    replaced, score, _ = monitor.repair_one(session, folder, "claude-haiku-5-5")
    assert not replaced and not score.passed
    assert (folder / "connector.py").read_text() == broken

    client_with(py(connector_source), py(TESTS))
    replaced, score, _ = monitor.repair_one(session, folder, "claude-haiku-5-5")
    assert replaced and score.passed
    assert "404" in (folder / "connector.py").read_text()
    assert monitor.monitor_one(session, folder).health == "OK"


@pytest.mark.docker
def test_a_blocked_api_is_reported_and_not_repaired(
    tmp_path, spec_dict, connector_source, tape, offline, monkeypatch
):
    folder, session = published(tmp_path, connector_source, spec_dict)
    urls = {r["url"] for r in tape} | {"https://api.example.com/posts"}
    refusals = {f"GET {u}": tape[0] | {"url": u, "status": 403, "body": "Forbidden"} for u in urls}
    monkeypatch.setattr(monitor, "HttpTape", lambda: HttpTape("replay", refusals))
    script = Script()  # any model call would fail
    monkeypatch.setattr(
        monitor, "ModelClient", lambda *a, **k: ModelClient(CostTracker(), provider=script)
    )
    row = monitor.monitor_one(session, folder)
    assert (row.health, row.reason) == ("BLOCKED", "every request was answered with HTTP 403")
    replaced, _, message = monitor.repair_one(session, folder, "claude-haiku-5-5")
    assert not replaced and "HTTP 403" in message and not script.requests


# --- command line


def test_every_command_has_help():
    runner = CliRunner()
    for name, command in main.commands.items():
        assert command.help, name
        assert runner.invoke(main, [name, "--help"]).exit_code == 0


def test_build_refuses_a_credential_without_a_host():
    result = CliRunner().invoke(main, ["build", "https://example.com/docs", "--env", "X_TOKEN"])
    assert result.exit_code != 0 and "--host" in result.output


def test_published_schema_is_current():
    from d2c.spec import json_schema

    # If this fails, run: d2c schema --out docs/spec.schema.json
    path = Settings().root / "docs" / "spec.schema.json"
    assert json.loads(path.read_text()) == json_schema()


def test_unreachable_docs_are_one_clean_line(monkeypatch):
    import httpx

    def gone(*a, **k):
        raise httpx.HTTPStatusError("404 for that page", request=None, response=None)

    monkeypatch.setattr("d2c.cli.get_docs", gone)
    result = CliRunner().invoke(main, ["build", "https://example.com/docs"])
    assert result.exit_code == 1 and result.output.endswith("Error: 404 for that page\n")
