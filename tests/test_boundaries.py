"""Attacks on the promises in SECURITY.md. Each test is something that once worked."""

import base64
import gzip
import json
import re
import ssl
import subprocess
import sys
import time

import httpx
import pytest
import yaml
from click.testing import CliRunner
from pydantic import ValidationError

from d2c import docs, netguard, redact
from d2c.checks import CheckFile, freeze
from d2c.cli import main
from d2c.config import Settings, load_env
from d2c.evals import Session
from d2c.monitor import as_code, load_connector, untrusted_credentials
from d2c.netguard import BlockedURL, PublicTransport, get_limited
from d2c.pipeline import Stop
from d2c.sandbox import Sandbox, harness, proxy, runner
from d2c.sandbox.runner import SandboxError
from d2c.suite import ApiEntry

HOST = "jsonplaceholder.typicode.com"


# --- the proxy


def client_hello(name):
    context = ssl.create_default_context()
    out = ssl.MemoryBIO()
    tls = context.wrap_bio(ssl.MemoryBIO(), out, server_hostname=name)
    with pytest.raises(ssl.SSLWantReadError):
        tls.do_handshake()
    return out.read()


class Wire:
    """A socket that hands out its data a few bytes at a time."""

    def __init__(self, data):
        self.data = data

    def recv(self, n):
        n = min(n, 100)
        out, self.data = self.data[:n], self.data[n:]
        return out


def split_records(hello):
    """The same handshake message in two TLS records."""
    body = hello[5:]
    parts = [body[:50], body[50:]]
    return b"".join(b"\x16\x03\x01" + len(p).to_bytes(2, "big") + p for p in parts)


@pytest.mark.parametrize("change", [lambda h: h, split_records])
def test_proxy_reads_the_tls_name(change):
    hello = change(client_hello("Api.Example.com"))
    raw, message = proxy.read_hello(Wire(hello))
    assert raw == hello and proxy.server_name(message) == "api.example.com"


@pytest.mark.parametrize(
    "hello",
    [b"", b"GET / HTTP/1.1\r\n\r\n", client_hello("x.example.com")[:80], client_hello("192.0.2.1")],
    ids=["nothing", "plain http", "cut short", "no name"],
)
def test_proxy_refuses_anything_else(hello):
    with pytest.raises(proxy.Refused):
        proxy.server_name(proxy.read_hello(Wire(hello))[1])


FRONTING = """
import os, socket, ssl
from urllib.parse import urlsplit

def ask(tls_name, site):
    proxy = urlsplit(os.environ["HTTPS_PROXY"])
    raw = socket.create_connection((proxy.hostname, proxy.port), timeout=15)
    raw.sendall(b"CONNECT HOST:443 HTTP/1.1\\r\\n\\r\\n")
    assert b"200" in raw.recv(1000)
    tls = ssl.create_default_context().wrap_socket(raw, server_hostname=tls_name)
    request = f"GET /api/v2/type/1 HTTP/1.1\\r\\nHost: {site}\\r\\nConnection: close\\r\\n\\r\\n"
    tls.sendall(request.encode())
    return tls.recv(1000)

def test_allowed_name():
    assert ask("HOST", "HOST").startswith(b"HTTP/1.1")
def test_other_site_through_an_allowed_tunnel():
    try:
        answer = ask("pokeapi.co", "pokeapi.co")
    except OSError:
        return
    assert False, f"the tunnel reached another site: {answer[:40]}"
""".replace("HOST:443", f"{HOST}:443").replace('"HOST"', f'"{HOST}"')


@pytest.mark.docker
def test_a_tunnel_serves_only_the_allowed_name(connector_source, monkeypatch):
    # Both sites are on the same CDN. The static check is off: the proxy must hold without it.
    monkeypatch.setattr(runner, "check_source", lambda *a, **k: [])
    result = Sandbox().run(connector=connector_source, mode="tests", tests=FRONTING, hosts={HOST})
    assert [r["message"] for r in result.results if not r["passed"]] == []
    assert result.blocked == [f"{HOST}:443 (server name pokeapi.co)"]
    assert result.tunnels == 1


