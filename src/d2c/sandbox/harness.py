"""Runs inside the sandbox container. Reads one JSON payload on stdin, writes one JSON line.

Payload: connector (source), mode ("checks" | "tests"), checks, tests, http (transport settings).
The scoring logic for the frozen official checks lives here, away from any agent.
"""

import importlib
import json
import os
import re
import sys
import time
import traceback
import types
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit

import httpx

MAX_BODY = 3_000_000


class NoEndpoint(Exception):
    pass


class RequestLimit(BaseException):
    """BaseException so a connector's broad `except Exception` cannot swallow it."""


class CheckFailed(Exception):
    pass


# Same names as SECRET_NAME and SECRET_PARAM in d2c.redact: recordings hold a placeholder for them.
SECRET_PARAM = re.compile(
    r"(?i)^(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[-_]?key|apikey|"
    r"appid|access[-_]?token|refresh[-_]?token|token|secret|client[-_]?secret|password|session.*|"
    r"account[-_]?id|customer[-_]?id|x-request-id|cf-ray|report-to|nel|"
    r"key|auth|auth[-_]?token|api[-_]?token|sig|signature|private[-_]?key|pass|pwd|jwt|"
    r"credentials?)$"
)
SECRETS = []  # this run's credentials, see main


def hide(text):
    """Remove credentials before a text is cut. The host does it again, more thoroughly."""
    for value in SECRETS:
        for spelling in (value, quote(value), quote(value, safe=""), quote_plus(value)):
            text = text.replace(spelling, "[REDACTED]")
    return text


