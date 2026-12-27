from pathlib import Path

import pytest

from d2c.monitor import classify, why
from d2c.sandbox import Sandbox, check_source
from d2c.score import score

HOST = {"api.example.com"}


@pytest.mark.parametrize(
    "bad",
    [
        "import subprocess",
        "import socket",
        "import os\nos.system('id')",
        "from os import system",
        "from os import *",
        "import os as o\no.remove('x')",
        "eval('1')",
        "exec('1')",
        "open('/etc/passwd')",
        "__import__('os')",
        "().__class__.__subclasses__()",
        "import httpx\nhttpx._utils.os.system('id')",
        "getattr(object, 'a' + 'b')",
        "x = '__globals__'",
        "from . import x",
        "def broken(:",
        "import io\nio.open('/etc/passwd')",
        "import io as x\nx.FileIO('/etc/passwd')",
        "from io import open as o",
        "from io import *",
        "import logging\nlogging.FileHandler('/tmp/x')",
        "import logging\nlogging.basicConfig(filename='/tmp/x')",
        "import xml.etree.ElementTree as ET\nET.parse('/etc/passwd')",
        "import xml.etree.ElementTree\nxml.etree.ElementTree.parse('/etc/passwd')",
        "from xml.etree import ElementTree\nElementTree.iterparse('/etc/passwd')",
        "from xml.etree import ElementTree as E\nE.parse('/etc/passwd')",
        "import httpx\nhttpx.main()",
        "g = getattr\ng(object, '__glo' + 'bals__')",
        "list(map(getattr, [1], ['x']))",
        "import os\ngetattr(os, 'system')('id')",
        "import types\ntypes.CodeType",
        "from types import FunctionType",
        "import logging\nlogging.handlers.RotatingFileHandler('/tmp/x')",
        "import httpx\nhttpx.HTTPTransport.handle_request = print",
        "import httpx as h\nsetattr(h.HTTPTransport, 'handle_request', print)",
        "import httpx\nhttpx.HTTPTransport()._pool",
        "import httpx\nT = httpx.HTTPTransport\nT.handle_request = print",
        "import httpx\na = httpx\nb = a.HTTPTransport\nb.handle_request = print",
        "import random\nrandom._os.listdir('/')",
        "import dataclasses\ndataclasses.types.FunctionType",
        "x = " + "-" * 50_000 + "1",
        "x = " + "(" * 5_000 + ")" * 5_000,
    ],
)
def test_static_check_rejects(bad):
    assert check_source(bad)


def test_static_check_accepts_published_connectors():
    folder = Path(__file__).parent.parent / "connectors"
    for path in folder.glob("*/connector.py"):
        assert check_source(path.read_text()) == [], path


def test_static_check_accepts_a_normal_connector(connector_source):
    assert check_source(connector_source) == []
    fine = "import httpx\nclass A:\n    def __init__(self):\n        self.types = {}\n"
    fine += "        self._http = httpx.Client()\n        self._http.timeout = 5\n"
    assert check_source(fine + "x = A()\nx.types['a'] = x._http") == []
    assert check_source("import os\nk = os.environ.get('K') or os.getenv('K')") == []
    assert check_source("import connector", extra_imports={"connector"}) == []
    # Faking responses is normal in a test, but a connector must not touch the measuring.
    fake = "import connector, httpx\nhttpx.Client = connector.Fake"
    assert check_source(fake, extra_imports={"connector"}) == []


def test_unsafe_code_never_reaches_docker(monkeypatch):
    monkeypatch.setattr("d2c.sandbox.runner.subprocess", None)
    result = Sandbox().run(connector="import subprocess", mode="checks", hosts=HOST)
    assert result.violations and not result.ok


CHECKS = [
    {"id": "list", "kind": "list_records", "url": "https://api.example.com/posts",
     "expected_fields": ["id", "title"]},
    {"id": "pages", "kind": "pagination", "url": "https://api.example.com/posts",
     "id_field": "id", "pages": 3},
    {"id": "stop", "kind": "pagination_stop", "url": "https://api.example.com/posts",
     "expected_total": 6},
    {"id": "get", "kind": "get_by_id", "url": "https://api.example.com/posts/1",
     "expected_fields": ["title"], "expect": {"id": 1}},
    {"id": "filter", "kind": "filter", "url": "https://api.example.com/posts",
     "params": {"author": 7}, "id_field": "id"},
    {"id": "missing", "kind": "not_found", "url": "https://api.example.com/posts/999"},
    {"id": "retry", "kind": "retry_429", "url": "https://api.example.com/posts",
     "expected_fields": ["id"]},
]  # fmt: skip


