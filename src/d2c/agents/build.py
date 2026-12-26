"""Build agent: spec in, connector source out. Never sees the docs or the official checks."""

from __future__ import annotations

from d2c.agents.prompts import prompt
from d2c.models import ModelClient, Request
from d2c.models.client import extract_block
from d2c.spec import ConnectorSpec


def spec_text(spec: ConnectorSpec) -> str:
    return f"<connector_spec>\n{spec.model_dump_json(exclude_defaults=True)}\n</connector_spec>"


def _source(text: str) -> str:
    code = extract_block(text, "python")
    if "class Connector" not in code:
        raise ValueError("the answer does not contain a Connector class")
    return code.strip() + "\n"


def build(client: ModelClient, model: str, spec: ConnectorSpec) -> str:
    request = Request(
        model=model,
        system=prompt("build"),
        context=spec_text(spec),
        prompt="Write the connector for this spec.",
    )
    return client.structured("build", request, _source)


def repair(client: ModelClient, model: str, spec: ConnectorSpec, source: str, problems: str) -> str:
    request = Request(
        model=model,
        system=prompt("build"),
        context=spec_text(spec),
        prompt=(
            f"Here is the current connector:\n```python\n{source}```\n\n"
            f"Testing it against the live API found these problems:\n{problems}\n\n"
            "Fix the root causes, keep what works, and return the complete module."
        ),
    )
    return client.structured("build", request, _source)
