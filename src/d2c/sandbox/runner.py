"""Host side of the sandbox. Generated code only ever runs through here."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from d2c.redact import know_secrets, scrub_strings, scrub_text, scrub_url
from d2c.sandbox.static_check import check_source

log = logging.getLogger("d2c.sandbox")
HERE = Path(__file__).parent
IMAGE_FILES = ("Dockerfile", "requirements.txt", "harness.py", "proxy.py")
MAX_OUTPUT = 40_000_000  # the result line, with recordings
MAX_STDERR = 2_000_000  # stray prints and warnings
MIN_DOCKER = 28  # the first version that can cut a network off from the host
_build_lock = threading.Lock()
_active: set[str] = set()  # runs that have containers or networks right now


class SandboxError(RuntimeError):
    """The sandbox itself could not run (Docker missing, image build failed...)."""


@dataclass
class SandboxResult:
    results: list[dict[str, Any]] = field(default_factory=list)
    load_error: str | None = None
    violations: list[str] = field(default_factory=list)
    timed_out: bool = False
    http_log: list[dict[str, Any]] = field(default_factory=list)
    recordings: list[dict[str, Any]] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    tunnels: int = 0  # connections the proxy let through
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return (
            not (self.load_error or self.violations or self.timed_out)
            and bool(self.results)
            and all(r["passed"] for r in self.results)
        )


def _docker(*args: str, timeout: float = 60, **kw: Any) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False, **kw
        )
    except FileNotFoundError:
        raise SandboxError("Docker is not installed; the sandbox requires it") from None


def image_tag() -> str:
    digest = hashlib.sha256()
    for name in IMAGE_FILES:
        digest.update((HERE / name).read_bytes())
    return f"d2c-sandbox:{digest.hexdigest()[:12]}"


def docker_available() -> bool:
    try:
        return _docker("info", "--format", "{{.OSType}}", timeout=15).stdout.strip() == "linux"
    except (SandboxError, subprocess.TimeoutExpired):
        return False


def require_isolation() -> None:
    """Older versions ignore the option that hides the host from an internal network."""
    version = _docker("version", "--format", "{{.Server.Version}}").stdout.strip()
    major = re.match(r"\d+", version)
    if not major or int(major[0]) < MIN_DOCKER:
        raise SandboxError(f"Docker {MIN_DOCKER} or newer is required, found {version or 'none'}")


def _limited(seconds: int, *command: str) -> list[str]:
    """Arguments after the image. The limit holds inside the container, so generated code also ends
    when `d2c` itself was killed and nobody is left to stop it."""
    return ["-s", "KILL", str(seconds), "python", "-I", *command]


def stop_all() -> None:
    """Remove what the current runs left. For the moment `d2c` is told to stop."""
    for run_id in list(_active):
        _docker("rm", "-f", run_id, f"{run_id}-proxy")
        _docker("network", "rm", f"{run_id}-net")


# Every sandbox container gets these. No mounts, ever: code goes in on stdin.
LOCKDOWN = [
    "--rm",
    "--read-only",
    "--user=65534:65534",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--pids-limit=64",
    "--memory=256m",
    "--memory-swap=256m",
    "--cpus=1",
    "--ulimit=nofile=256:256",
    "--ipc=none",
]


class Sandbox:
    def __init__(self, audit_log: Path | None = None) -> None:
        self.audit_log = audit_log
        self._lock = threading.Lock()
        self._isolation_checked = False

    def ensure_image(self) -> str:
        tag = image_tag()
        with _build_lock:
            if not self._isolation_checked:
                if not docker_available():
                    raise SandboxError("Docker is not running; start it and try again")
                require_isolation()
                self._isolation_checked = True
            if _docker("image", "inspect", tag).returncode == 0:
                return tag
            log.info("building sandbox image %s", tag)
            built = _docker("build", "-q", "-t", tag, str(HERE), timeout=600)
            if built.returncode:
                raise SandboxError(f"sandbox image build failed: {built.stderr[-800:]}")
        return tag

    def run(
        self,
        *,
        connector: str,
        mode: str,
        hosts: set[str],
        checks: list[dict[str, Any]] | None = None,
        tests: str = "",
        http_mode: str = "live",
        recordings: list[dict[str, Any]] | None = None,
        credentials: dict[str, str] | None = None,
        timeout_s: int = 90,
        min_interval: float = 0.0,
        label: str = "",
    ) -> SandboxResult:
        """Statically check, then run. `credentials` maps env var names to values for this run."""
        violations = check_source(connector)
        if mode == "tests":
            violations += [f"tests: {v}" for v in check_source(tests, extra_imports={"connector"})]
        if violations:
            self._audit(label, mode, hosts, connector, tests, outcome="refused", why=violations)
            return SandboxResult(violations=violations)
        know_secrets((credentials or {}).values())
        nonce = secrets.token_hex(16)
        payload = {
            "nonce": nonce,
            "secret_names": list(credentials or {}),
            "mode": mode,
            "connector": connector,
            "checks": checks or [],
            "tests": tests,
            "http": {
                "mode": http_mode,
                "recordings": recordings or [],
                "min_interval": min_interval,
            },
        }
        tag = self.ensure_image()
        started = time.monotonic()
        run_id = f"d2c-{os.getpid()}-{secrets.token_hex(6)}"
        online = http_mode != "replay"
        blocked: list[str] = []
        tunnels = 0
        _active.add(run_id)
        try:
            net = ["--network=none"]
            if online:
                net = self._open_network(run_id, tag, hosts, timeout_s)
            env = dict(os.environ)
            args = ["run", "-i", f"--name={run_id}", "--log-driver=none", *LOCKDOWN, *net]
            args.append("--entrypoint=timeout")
            args.append("--tmpfs=/scratch:rw,noexec,nosuid,nodev,size=16m,mode=1777")
            for name, value in (credentials or {}).items():
                env[name] = value  # passed by name, so the value never shows up in argv
                args += ["-e", name]
            timed_out, stdout, stderr = self._execute(
                [*args, tag, *_limited(timeout_s + 30, "/app/harness.py")],
                json.dumps(payload),
                env,
                run_id,
                timeout_s,
            )
        finally:
            if online:
                blocked, tunnels = self._close_network(run_id)
            _active.discard(run_id)
        result = SandboxResult(timed_out=timed_out, blocked=blocked, tunnels=tunnels)
        result.seconds = round(time.monotonic() - started, 2)
        line = next((ln for ln in stdout.splitlines() if ln.startswith(nonce)), None)
        if line:
            data = json.loads(line[len(nonce) :])
            requests = [*data["http_log"], *data.get("recordings", [])]
            for row in requests + [h for r in data["results"] for h in r.get("http", [])]:
                row["url"] = scrub_url(row["url"])  # first: it knows where a URL keeps secrets
            data = scrub_strings(data)
            result.results = data["results"]
            result.load_error = data["load_error"]
            result.http_log = [
                # `fault` marks an answer the harness made up, so nobody takes it for the API's own
                {k: e[k] for k in ("method", "url", "status", "fault") if k in e}
                for e in data["http_log"]
            ]
            result.recordings = data.get("recordings", [])
            for r in result.results:
                r["message"] = scrub_text(r["message"])
                for h in r.get("http", []):
                    h["body_start"] = scrub_text(h.get("body_start", ""))
        elif not timed_out:
            tail = re.sub(r"0x[0-9a-f]+", "0x..", scrub_text(stderr[-20_000:]))[-500:]
            result.load_error = f"sandbox produced no result: {tail}"
        outcome = "timeout" if timed_out else ("ok" if result.ok else "failures")
        self._audit(label, mode, hosts, connector, tests, outcome=outcome, result=result)
        return result

    def _execute(
        self, args: list[str], stdin: str, env: dict[str, str], name: str, timeout_s: int
    ) -> tuple[bool, str, str]:
        proc = subprocess.Popen(
            ["docker", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        flooded = threading.Event()

        def feed(pipe: IO[bytes]) -> None:
            with contextlib.suppress(OSError), pipe:
                pipe.write(stdin.encode())

        def drain(pipe: IO[bytes], limit: int, into: bytearray) -> None:
            while chunk := os.read(pipe.fileno(), 65536):
                if len(into) + len(chunk) > limit:
                    flooded.set()
                    proc.kill()
                    return
                into += chunk

        out, err = bytearray(), bytearray()
        jobs: list[tuple[Any, tuple[Any, ...]]] = [
            (feed, (proc.stdin,)),
            (drain, (proc.stdout, MAX_OUTPUT, out)),
            (drain, (proc.stderr, MAX_STDERR, err)),
        ]
        workers = [threading.Thread(target=f, args=args, daemon=True) for f, args in jobs]
        for w in workers:
            w.start()
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _docker("kill", name)
            proc.kill()
            proc.wait()
            return True, "", ""
        for w in workers:
            w.join(timeout=10)
        if flooded.is_set():
            _docker("kill", name)
            return False, "", "the code printed too much and was stopped"
        return False, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    def _open_network(self, run_id: str, tag: str, hosts: set[str], timeout_s: int) -> list[str]:
        """An internal network with no route out, plus a proxy that only reaches `hosts`."""
        net, proxy = f"{run_id}-net", f"{run_id}-proxy"
        steps = [
            # "isolated": without it, the network has an address of the host's in it.
            (
                "network",
                "create",
                "--internal",
                "--ipv6=false",
                "-o",
                "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                net,
            ),
            (
                "create",
                f"--name={proxy}",
                "--entrypoint=timeout",
                *LOCKDOWN[1:],
                tag,
                *_limited(timeout_s + 60, "/app/proxy.py", ",".join(hosts)),
            ),
            ("network", "connect", net, proxy),
            ("start", proxy),
        ]
        for step in steps:
            done = _docker(*step)
            if done.returncode:
                raise SandboxError(f"sandbox network setup failed: {done.stderr[-300:]}")
        fmt = f'{{{{(index .NetworkSettings.Networks "{net}").IPAddress}}}}'
        address = _docker("inspect", "-f", fmt, proxy).stdout.strip()
        for _ in range(50):
            if '"ready"' in _docker("logs", proxy).stdout:
                break
            time.sleep(0.1)
        else:
            raise SandboxError("the egress proxy did not start")
        url = f"http://{address}:3128"
        return [f"--network={net}", "--dns=127.0.0.1", "-e", f"HTTPS_PROXY={url}", "-e",
                f"HTTP_PROXY={url}"]  # fmt: skip

    def _close_network(self, run_id: str) -> tuple[list[str], int]:
        """Remove everything; return what the proxy refused and how often it let code through."""
        net, proxy = f"{run_id}-net", f"{run_id}-proxy"
        logs = _docker("logs", proxy).stdout.splitlines()
        rows = [json.loads(ln) for ln in logs if ln.startswith("{")]
        _docker("rm", "-f", run_id)
        _docker("rm", "-f", proxy)
        _docker("network", "rm", net)
        events = [r.get("event") for r in rows]
        blocked = [scrub_text(r["target"]) for r in rows if r.get("event") == "blocked"]
        return blocked, events.count("tunnel")

    def _audit(
        self,
        label: str,
        mode: str,
        hosts: set[str],
        connector: str,
        tests: str,
        *,
        outcome: str,
        why: list[str] | None = None,
        result: SandboxResult | None = None,
    ) -> None:
        if not self.audit_log:
            return
        sources = self.audit_log.parent / "sandbox-sources"
        sources.mkdir(parents=True, exist_ok=True)
        for text in filter(None, (connector, tests)):
            (sources / f"{hashlib.sha256(text.encode()).hexdigest()}.py").write_text(text)
        row: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "label": label,
            "mode": mode,
            "hosts": sorted(hosts),
            "connector_sha256": hashlib.sha256(connector.encode()).hexdigest(),
            "tests_sha256": hashlib.sha256(tests.encode()).hexdigest() if tests else None,
            "outcome": outcome,
        }
        if why:
            row["violations"] = why
        if result:
            row["seconds"] = result.seconds
            row["requests"] = [
                f"{h['method']} {h['url']} -> {h['status']}" for h in result.http_log
            ]
            row["tunnels"] = result.tunnels
            row["blocked"] = result.blocked
        with self._lock, self.audit_log.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
