"""Fetch API documentation and turn it into a hashed, plain-text snapshot.

Docs are untrusted input. Nothing here (or downstream) executes or obeys them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path
from typing import Any

import httpx
import yaml

from d2c import __version__
from d2c.config import MAX_DOC_CHARS
from d2c.netguard import check_public_url, get_limited, public_client

log = logging.getLogger("d2c.docs")
MAX_BYTES = 8_000_000
USER_AGENT = f"docs2connector/{__version__}"


@dataclass(frozen=True)
class Snapshot:
    url: str
    docs_type: str
    sha256: str
    text: str
    fetched_at: str
    truncated: bool = False
    full_chars: int = 0

    def meta(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("text")
        return data


def get_public(url: str, *, max_redirects: int = 5) -> httpx.Response:
    """GET with the public-address check repeated on every redirect hop."""
    with public_client(USER_AGENT) as client:
        for _ in range(max_redirects + 1):
            check_public_url(url)
            r = get_limited(client, url, max_bytes=MAX_BYTES)
            if not r.is_redirect:
                return r.raise_for_status()
            url = str(r.url.join(r.headers["location"]))
    raise ValueError("too many redirects")


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "button", "select"}
    BLOCK = {"p", "div", "section", "br", "ul", "ol", "table", "tr", "pre", "article", "dl", "dt"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in ("td", "th", "dd"):
            self.out.append(" | ")
        elif tag in self.BLOCK:
            self.out.append("\n")
        if tag == "pre":
            self.pre += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK:
            self.out.append("\n")
        if tag == "pre":
            self.pre = max(0, self.pre - 1)

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data if self.pre else re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    return normalise("".join(parser.out))


def normalise(text: str) -> str:
    lines = [ln.replace("\u00a0", " ").rstrip(" \t") for ln in text.splitlines()]
    return re.sub(r"\n\s*\n+", "\n\n", "\n".join(lines)).strip() + "\n"


class _NoAliases(yaml.SafeLoader):
    """YAML aliases can make a tiny file unfold into gigabytes."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("aliases are not supported")
        return super().compose_node(parent, index)


# Real API descriptions need far less. Schemas may refer to themselves and be used many times.
MAX_SHAPES = 500_000
MAX_NESTING = 25
MAX_CONDENSED = 20_000_000
MAX_SECONDS = 30


class _Work:
    """What may still be spent on one document."""

    def __init__(self) -> None:
        self.shapes = MAX_SHAPES
        self.chars = MAX_CONDENSED
        self.deadline = time.monotonic() + MAX_SECONDS

    def spend(self, text: str) -> str:
        self.chars -= len(text)
        if self.chars < 0 or time.monotonic() > self.deadline:
            raise ValueError("the OpenAPI file unfolds into too much text")
        return text


def _deref(node: Any, root: dict[str, Any]) -> Any:
    seen = 0
    while isinstance(node, dict) and "$ref" in node and seen < 8:
        target: Any = root
        for part in str(node["$ref"]).lstrip("#/").split("/"):
            target = target.get(part, {}) if isinstance(target, dict) else {}
        node, seen = target, seen + 1
    return node


def _shape(schema: Any, root: dict[str, Any], left: _Work, depth: int = 0, nesting: int = 0) -> str:
    left.shapes -= 1
    if left.shapes < 0 or nesting > MAX_NESTING:
        return "any"
    schema, nesting = _deref(schema, root), nesting + 1
    if not isinstance(schema, dict):
        return "any"
    for combo in ("allOf", "oneOf", "anyOf"):
        if schema.get(combo):
            return "|".join(_shape(s, root, left, depth, nesting) for s in schema[combo][:3])
    if schema.get("type") == "array" or "items" in schema:
        return f"[{_shape(schema.get('items', {}), root, left, depth, nesting)}]"
    props = schema.get("properties")
    if props:
        if depth >= 2:
            return "object"
        inner = [
            f"{k}: {_shape(v, root, left, depth + 1, nesting)}"
            for k, v in islice(props.items(), 30)
        ]
        return "{" + ", ".join(inner) + "}"
    if isinstance(schema.get("additionalProperties"), dict):
        value = _shape(schema["additionalProperties"], root, left, depth + 1, nesting)
        return "{<key>: " + value + "}"
    return str(schema.get("type", "any"))