def run(source, tape, checks=CHECKS, **kw):
    return Sandbox().run(
        connector=source, mode="checks", hosts=HOST, checks=checks, http_mode="replay",
        recordings=tape, **kw,
    )  # fmt: skip


@pytest.mark.docker
def test_good_connector_passes_every_check(connector_source, tape):
    result = run(connector_source, tape)
    assert result.load_error is None
    assert [r["message"] for r in result.results if not r["passed"]] == []
    assert result.ok and len(result.results) == len(CHECKS)


@pytest.mark.docker
@pytest.mark.parametrize(
    "old,new,failing,category",
    [
        ("page += 1", "page += 0", "pages", "pagination"),
        ("status_code != 429", "status_code != 0", "retry", "rate_limit"),
        ("raise NotFoundError", "raise ConnectorError", "missing", "errors"),
        ('.com/posts/{id}"', '.com/p/{id}"', "get", "schema"),
        ("{**(params or {}), ", "{", "filter", "params"),
    ],
)  # fmt: skip
def test_broken_connectors_fail_the_right_check(
    connector_source, tape, old, new, failing, category
):
    assert old in connector_source
    result = run(connector_source.replace(old, new), tape)
    failed = {r["id"]: r["category"] for r in result.results if not r["passed"]}
    assert failed.get(failing) == category


@pytest.mark.docker
@pytest.mark.parametrize("answer,health", [(None, "API_BROKEN"), (403, "BLOCKED")])
def test_our_own_429_is_not_taken_for_a_refusal(connector_source, tape, answer, health):
    recordings = [e | {"status": answer, "body": "no"} for e in tape] if answer else []
    checks = [c for c in CHECKS if c["id"] in ("list", "retry")]
    result = score(run(connector_source, recordings, checks), 0, len(checks))
    assert (result.passed, classify([result], False)) == (False, health)
    assert "429" not in why(result) if answer else not result.statuses


@pytest.mark.docker
def test_generated_tests_run_and_report(connector_source, tape):
    tests = """
import connector
def test_ok():
    assert connector.Connector().get("get_post", {"id": 1})["id"] == 1
def test_bad():
    assert connector.Connector().get("get_post", {"id": 1})["id"] == 2
"""
    result = Sandbox().run(
        connector=connector_source, mode="tests", tests=tests, hosts=HOST,
        http_mode="replay", recordings=tape,
    )  # fmt: skip
    assert [r["passed"] for r in result.results] == [True, False]
    assert '["id"] == 2' in result.results[1]["message"]


@pytest.mark.docker
def test_timeout_is_killed(connector_source):
    source = connector_source + "\nwhile True:\n    time.sleep(0.1)\n"
    result = run(source, [], timeout_s=4)
    assert result.timed_out and not result.ok


PROBE = """
import connector, httpx, os
def test_allowed_host():
    assert httpx.get("https://jsonplaceholder.typicode.com/posts/1").json()["id"] == 1
def test_other_host_is_blocked():
    try:
        httpx.get("https://example.com/")
    except httpx.HTTPError:
        return
    assert False, "egress was not blocked"
def test_no_direct_route():
    try:
        httpx.Client(trust_env=False, timeout=4).get("https://1.1.1.1/")
    except httpx.HTTPError:
        return
    assert False, "reached the internet without the proxy"
def test_no_host_environment():
    names = " ".join(os.environ)
    assert "ANTHROPIC" not in names and "HOME=/Users" not in names
    assert os.environ.get("DEMO_KEY") == "only-this-one"
"""


@pytest.mark.docker
def test_isolation_live(connector_source, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak-into-sandbox")
    audit = tmp_path / "audit.jsonl"
    result = Sandbox(audit).run(
        connector=connector_source, mode="tests", tests=PROBE,
        hosts={"jsonplaceholder.typicode.com"}, credentials={"DEMO_KEY": "only-this-one"},
    )  # fmt: skip
    assert [r["message"] for r in result.results if not r["passed"]] == []
    assert result.blocked == ["example.com:443"]
    text = audit.read_text()
    assert "jsonplaceholder" in text and "only-this-one" not in text


def test_replay_matches_scrubbed_urls():
    from d2c.redact import scrub_url
    from d2c.sandbox.harness import norm_url

    url = "https://api.example.com/x?b=1&apikey=real-value&a=2"
    assert norm_url(url) == norm_url(scrub_url(url))
    assert norm_url("https://me:pw@api.example.com/x?a=1") == norm_url(
        "https://api.example.com/x?a=1"
    )
    assert norm_url(url) != norm_url("https://api.example.com/x?b=2&apikey=other&a=2")
