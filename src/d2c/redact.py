"""Scrubbing for anything that is logged, cached for sharing, or committed as a fixture."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

REDACTED = "[REDACTED]"

KEY_PATTERNS = [
    re.compile(p)
    for p in (
        r"sk-ant-[A-Za-z0-9_\-]{8,}",
        r"sk-or-[A-Za-z0-9_\-]{8,}",
        r"\b[sr]k_(?:test|live)_[A-Za-z0-9]{8,}",
        r"\bgh[pousr]_[A-Za-z0-9]{20,}",
        r"\bgithub_pat_[A-Za-z0-9_]{20,}",
        r"\b(?:secret|ntn)_[A-Za-z0-9]{30,}",
        r"\bpat-(?:na|eu)\d-[A-Za-z0-9\-]{20,}",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"\bAIza[0-9A-Za-z_\-]{35}",
        r"\bxox[abprs]-[A-Za-z0-9\-]{10,}",
        r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}",
    )
]
EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
SAFE_EMAIL = "user@example.com"

SECRET_NAME = re.compile(
    r"(?i)^(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[-_]?key|apikey|"
    r"appid|access[-_]?token|refresh[-_]?token|token|secret|client[-_]?secret|password|session.*|"
    r"account[-_]?id|customer[-_]?id|x-request-id|cf-ray|report-to|nel)$"
)
# Names that hold a secret in a URL but are ordinary fields in a JSON record.
SECRET_PARAM = re.compile(
    r"(?i)^(key|auth|auth[-_]?token|api[-_]?token|sig|signature|private[-_]?key|pass|pwd|jwt|"
    r"credentials?)$"
)
SECRET_VARIABLE = re.compile(
    r"(?i)^(?!(old)?pwd$).*(key|token|secret|password|passwd|pwd|pat|credentials?)$"
)
# Only these response headers are kept in recordings.
KEPT_HEADERS = {
    "content-type",
    "link",
    "retry-after",
    "x-total-count",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
}


# Credentials given to sandbox runs: value -> one pattern per character. See know_secrets.
_known: dict[str, list[re.Pattern[str]]] = {}
# Fields of a sandbox result that name things. Generated code cannot put a credential there.
NAMES = {"id", "kind", "category", "method"}


def _any_spelling(char: str) -> re.Pattern[str]:
    """One character as itself, percent-encoded (also twice), as + for a space, or as \\uXXXX."""
    percent = "".join(f"%(?:25)*{b:02x}" for b in char.encode())
    plus = r"|\+" if char == " " else ""
    return re.compile(rf"(?i:{re.escape(char)}|{percent}|\\u{ord(char):04x}){plus}")


def _base64_parts(value: str) -> set[str]:
    """What stays the same in base64 when other text, such as "user:", comes before the value."""
    raw, out = value.encode(), set()
    for shift in range(3):
        encoded = base64.b64encode(b"\0" * shift + raw).decode().rstrip("=")
        middle = encoded[(0, 2, 3)[shift] : len(encoded) - (1 if (shift + len(raw)) % 3 else 0)]
        if len(middle) >= 8:
            out |= {middle, middle.replace("+", "-").replace("/", "_")}
    return out


def know_secrets(values: Iterable[str]) -> None:
    """Remember credentials given to a sandbox run, so that they are removed from everything."""
    for value in values:
        if len(value) >= 4 and value not in _known:
            for text in {value} | _base64_parts(value):
                _known[text] = [_any_spelling(c) for c in text]


def _remove(text: str, chars: list[re.Pattern[str]]) -> str:
    """Also removes a value whose end was cut off, if at least half of it is there."""
    enough = min(len(chars), max(8, (len(chars) + 1) // 2))
    head = re.compile("".join(f"(?:{c.pattern})" for c in chars[:enough]))
    out, at = [], 0
    while found := head.search(text, at):
        end = found.end()
        for char in chars[enough:]:
            more = char.match(text, end)
            if not more:
                break
            end = more.end()
        out += [text[at : found.start()], REDACTED]
        at = end
    return "".join(out) + text[at:]


def scrub_known(text: str) -> str:
    for value in sorted(_known, key=len, reverse=True):
        text = _remove(text, _known[value])
    return text


def scrub_strings(value: Any) -> Any:
    """Remove known credentials from every string in a sandbox result."""
    if not _known:
        return value
    if isinstance(value, dict):
        return {k: v if k in NAMES else scrub_strings(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_strings(v) for v in value]
    return scrub_known(value) if isinstance(value, str) else value


def scrub_text(text: str, *, emails: bool = True) -> str:
    text = scrub_known(text)
    for name, value in os.environ.items():
        if len(value) >= 12 and SECRET_VARIABLE.search(name):
            text = text.replace(value, REDACTED)
    for pattern in KEY_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return EMAIL.sub(SAFE_EMAIL, text) if emails else text


def scrub_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:  # not a URL after all
        return scrub_text(url.split("?")[0])
    query = [
        (k, REDACTED if SECRET_NAME.match(k) or SECRET_PARAM.match(k) else scrub_known(v))
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, netloc, scrub_known(parts.path), urlencode(query), ""))


def scrub_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {k.lower(): scrub_text(v) for k, v in headers.items() if k.lower() in KEPT_HEADERS}


def scrub_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: (
                REDACTED
                if SECRET_NAME.match(str(k))
                and isinstance(v, str | int)
                and not isinstance(v, bool)
                else scrub_json(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub_json(v) for v in value]
    return scrub_text(value) if isinstance(value, str) else value


def find_secrets(text: str) -> list[str]:
    """Key-shaped strings and non-placeholder emails, for the fixtures test."""
    hits = [m.group(0)[:12] + "..." for p in KEY_PATTERNS for m in p.finditer(text)]
    hits += [m.group(0) for m in EMAIL.finditer(text) if not m.group(0).endswith("example.com")]
    return hits