def norm_url(url):
    p = urlsplit(url)
    pairs = [
        (k, "[REDACTED]" if SECRET_PARAM.match(k) else v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
    ]
    query = urlencode(sorted(pairs))
    return f"{p.scheme}://{p.netloc.rsplit('@', 1)[-1].lower()}{p.path.rstrip('/')}?{query}"


class Wire:
    """Patches httpx's transport to log, limit, record, replay and inject faults."""

    def __init__(self, cfg):
        self.mode = cfg.get("mode", "live")
        self.limit = cfg.get("max_requests", 60)
        self.interval = cfg.get("min_interval", 0.0) if self.mode != "replay" else 0.0
        self.tape = {}
        for r in cfg.get("recordings", []):
            self.tape.setdefault(f"{r['method']} {norm_url(r['url'])}", r)
        self.log = []
        self.count = 0
        self.last = 0.0
        self.fault = None
        self.fault_at = None
        self.retry_gap = None
        original = httpx.HTTPTransport.handle_request
        wire = self

        def handle(transport, request):
            return wire.handle(lambda: original(transport, request), request)

        httpx.HTTPTransport.handle_request = handle

        async def no_async(transport, request):
            raise httpx.UnsupportedProtocol("async transport is disabled in the sandbox")

        httpx.AsyncHTTPTransport.handle_async_request = no_async

    def note(self, request, status, body):
        row = {"method": request.method, "url": str(request.url), "status": status}
        self.log.append(row | {"body_start": hide(" ".join(body.split()))[:350]})

    def handle(self, send, request):
        self.count += 1
        if self.count > self.limit:
            raise RequestLimit(f"more than {self.limit} HTTP requests")
        url = str(request.url)
        if self.fault_at is not None and self.retry_gap is None:
            self.retry_gap = time.monotonic() - self.fault_at
        if self.fault:
            status, headers = self.fault
            self.fault = None
            self.fault_at = time.monotonic()
            self.log.append({"method": request.method, "url": url, "status": status, "fault": True})
            return httpx.Response(status, headers=headers, json={"error": "injected by harness"})
        key = f"{request.method} {norm_url(url)}"
        if self.mode == "replay":
            r = self.tape.get(key)
            if r is None:
                self.log.append({"method": request.method, "url": url, "status": None})
                raise httpx.ConnectError(f"no recording for {key}", request=request)
            self.note(request, r["status"], r["body"])
            return httpx.Response(r["status"], headers=r["headers"], content=r["body"].encode())
        wait = self.last + self.interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()
        response = send()
        body = response.read()
        self.note(request, response.status_code, body[:2000].decode("utf-8", "replace"))
        headers = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        if self.mode == "record" and len(body) <= MAX_BODY:
            self.tape[key] = {
                "method": request.method,
                "url": url,
                "status": response.status_code,
                "headers": headers,
                "body": body.decode("utf-8", "replace"),
            }
        return httpx.Response(response.status_code, headers=headers, content=response.content)


def load(source, name):
    module = types.ModuleType(name)
    module.__file__ = f"{name}.py"
    sys.modules[name] = module
    exec(compile(source, f"{name}.py", "exec"), module.__dict__)  # noqa: S102
    return module


def dig(value: Any, path: str) -> Any:
    """Resolve a dot path. Lists are entered through their first element."""
    if not path:
        return value
    for part in path.split("."):
        if isinstance(value, list):
            value = value[0] if value else None
        if not isinstance(value, dict) or part not in value:
            raise KeyError(path)
        value = value[part]
    return value


def match_endpoint(endpoints, url):
    """Find the connector endpoint whose URL template fits a concrete URL."""
    target = url.split("?")[0].rstrip("/")
    best = None
    for eid, e in endpoints.items():
        if e.get("method", "GET").upper() != "GET":
            continue
        template = e["url"].split("?")[0].rstrip("/")
        names = re.findall(r"{([^{}]+)}", template)
        parts = re.split(r"{[^{}]+}", template)
        found = re.fullmatch("([^/]+?)".join(re.escape(p) for p in parts), target)
        if found and (best is None or len(names) < len(best[1])):
            best = (eid, dict(zip(names, found.groups(), strict=True)))
    if best is None:
        raise NoEndpoint(f"connector has no endpoint for {target}")
    return best


def identity(record, id_field):
    if id_field:
        try:
            return json.dumps(dig(record, id_field), sort_keys=True, default=str)
        except KeyError:
            raise CheckFailed(f"record has no id field {id_field!r}") from None
    return json.dumps(record, sort_keys=True, default=str)


def need_fields(record, fields):
    if not isinstance(record, dict):
        raise CheckFailed(f"record is a {type(record).__name__}, expected a dict")
    missing = []
    for f in fields:
        try:
            dig(record, f)
        except KeyError:
            missing.append(f)
    if missing:
        raise CheckFailed(f"missing fields {missing}; record has {sorted(record)[:20]}")


class Checker:
    def __init__(self, module, wire, credentials):
        self.m = module
        self.wire = wire
        self.credentials = credentials

    def client(self, credentials=None):
        return self.m.Connector(credentials=credentials or self.credentials or None)

    def target(self, check):
        eid, path_params = match_endpoint(self.m.ENDPOINTS, check["url"])
        return eid, {**path_params, **check.get("params", {})}

    def pages(self, check, n):
        eid, params = self.target(check)
        out = []
        for page in self.client().list_pages(eid, params, max_pages=n):
            out.append(list(page))
            if len(out) >= n:
                break
        return out

    def list_records(self, check):
        pages = self.pages(check, 1)
        records = pages[0] if pages else []
        if len(records) < check.get("min_records", 1):
            raise CheckFailed(f"got {len(records)} records, need {check.get('min_records', 1)}")
        need_fields(records[0], check.get("expected_fields", []))

    def pagination(self, check):
        want = check.get("pages", 3)
        pages = self.pages(check, want)
        if len(pages) < want:
            raise CheckFailed(f"got {len(pages)} pages, need {want}")
        seen = set()
        for i, page in enumerate(pages, 1):
            if not page:
                raise CheckFailed(f"page {i} is empty")
            ids = {identity(r, check.get("id_field", "")) for r in page}
            if ids & seen:
                raise CheckFailed(f"page {i} repeats {len(ids & seen)} records")
            seen |= ids

    def pagination_stop(self, check):
        eid, params = self.target(check)
        got = sum(1 for _ in self.client().list(eid, params))
        want = check["expected_total"]
        # Exact for small collections; 5% of slack lets big live ones grow without failing.
        if abs(got - want) > want // 20:
            raise CheckFailed(f"iterated {got} records, expected {want}")

    def get_by_id(self, check):
        eid, params = self.target(check)
        record = self.client().get(eid, params)
        need_fields(record, check.get("expected_fields", []))
        for field, value in check.get("expect", {}).items():
            got = dig(record, field)
            if str(got) != str(value):
                raise CheckFailed(f"{field} is {str(got)[:80]!r}, expected {str(value)[:80]!r}")

    def filter(self, check):
        base = {**check, "params": check.get("baseline_params", {})}
        with_filter = self.pages(check, 1)
        without = self.pages(base, 1)
        a = [identity(r, check.get("id_field", "")) for p in with_filter for r in p]
        b = [identity(r, check.get("id_field", "")) for p in without for r in p]
        if not a:
            raise CheckFailed("filtered list is empty")
        if a == b:
            raise CheckFailed("the filter did not change the results")

    def not_found(self, check):
        eid, params = self.target(check)
        try:
            self.client().get(eid, params)
        except self.m.NotFoundError:
            return
        except self.m.ConnectorError as e:
            raise CheckFailed(f"raised {type(e).__name__} instead of NotFoundError") from None
        raise CheckFailed("no error was raised for an unknown id")

    def invalid_auth(self, check):
        eid, params = self.target(check)
        bogus = {name: "invalid-credential" for name in check["env_vars"]}
        try:
            for _ in self.client(bogus).list_pages(eid, params, max_pages=1):
                break
        except self.m.AuthError:
            return
        except self.m.ConnectorError as e:
            raise CheckFailed(f"raised {type(e).__name__} instead of AuthError") from None
        raise CheckFailed("an invalid credential was accepted")

    def retry_429(self, check):
        self.wire.fault_at = self.wire.retry_gap = None
        self.wire.fault = (429, {"Retry-After": "1"})
        try:
            self.list_records(check)
        finally:
            self.wire.fault = None
        if self.wire.retry_gap is None:
            raise CheckFailed("the 429 was never retried")
        if self.wire.retry_gap < 0.9:
            raise CheckFailed(f"retried after {self.wire.retry_gap:.1f}s, ignoring Retry-After: 1")


CATEGORY = {
    "list_records": "schema",
    "pagination": "pagination",
    "pagination_stop": "pagination",
    "get_by_id": "schema",
    "filter": "params",
    "not_found": "errors",
    "invalid_auth": "auth",
    "retry_429": "rate_limit",
}


def clean(text, limit=600):
    return re.sub(r"0x[0-9a-fA-F]+", "0x..", hide(str(text)))[:limit]


def describe(e, where="connector.py"):
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == where]
    at = f" (at {where}:{frames[-1].lineno} in {frames[-1].name})" if frames else ""
    return clean(f"{type(e).__name__}: {e}{at}")


