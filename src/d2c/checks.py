"""Official checks: the model, raw-API validation, and frozen YAML files."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2c.rawapi import RawAPI, RawError, dig, is_xml, normalise_record, records_at
from d2c.redact import scrub_text

log = logging.getLogger("d2c.checks")
Scalar = str | int | float | bool
Kind = Literal[
    "list_records",
    "pagination",
    "pagination_stop",
    "get_by_id",
    "filter",
    "not_found",
    "retry_429",
    "invalid_auth",
]
MAX_STOP_PAGES = 12
# What each kind asks of a connector, in plain words. Used in the benchmark report.
KINDS: dict[Kind, str] = {
    "list_records": "fetch a list of records with the expected fields",
    "get_by_id": "fetch one record and get the right values",
    "pagination": "go through several pages without repeating records",
    "pagination_stop": "read a whole collection and stop at the end",
    "filter": "narrow a list with a filter",
    "not_found": "report clearly that a record does not exist",
    "retry_429": 'wait and try again when the API says "too many requests"',
    "invalid_auth": "report clearly that a key is wrong (only for APIs that need one)",
}


class Paging(BaseModel):
    model_config = ConfigDict(extra="ignore")
    style: Literal["page", "offset", "cursor", "next_url", "link_header"]
    param: str | None = None
    start: int | str | None = None
    step: int | None = None
    next_path: str | None = None

    @model_validator(mode="after")
    def _complete(self) -> Paging:
        if self.style in ("page", "offset") and (not self.param or self.start is None):
            raise ValueError(f"{self.style} paging needs param and start")
        if self.style in ("cursor", "next_url") and not self.next_path:
            raise ValueError(f"{self.style} paging needs next_path")
        return self


class Check(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: Kind
    description: str = ""
    required: bool = True
    url: str = Field(pattern=r"^https://[^?#\s{}]+$")
    params: dict[str, Scalar] = Field(default_factory=dict)
    records_path: str = ""
    expected_fields: list[str] = Field(default_factory=list)
    min_records: int = 1
    id_field: str = ""
    pages: int = 3
    paging: Paging | None = None
    expected_total: int | None = None
    expect: dict[str, Scalar] = Field(default_factory=dict)
    baseline_params: dict[str, Scalar] = Field(default_factory=dict)
    env_vars: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _needs(self) -> Check:
        if self.kind in ("pagination", "pagination_stop") and not self.paging:
            raise ValueError(f"check {self.id}: {self.kind} needs paging")
        if self.kind in ("list_records", "retry_429") and not self.expected_fields:
            raise ValueError(f"check {self.id}: {self.kind} needs expected_fields")
        if self.kind == "invalid_auth" and not self.env_vars:
            raise ValueError(f"check {self.id}: invalid_auth needs env_vars")
        return self

    def compact(self) -> dict[str, Any]:
        return self.model_dump(exclude_defaults=True) | {"id": self.id, "kind": self.kind}


class CheckFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api: str = Field(pattern=r"^[a-z0-9_-]+$")  # it is also a file name
    version: int = 1
    docs_url: str
    docs_sha256: str
    written_by: str
    provenance: Literal["auto", "human-reviewed"] = "auto"
    created: str
    discarded: list[str] = Field(default_factory=list)
    checks: list[Check]

    def digest(self) -> str:
        blob = json.dumps([c.model_dump() for c in self.checks], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:12]

    def for_harness(self) -> list[dict[str, Any]]:
        return [c.model_dump() for c in self.checks]


def to_yaml(f: CheckFile) -> str:
    data = f.model_dump(exclude={"checks"}, exclude_defaults=False)
    data["checks"] = [c.compact() for c in f.checks]
    return (
        "# Official checks. Frozen: every model is scored against exactly this file.\n"
        "# Change it only with `d2c checks review` or `d2c checks regenerate`.\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    )


def path_for(directory: Path, api: str) -> Path:
    return directory / f"{api}.yaml"


def load_checks(directory: Path, api: str) -> CheckFile | None:
    path = path_for(directory, api)
    return CheckFile.model_validate(yaml.safe_load(path.read_text())) if path.is_file() else None


def freeze(directory: Path, f: CheckFile) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = path_for(directory, f.api)
    path.write_text(to_yaml(f))
    return path


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _need(record: dict[str, Any], fields: list[str]) -> None:
    missing = []
    for f in fields:
        try:
            dig(record, f)
        except KeyError:
            missing.append(f)
    if missing:
        raise RawError(f"fields {missing} missing; the record has {sorted(record)[:25]}")


def _ids(records: list[dict[str, Any]], id_field: str) -> list[str]:
    try:
        return [json.dumps(dig(r, id_field), sort_keys=True, default=str) for r in records]
    except KeyError:
        raise RawError(f"id_field {id_field!r} missing; have {sorted(records[0])[:25]}") from None


def validate_check(check: Check, api: RawAPI) -> Check:
    """Run a check against the raw API. Returns it (with observed totals) or raises RawError."""
    c = check.model_dump()
    if check.kind in ("list_records", "retry_429"):
        payload, r = api.get(check.url, check.params)
        records = records_at(payload, check.records_path, xml=is_xml(r))
        if len(records) < check.min_records:
            raise RawError(f"only {len(records)} records, min_records is {check.min_records}")
        for record in records:
            _need(record, check.expected_fields)
    elif check.kind == "pagination":
        pages = [_ids(p, check.id_field) for p in api.pages(c, check.pages)]
        if len(pages) < check.pages:
            raise RawError(f"only {len(pages)} pages")
        flat = [i for p in pages for i in p]
        if len(flat) != len(set(flat)):
            raise RawError("records repeat across or within pages")
    elif check.kind == "pagination_stop":
        sizes = [len(p) for p in api.pages(c, MAX_STOP_PAGES + 1)]
        if not 2 <= len(sizes) <= MAX_STOP_PAGES:
            raise RawError(f"the collection takes {len(sizes)} pages, want 2 to {MAX_STOP_PAGES}")
        return check.model_copy(update={"expected_total": sum(sizes)})
    elif check.kind == "get_by_id":
        payload, _ = api.get(check.url, check.params)
        try:
            node = dig(payload, check.records_path)
        except KeyError:
            raise RawError(f"records_path {check.records_path!r} not found") from None
        node = node[0] if isinstance(node, list) and len(node) == 1 else node
        record = normalise_record(node)
        _need(record, [*check.expected_fields, *check.expect])
        for field, value in check.expect.items():
            if str(dig(record, field)) != str(value):
                raise RawError(f"{field} is {str(dig(record, field))[:80]!r}, not {value!r}")
    elif check.kind == "filter":
        filtered, r = api.get(check.url, check.params)
        base, _ = api.get(check.url, check.baseline_params)
        a = _ids(records_at(filtered, check.records_path, xml=is_xml(r)), check.id_field)
        b = _ids(records_at(base, check.records_path, xml=is_xml(r)), check.id_field)
        if not a:
            raise RawError("the filtered list is empty")
        if a == b:
            raise RawError("the filter does not change the results")
    elif check.kind in ("not_found", "invalid_auth"):
        wanted = (404, 410) if check.kind == "not_found" else (401, 403)
        try:
            api.get(check.url, check.params)
        except RawError as e:
            if e.status in wanted:
                return check
            raise RawError(f"{e}; expected status {wanted[0]}") from None
        raise RawError(f"the API answered 200; expected {wanted[0]}")
    return check


def validate_all(drafts: list[Check], api: RawAPI) -> tuple[list[Check], list[tuple[Check, str]]]:
    good: list[Check] = []
    bad: list[tuple[Check, str]] = []
    for draft in drafts:
        try:
            good.append(validate_check(draft, api))
        except (RawError, ValueError) as e:
            log.info("check %s fails on the raw API: %s", draft.id, scrub_text(str(e)))
            bad.append((draft, str(e)[:400]))
    return good, bad