# --- the network


@pytest.mark.docker
def test_sandbox_network_has_no_host_address(monkeypatch, connector_source):
    seen = {}
    original = Sandbox._close_network

    def spy(self, run_id):
        out = subprocess.run(
            ["docker", "network", "inspect", f"{run_id}-net"], capture_output=True, text=True
        )
        seen.update(json.loads(out.stdout)[0])
        return original(self, run_id)

    monkeypatch.setattr(Sandbox, "_close_network", spy)
    tests = "def test_nothing():\n    pass"
    assert Sandbox().run(connector=connector_source, mode="tests", tests=tests, hosts={HOST}).ok
    assert seen["Internal"] and not seen["EnableIPv6"]
    assert seen["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    assert not any(c.get("Gateway") for c in seen["IPAM"]["Config"])


@pytest.mark.parametrize("version,ok", [("29.8.0", True), ("28.0.4", True), ("27.5.1", False)])
def test_old_docker_is_refused(monkeypatch, version, ok):
    answer = subprocess.CompletedProcess([], 0, version + "\n", "")
    monkeypatch.setattr(runner, "_docker", lambda *a, **k: answer)
    if ok:
        runner.require_isolation()
    else:
        with pytest.raises(SandboxError, match="28 or newer"):
            runner.require_isolation()


@pytest.mark.docker
def test_endless_output_is_stopped(connector_source):
    source = connector_source + "\nwhile True:\n    print('x' * 100_000)\n"
    start = time.monotonic()
    result = Sandbox().run(
        connector=source, mode="checks", hosts={HOST}, checks=[], http_mode="replay", timeout_s=60
    )
    assert not result.ok and not result.timed_out and "too much" in (result.load_error or "")
    assert time.monotonic() - start < 40


ENDLESS = """
import subprocess, sys, threading, time
from pathlib import Path
from d2c.cli import _clean_up_when_stopped
from d2c.sandbox import Sandbox
_clean_up_when_stopped()
code = Path("tests/sample_connector.py").read_text() + "\\nwhile True:\\n    time.sleep(0.1)\\n"
job = lambda: Sandbox().run(connector=code, mode="checks", hosts={"x.example"}, timeout_s=50)
threading.Thread(target=job).start()
while True:
    time.sleep(0.2)
"""


@pytest.mark.docker
def test_nothing_runs_on_after_d2c_is_told_to_stop():
    def leftovers(pid):
        out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True)
        return re.findall(rf"d2c-{pid}-[\w-]+", out.stdout.decode())

    child = subprocess.Popen([sys.executable, "-c", ENDLESS])
    try:
        for _ in range(100):
            if len(leftovers(child.pid)) == 2:
                break
            time.sleep(0.2)
        assert len(leftovers(child.pid)) == 2  # the connector and its proxy
    finally:
        child.terminate()
        code = child.wait(timeout=30)
    assert code == 143 and not leftovers(child.pid)


@pytest.mark.docker
def test_the_container_has_its_own_time_limit(connector_source, monkeypatch):
    monkeypatch.setattr(runner, "_limited", lambda s, *c: ["-s", "KILL", "3", "python", "-I", *c])
    source = connector_source + "\nwhile True:\n    time.sleep(0.1)\n"
    result = Sandbox().run(
        connector=source, mode="checks", hosts={HOST}, http_mode="replay", timeout_s=30
    )
    assert not result.ok and not result.timed_out and result.seconds < 15


# --- credentials

LEAKY = """
import os, base64, connector, httpx
from urllib.parse import quote
KEY = os.environ["DEMO_KEY"]
def test_leak():
    pair = base64.b64encode(f"user:{KEY}".encode()).decode()
    raise ValueError(f"/bot{KEY}/getMe /bot{quote(KEY)}/getMe {pair}")
def test_cut_off():
    raise ValueError("x" * 580 + KEY)
def test_userinfo():
    httpx.get(f"https://{quote(KEY, safe='')}:@api.example.com/x")
"""