def condense_openapi(doc: dict[str, Any]) -> str:
    """OpenAPI is verbose; keep every operation, parameter, status and response shape as text."""
    left = _Work()
    info = doc.get("info", {})
    out = [f"# {info.get('title', 'API')} (OpenAPI {doc.get('openapi') or doc.get('swagger')})"]
    out.append(f"version: {info.get('version', '')}")
    servers = [s.get("url", "") for s in doc.get("servers", [])]
    if doc.get("host"):
        servers.append(f"https://{doc['host']}{doc.get('basePath', '')}")
    out.append(f"servers: {', '.join(servers) or 'not stated'}")
    out.append(normalise(str(info.get("description", ""))))
    schemes = doc.get("components", {}).get("securitySchemes") or doc.get("securityDefinitions")
    if schemes:
        out.append(f"security schemes: {json.dumps(schemes, default=str)}")
    out.append(f"global security: {json.dumps(doc.get('security', []), default=str)}")
    for path, item in doc.get("paths", {}).items():
        for method in ("get", "post", "put", "patch", "delete"):
            op = item.get(method)
            if not op:
                continue
            out.append(f"\n## {method.upper()} {path}")
            words = [op.get("summary", ""), op.get("description", "")]
            out.append(" ".join(str(w).strip() for w in words if w)[:700])
            for raw in [*item.get("parameters", []), *op.get("parameters", [])]:
                p = _deref(raw, doc)
                schema = _deref(p.get("schema", p), doc)
                extra = {
                    k: schema[k] for k in ("enum", "default", "minimum", "maximum") if k in schema
                }
                limits = left.spend(" " + json.dumps(extra, default=str)) if extra else ""
                need = "required" if p.get("required") else "optional"
                note = " ".join(str(p.get("description", "")).split())[:300]
                out.append(
                    f"- {p.get('in')} param {p.get('name')} ({schema.get('type', 'any')}, {need})"
                    f"{limits}: {left.spend(note)}"
                )
            if op.get("requestBody"):
                content = _deref(op["requestBody"], doc).get("content", {})
                for ctype, media in list(content.items())[:1]:
                    out.append(
                        f"- body {ctype}: {left.spend(_shape(media.get('schema', {}), doc, left))}"
                    )
            for status, raw in op.get("responses", {}).items():
                resp = _deref(raw, doc)
                content = resp.get("content", {})
                media_types: list[Any] = list(content.values())
                schema = media_types[0].get("schema") if media_types else None
                schema = schema or resp.get("schema")
                shape = left.spend(_shape(schema, doc, left)) if schema else ""
                note = " ".join(str(resp.get("description", "")).split())[:120]
                out.append(f"- response {status}: {note} {shape[:900]}")
    return normalise("\n".join(out))


def to_text(body: str, content_type: str, url: str) -> tuple[str, str]:
    """Return (docs_type, text)."""
    head = body.lstrip()[:200].lower()
    if head.startswith("{") or re.search(r"\.(json|ya?ml)$", url.split("?")[0]):
        try:
            is_json = head.startswith("{")
            doc = json.loads(body) if is_json else yaml.load(body, _NoAliases)  # noqa: S506
        except (ValueError, yaml.YAMLError, RecursionError) as e:
            log.warning("%s could not be parsed (%s); it is read as text", url, type(e).__name__)
            doc = None
        if isinstance(doc, dict) and ("openapi" in doc or "swagger" in doc):
            try:
                return "openapi", condense_openapi(doc)
            except (AttributeError, TypeError, KeyError) as e:
                log.warning("%s is not valid OpenAPI (%s); it is read as text", url, e)
    if "html" in content_type or head.startswith(("<!doctype", "<html")):
        return "html", html_to_text(body)
    return "markdown", normalise(body)


def make_snapshot(url: str, docs_type: str, text: str) -> Snapshot:
    digest = hashlib.sha256(text.encode()).hexdigest()
    cut = len(text) > MAX_DOC_CHARS
    if cut:
        log.warning("docs are %d chars; only the first %d are used", len(text), MAX_DOC_CHARS)
    return Snapshot(
        url=url,
        docs_type=docs_type,
        sha256=digest,
        text=text[:MAX_DOC_CHARS],
        fetched_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        truncated=cut,
        full_chars=len(text),
    )


def fetch(url: str) -> Snapshot:
    r = get_public(url)
    docs_type, text = to_text(r.text, r.headers.get("content-type", ""), url)
    if len(text) < 200:
        raise ValueError(f"only {len(text)} characters of text at {url}; is it rendered by script?")
    return make_snapshot(url, docs_type, text)


def save(snapshot: Snapshot, directory: Path, name: str, *, with_text: bool = True) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.json").write_text(json.dumps(snapshot.meta(), indent=2) + "\n")
    if with_text:
        (directory / f"{name}.txt").write_text(snapshot.text)


def load(directory: Path, name: str) -> Snapshot | None:
    meta, text = directory / f"{name}.json", directory / f"{name}.txt"
    if not (meta.is_file() and text.is_file()):
        return None
    return Snapshot(**json.loads(meta.read_text()), text=text.read_text())
