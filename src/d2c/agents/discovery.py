"""Discovery agent: docs in, validated spec out."""

from __future__ import annotations

import json
import logging

from d2c.agents.prompts import prompt
from d2c.docs import Snapshot
from d2c.models import ModelClient, Request
from d2c.models.client import extract_block
from d2c.netguard import host_of
from d2c.spec import ConnectorSpec, schema_text, unsupported_quotes

log = logging.getLogger("d2c.discovery")


def docs_context(snapshot: Snapshot) -> str:
    # A closing tag inside the docs must not be able to end the block early.
    body = snapshot.text.replace("</api_documentation", "<\\/api_documentation")
    return f'<api_documentation source="{snapshot.url}">\n{body}\n</api_documentation>'


def parse_spec(text: str, snapshot: Snapshot, hosts: set[str]) -> ConnectorSpec:
    data = json.loads(extract_block(text, "json"))
    if not isinstance(data, dict) or not isinstance(data.get("api"), dict):
        raise ValueError("the answer must be a JSON object with an `api` section")
    data["api"]["docs_source"] = {"url": snapshot.url, "snapshot_hash": snapshot.sha256}
    data["api"]["docs_type"] = snapshot.docs_type
    spec = ConnectorSpec.model_validate(data)
    host = host_of(spec.api.base_url)
    if hosts and host not in hosts:
        raise ValueError(f"api.base_url host {host} is not one of this API's hosts {sorted(hosts)}")
    return _drop_unsupported(spec, snapshot.text)


def _drop_unsupported(spec: ConnectorSpec, text: str) -> ConnectorSpec:
    """Evidence that is not in the docs is removed; a claim left without any becomes low."""
    if not text or not unsupported_quotes(spec, text):
        return spec
    spec = spec.model_copy(deep=True)
    for name, section in spec.confidence.items():
        probe = spec.model_copy(update={"confidence": {name: section}})
        bad = unsupported_quotes(probe, text)
        if not bad:
            continue
        log.info("dropping %d unsupported quotes in %s", len(bad), name)
        section.evidence = [
            e
            for e in section.evidence
            if not unsupported_quotes(
                spec.model_copy(
                    update={"confidence": {name: section.model_copy(update={"evidence": [e]})}}
                ),
                text,
            )
        ]
        if not section.evidence:
            section.level = "low"
    return spec


def discover(
    client: ModelClient,
    model: str,
    snapshot: Snapshot,
    hosts: set[str],
    *,
    previous: ConnectorSpec | None = None,
    feedback: str = "",
) -> ConnectorSpec:
    ask = "Write the connector spec for this API."
    if hosts:
        ask += f" The API is served from: {', '.join(sorted(hosts))}."
    if previous:
        ask = (
            "Your earlier spec for this API turned out to be wrong in places.\n\n"
            f"Earlier spec:\n```json\n{previous.model_dump_json(exclude_defaults=True)}\n```\n\n"
            f"What testing against the live API showed:\n{feedback}\n\n"
            "Re-read the docs with this in mind and return the complete corrected spec."
        )
    request = Request(
        model=model,
        system=prompt("discovery", schema=schema_text()),
        context=docs_context(snapshot),
        prompt=ask,
    )
    return client.structured("discovery", request, lambda t: parse_spec(t, snapshot, hosts))