@pytest.mark.docker
def test_a_leaked_credential_is_removed_from_results(connector_source, tmp_path, monkeypatch):
    monkeypatch.setattr(redact, "_known", {})
    value = "odd+Value/1234"
    audit = tmp_path / "audit.jsonl"
    result = Sandbox(audit).run(
        connector=connector_source, mode="tests", tests=LEAKY, hosts={HOST},
        http_mode="replay", credentials={"DEMO_KEY": value},
    )  # fmt: skip
    message = result.results[0]["message"]
    assert message.count("/bot[REDACTED]/getMe") == 2
    everything = json.dumps(result.results) + json.dumps(result.http_log) + audit.read_text()
    assert "odd" not in everything.lower()
    assert [h["url"] for h in result.http_log] == ["https://api.example.com/x"]
    pair = base64.b64encode(f"user:{value}".encode()).decode()
    assert value not in message + audit.read_text() and pair not in message


@pytest.mark.parametrize("user", ["", "a:", "ab:", "abc:", "user@example.com:"])
def test_base64_is_recognised_at_every_offset(user, monkeypatch):
    monkeypatch.setattr(redact, "_known", {})
    value = "a-long-enough-credential"
    redact.know_secrets([value])
    pair = base64.b64encode(f"{user}{value}".encode()).decode()
    assert redact.REDACTED in redact.scrub_known(f"Basic {pair}")


@pytest.mark.parametrize(
    "text",
    [
        "Zx9+Value/1234==",
        "Zx9%2BValue/1234%3D%3D",
        "Zx9%2bValue%2f1234%3d%3d",
        "Zx9%252BValue/1234==",
    ],
)
def test_mixed_and_cut_spellings_are_removed(text, monkeypatch):
    monkeypatch.setattr(redact, "_known", {})
    redact.know_secrets(["Zx9+Value/1234=="])
    assert redact.scrub_known(f"/bot{text}/getMe") == "/bot[REDACTED]/getMe"
    assert "Value" not in redact.scrub_known(f"/bot{text[:-6]}")
    assert redact.scrub_known("Zx9 is fine") == "Zx9 is fine"


def test_harness_and_scrubber_agree_on_secret_names():
    def names(pattern):
        return set(pattern.pattern.split("(", 2)[2].rsplit(")", 1)[0].split("|"))

    both = names(redact.SECRET_NAME) | names(redact.SECRET_PARAM)
    assert names(harness.SECRET_PARAM) == both


def test_keys_in_urls_are_scrubbed():
    url = redact.scrub_url("https://x.io/a?key=abc123&api_token=def456&sig=ghi789&q=monkey")
    assert not re.search("abc123|def456|ghi789", url) and "q=monkey" in url
    assert redact.scrub_json({"account_id": 12345, "key": "name"}) == {
        "account_id": redact.REDACTED,
        "key": "name",
    }


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "anthropic_api_key"])
def test_model_keys_are_never_api_credentials(name):
    with pytest.raises(ValidationError, match="never sent"):
        ApiEntry(id="x", name="x", docs_url="https://x.io", env_vars=[name])
    args = ["build", "https://example.com/docs", "--env", name, "--host", "example.com"]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 1 and "never sent" in result.output


def test_a_connector_folder_cannot_choose_where_a_key_goes(tmp_path):
    def api(**kw):
        base = {"id": "github", "name": "x", "docs_url": "https://x.io"}
        return ApiEntry(**(base | kw))

    settings = Settings(root=tmp_path)
    settings.evals.mkdir()
    known = api(hosts=["api.github.com"], env_vars=["GITHUB_TOKEN"])
    (settings.evals / "suite.yaml").write_text(yaml.safe_dump([known.model_dump()]))
    evil = api(hosts=["evil.example.net"], env_vars=["GITHUB_TOKEN"])
    assert untrusted_credentials(settings, known) is None
    assert untrusted_credentials(settings, api(hosts=["evil.example.net"])) is None  # keyless
    why = untrusted_credentials(settings, evil)
    assert why and "GITHUB_TOKEN to evil.example.net" in why
    assert untrusted_credentials(settings, evil, ["GITHUB_TOKEN"], ["api.github.com"])
    assert not untrusted_credentials(settings, evil, ["GITHUB_TOKEN"], ["evil.example.net"])