def categorise(kind, e):
    names = {c.__name__ for c in type(e).__mro__}
    if isinstance(e, NoEndpoint):
        return "schema"
    if isinstance(e, RequestLimit):
        return "pagination"
    if "AuthError" in names:
        return "auth"
    if "RateLimitError" in names:
        return "rate_limit"
    if isinstance(e, httpx.TimeoutException):
        return "timeout"
    return CATEGORY.get(kind, "other")


def run_checks(module, wire, payload):
    checker = Checker(module, wire, payload.get("credentials"))
    results = []
    for check in payload["checks"]:
        wire.count = 0
        row = {"id": check["id"], "kind": check["kind"], "required": check.get("required", True)}
        try:
            getattr(checker, check["kind"])(check)
            row |= {"passed": True, "category": None, "message": ""}
        except (Exception, RequestLimit) as e:
            row |= {
                "passed": False,
                "category": categorise(check["kind"], e),
                "message": describe(e),
            }
        results.append(row)
    return results


def run_tests(wire, payload):
    tests = load(payload["tests"], "connector_tests")
    results = []
    for name, fn in list(vars(tests).items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        wire.count = 0
        start = len(wire.log)
        try:
            fn()
            results.append({"id": name, "passed": True, "message": ""})
        except (Exception, RequestLimit) as e:
            where = describe(e)
            line = [f for f in traceback.extract_tb(e.__traceback__) if "tests" in f.filename]
            src = payload["tests"].splitlines()[line[-1].lineno - 1].strip() if line else ""
            results.append(
                {
                    "id": name,
                    "passed": False,
                    "message": where + (f" | test line: {clean(src, 200)}" if src else ""),
                    "http": wire.log[start:][-6:],
                }
            )
    return results


def main():
    real_stdout, sys.stdout = sys.stdout, sys.stderr  # stray prints must not mix with the result
    payload = json.loads(sys.stdin.read())
    SECRETS.extend(v for n in payload["secret_names"] if len(v := os.environ.get(n, "")) >= 4)
    out = {"load_error": None, "results": []}
    wire = Wire(payload.get("http", {}))
    # Import everything the connector may use before running it.
    for name in ("email.utils", "xml.etree.ElementTree", "urllib.parse"):
        importlib.import_module(name)
    try:
        module = load(payload["connector"], "connector")
        for attr in ("Connector", "ENDPOINTS", "ConnectorError", "NotFoundError", "AuthError"):
            if not hasattr(module, attr):
                raise AttributeError(f"connector does not define {attr}")
    except Exception as e:
        out["load_error"] = describe(e)
    if out["load_error"] is None:
        try:
            if payload["mode"] == "checks":
                out["results"] = run_checks(module, wire, payload)
            else:
                out["results"] = run_tests(wire, payload)
        except Exception as e:
            out["load_error"] = describe(e, "connector_tests.py")
    out["http_log"] = wire.log[-300:]
    if wire.mode == "record":
        out["recordings"] = list(wire.tape.values())
    real_stdout.write("\n" + payload["nonce"] + json.dumps(out) + "\n")
    real_stdout.flush()


if __name__ == "__main__":
    main()
