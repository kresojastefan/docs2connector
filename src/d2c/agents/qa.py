"""QA agent: writes and triages its own tests. Its verdict never reaches the official score."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from d2c.agents.build import spec_text
from d2c.agents.prompts import prompt
from d2c.models import ModelClient, Request
from d2c.models.client import extract_block
from d2c.sandbox import check_source
from d2c.spec import ConnectorSpec


class Finding(BaseModel):
    model_config = ConfigDict(extra="ignore")
    test: str
    fault: Literal["connector", "spec", "test"]
    problem: str


def _tests(text: str) -> str:
    code = extract_block(text, "python").strip() + "\n"
    if "def test_" not in code:
        raise ValueError("no test_ functions found")
    bad = check_source(code, extra_imports={"connector"})
    if bad:
        raise ValueError("the tests break the sandbox rules: " + "; ".join(bad[:5]))
    return code


def write_tests(client: ModelClient, model: str, spec: ConnectorSpec, source: str) -> str:
    focus = ", ".join(spec.low_confidence()) or "none"
    request = Request(
        model=model,
        system=prompt("qa"),
        context=spec_text(spec),
        prompt=(
            f"{prompt('qa_write')}\n\nLow-confidence sections: {focus}.\n\n"
            f"The connector:\n```python\n{source}```"
        ),
    )
    return client.structured("qa", request, _tests)


def _findings(text: str, names: set[str]) -> list[Finding]:
    data = json.loads(extract_block(text, "json"))
    found = [Finding.model_validate(f) for f in data["findings"]]
    missing = names - {f.test for f in found}
    if missing:
        raise ValueError(f"no finding for failing tests {sorted(missing)}")
    return [f for f in found if f.test in names]


def triage(
    client: ModelClient,
    model: str,
    spec: ConnectorSpec,
    source: str,
    tests: str,
    failures: list[dict[str, Any]],
) -> list[Finding]:
    names = {f["id"] for f in failures}
    report = json.dumps(
        [{k: f[k] for k in ("id", "message", "http") if k in f} for f in failures], indent=1
    )
    request = Request(
        model=model,
        system=prompt("qa"),
        context=spec_text(spec),
        prompt=(
            f"{prompt('qa_triage')}\n\nThe connector:\n```python\n{source}```\n\n"
            f"Your tests:\n```python\n{tests}```\n\nFailures:\n{report}"
        ),
    )
    return client.structured("triage", request, lambda t: _findings(t, names))