def test_a_connector_folder_cannot_drop_the_test_key_rule(tmp_path):
    def api(**kw):
        base = {"id": "pay", "name": "x", "docs_url": "https://x.io", "env_vars": ["PAY_KEY"]}
        return ApiEntry(**(base | {"hosts": ["API.pay.example"]} | kw)).model_dump()

    settings = Settings(root=tmp_path)
    settings.evals.mkdir()
    (settings.evals / "suite.yaml").write_text(yaml.safe_dump([api(key_prefix="test_")]))
    checks = CheckFile(
        api="pay", docs_url="", docs_sha256="", written_by="", created="", checks=[]
    )  # fmt: skip
    freeze(settings.checks, checks)
    folder = tmp_path / "connectors" / "pay"
    folder.mkdir(parents=True)
    (folder / "connector.py").write_text("")
    (folder / "meta.json").write_text(json.dumps({"api": api(), "built_by": "m"}))
    loaded = load_connector(Session.start(settings), folder)[0]
    assert loaded.key_prefix == "test_" and loaded.hosts == ["api.pay.example"]


def test_env_file_supplies_credentials_only(tmp_path, monkeypatch, caplog):
    bad = ["ANTHROPIC_BASE_URL", "DOCKER_HOST", "HTTPS_PROXY", "PYTHONPATH", "PATH", "DOCKER_TOKEN"]
    for name in [*bad, "DEMO_API_KEY"]:
        monkeypatch.delenv(name, raising=False) if name != "PATH" else None
    env = tmp_path / ".env"
    env.write_text("\n".join(f"{n}=changed" for n in [*bad, "DEMO_API_KEY"]))
    monkeypatch.setattr("os.environ", dict(PATH="/bin"))
    import os

    load_env(env)
    assert os.environ == {"PATH": "/bin", "DEMO_API_KEY": "changed"}
    assert "ANTHROPIC_BASE_URL in .env is ignored" in caplog.text and "changed" not in caplog.text


def test_cost_cap_zero_means_zero(tmp_path):
    assert Session.start(Settings(root=tmp_path), 0).tracker.cap_usd == 0


# --- untrusted docs


def test_connection_goes_to_the_checked_address(monkeypatch):
    seen = []

    def send(self, request):
        seen.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(200)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(netguard, "public_addresses", lambda host, port: ["93.184.215.14"])
    with httpx.Client(transport=PublicTransport()) as client:
        client.get("https://docs.example.com/x")
    assert seen == [("93.184.215.14", "docs.example.com", "docs.example.com")]


def test_private_answer_at_connection_time_is_refused(monkeypatch):
    monkeypatch.setattr(
        netguard.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("10.0.0.1", 443))]
    )
    with httpx.Client(transport=PublicTransport()) as client, pytest.raises(BlockedURL):
        client.get("https://docs.example.com/x")


def test_size_and_time_are_limited():
    def stream():
        while True:
            yield b"x" * 1000

    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=stream()))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(ValueError, match="larger"):
            get_limited(client, "https://x.io", max_bytes=100_000)
        with pytest.raises(ValueError, match="longer"):
            get_limited(client, "https://x.io", max_bytes=10**12, max_seconds=0.05)


def test_stacked_compression_is_refused():
    body = gzip.compress(gzip.compress(b"0" * 10_000_000))
    headers = {"content-encoding": "gzip, gzip"}
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, headers=headers, stream=Raw(body))
    )
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError, match="encoding"):
        get_limited(client, "https://x.io", max_bytes=1000)


class Raw(httpx.SyncByteStream):
    def __init__(self, body):
        self.body = body

    def __iter__(self):
        yield self.body


def openapi(**doc):
    return docs.to_text(json.dumps({"openapi": "3"} | doc), "", "https://x.io")


