"""Examiner agent: writes the official checks from the docs alone, in isolation.

This module must not import the spec, build or QA code: the separation is what makes the score
meaningful. `tests/test_isolation.py` enforces it.
"""

from __future__ import annotations

import json
import logging

from pydantic import ValidationError

from d2c.agents.discovery import docs_context
from d2c.agents.prompts import prompt
from d2c.checks import Check, CheckFile, now, validate_all
from d2c.docs import Snapshot
from d2c.models import ModelClient, ModelError, Request
from d2c.models.client import extract_block
from d2c.netguard import host_of
from d2c.rawapi import RawAPI

log = logging.getLogger("d2c.examiner")
MIN_CHECKS = 3


def _parse(text: str, hosts: set[str]) -> list[Check]:
    data = json.loads(extract_block(text, "json"))
    checks, errors = [], []
    for raw in data["checks"]:
        try:
            check = Check.model_validate(raw)
        except ValidationError as e:
            errors.append(f"{raw.get('id')}: {e.errors()[0]['msg']}")
            continue
        if host_of(check.url) not in hosts:
            errors.append(f"{check.id}: host must be one of {sorted(hosts)}")
        checks.append(check)
    ids = [c.id for c in checks]
    if len(ids) != len(set(ids)):
        errors.append("check ids must be unique")
    if errors:
        raise ValueError("; ".join(errors))
    return checks


def examine(
    client: ModelClient,
    model: str,
    api_id: str,
    snapshot: Snapshot,
    raw: RawAPI,
    env_vars: list[str] | None = None,
) -> CheckFile:
    """Write checks, prove each against the raw API, repair once, discard what still fails."""
    ask = f"Write the official checks. The API is served from: {', '.join(sorted(raw.hosts))}."
    if env_vars:
        ask += f" It needs credentials, supplied in: {', '.join(env_vars)}."
    base = Request(
        model=model, system=prompt("examiner"), context=docs_context(snapshot), prompt=ask
    )
    drafts = client.structured("examiner", base, lambda t: _parse(t, raw.hosts))
    good, bad = validate_all(drafts, raw)
    if bad:
        problems = "\n".join(f"- {c.model_dump_json(exclude_defaults=True)}\n  {e}" for c, e in bad)
        retry = Request(
            model=model,
            system=base.system,
            context=base.context,
            prompt=(
                f"{ask}\n\nThese checks of yours do not hold on the raw API:\n{problems}\n\n"
                f"Already accepted: {', '.join(c.id for c in good) or 'none'}.\n"
                "Return corrected versions of the failing checks only, keeping their ids. "
                "Leave out any that the API cannot satisfy."
            ),
        )
        fixed = client.structured("examiner", retry, lambda t: _parse(t, raw.hosts))
        wanted = {c.id for c, _ in bad}
        more, still_bad = validate_all([c for c in fixed if c.id in wanted], raw)
        good += more
        kept = {c.id for c in more}
        reasons = {c.id: e for c, e in still_bad}
        bad = [(c, reasons.get(c.id, e)) for c, e in bad if c.id not in kept]
    if len(good) < MIN_CHECKS or not any(c.kind == "list_records" for c in good):
        why = "; ".join(f"{c.id}: {e}" for c, e in bad)[:600]
        raise ModelError(f"only {len(good)} usable checks for {api_id}; {why}")
    order = {c.id: i for i, c in enumerate(drafts)}
    return CheckFile(
        api=api_id,
        docs_url=snapshot.url,
        docs_sha256=snapshot.sha256,
        written_by=model,
        created=now(),
        discarded=[f"{c.id} ({c.kind}): {e[:160]}" for c, e in bad],
        checks=sorted(good, key=lambda c: order.get(c.id, 99)),
    )