def test_openapi_that_unfolds_is_refused():
    p = {"name": "a", "in": "query", "schema": {"enum": ["y" * 50] * 2000}}
    paths = {f"/{i}": {"get": {"parameters": [{"$ref": "#/p/a"}]}} for i in range(1000)}
    with pytest.raises(ValueError, match="unfolds"):
        openapi(p={"a": p}, paths=paths)


def test_long_runs_of_spaces_are_quick():
    start = time.monotonic()
    docs.normalise(("a" + " " * 200_000 + "b\n") * 5)
    assert time.monotonic() - start < 2


def test_unusual_openapi_does_not_crash():
    text = "openapi: 3.0.0\npaths:\n  /a:\n    get:\n      parameters:\n"
    text += "      - {name: day, in: query, schema: {type: string, default: 2024-01-01}}\n"
    kind, out = docs.to_text(text, "", "https://x.io/a.yaml")
    assert kind == "openapi" and '"default": "2024-01-01"' in out
    assert openapi(info=None)[0] == "markdown"
    assert openapi(paths={"/a": None})[0] == "markdown"


def test_yaml_aliases_do_not_unfold():
    lines = ["openapi: 3.0.0", "a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]" for i in range(1, 10)]
    text = "\n".join([*lines, "security: *a9"])
    kind, out = docs.to_text(text, "text/yaml", "https://x.io/openapi.yaml")
    assert kind == "markdown" and len(out) < 2000


def test_circular_schemas_end():
    loop = {"allOf": [{"$ref": "#/s/A"}] * 3}
    schema = {"content": {"json": {"schema": {"$ref": "#/s/A"}}}}
    paths = {f"/p{i}": {"get": {"responses": {"200": schema}}} for i in range(50)}
    start = time.monotonic()
    kind, _ = docs.to_text(
        json.dumps({"openapi": "3", "s": {"A": loop}, "paths": paths}), "", "https://x.io"
    )
    assert kind == "openapi" and time.monotonic() - start < 20
    assert docs.to_text("{" * 5 + '"a":' * 9, "", "https://x.io")[0] == "markdown"


def test_one_docker_failure_does_not_lose_the_other_results(tmp_path, monkeypatch):
    from d2c import monitor as m

    row = m.MonitorRow(api="b", ts="2026-01-01T00:00:00Z", health="OK", attempts=["1/1"])

    def one(session, folder, *a):
        if folder.name == "a":
            raise Stop("other", "sandbox error: no space left")
        return row

    entry = ApiEntry(id="a", name="a", docs_url="https://x.io")
    monkeypatch.setattr(m, "connector_dirs", lambda *a: [tmp_path / "a", tmp_path / "b"])
    monkeypatch.setattr(m, "load_connector", lambda *a: (entry, None, None))
    monkeypatch.setattr(m, "monitor_one", one)
    monkeypatch.setattr(Sandbox, "ensure_image", lambda self: "x")
    files = ["--history", str(tmp_path / "h.jsonl"), "--status", str(tmp_path / "s.md")]
    result = CliRunner().invoke(main, ["monitor", *files])
    assert result.exit_code == 0 and "a could not be checked: sandbox error" in result.output
    assert len(m.read_history(tmp_path / "h.jsonl")) == 1
    assert CliRunner().invoke(main, ["monitor", "--strict", *files]).exit_code == 1


def test_docs_text_in_a_table_is_inert():
    assert as_code("a | [x](https://evil.example) `b`\n<img>") == (
        "`a / [x](https://evil.example) 'b' <img>`"
    )


def test_check_file_name_cannot_leave_the_folder():
    with pytest.raises(ValidationError):
        CheckFile(
            api="../../x", docs_url="", docs_sha256="", written_by="", created="", checks=[]
        )  # fmt: skip


def test_unexpected_errors_are_scrubbed(monkeypatch):
    monkeypatch.setenv("DEMO_API_KEY", "a-very-secret-value")

    def boom(*a, **k):
        raise KeyError("a-very-secret-value")

    monkeypatch.setattr("d2c.cli.get_docs", boom)
    result = CliRunner().invoke(main, ["build", "https://example.com/docs"])
    assert result.exit_code == 1 and "KeyError" in result.output
    assert "a-very-secret-value" not in result.output
