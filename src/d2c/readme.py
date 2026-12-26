"""Keeps the generated parts of README.md equal to the published results."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from d2c.visual import ALT_SCOREBOARD, long_date, picture, report_folder, result_date


def replace_block(text: str, name: str, body: str) -> str:
    pattern = rf"(<!-- {name}:start -->\n).*?(<!-- {name}:end -->)"
    new, n = re.subn(pattern, lambda m: f"{m[1]}{body.strip()}\n{m[2]}", text, flags=re.DOTALL)
    if n != 1:
        raise ValueError(f"README.md needs exactly one {name} block")
    return new


def bench_block(root: Path) -> str:
    parts = []
    for path in sorted((root / "benchmarks").glob("*-tier*.md")):
        if path.name.startswith("custom-"):
            continue
        results = path.with_suffix(".json")
        if results.is_file():
            folder = report_folder(root, results).relative_to(root).as_posix()
            parts.append(
                f"**[Report, {long_date(result_date(results))}]({folder}/README.md)**: how each "
                "model did, with every connector.\n\n"
                + picture("scoreboard", ALT_SCOREBOARD, f"{folder}/charts")
            )
        parts.append(
            re.sub(r"^#", "###", path.read_text(), flags=re.MULTILINE).replace("####", "###")
        )
    return "\n\n".join(parts) or "No results published yet."


def spec_block(root: Path, api: str = "hackernews") -> str:
    path = root / "connectors" / api / "spec.json"
    if not path.is_file():
        return "No example published yet."
    spec: dict[str, Any] = json.loads(path.read_text())
    excerpt = {
        "api": {k: spec["api"][k] for k in ("name", "version", "base_url", "docs_type")},
        "auth": {"type": spec["auth"]["type"]},
        "endpoints": [
            {k: e[k] for k in ("id", "method", "path", "operation_type", "response")}
            for e in spec["endpoints"][:1]
        ],
        "pagination": {"style": spec["pagination"]["style"]},
        "rate_limits": {"documented": spec["rate_limits"]["documented"]},
        "quirks": spec["quirks"][:2],
        "confidence": {"rate_limits": spec["confidence"]["rate_limits"]},
        "unknowns": spec["unknowns"][:1],
    }
    body = json.dumps(excerpt, indent=2, ensure_ascii=False)
    return f"```json\n{body}\n```\n\nThe whole file: [{api}/spec.json](connectors/{api}/spec.json)."


def render(root: Path) -> str:
    text = (root / "README.md").read_text()
    text = replace_block(text, "bench", bench_block(root))
    return replace_block(text, "spec", spec_block(root))


def update(root: Path) -> None:
    (root / "README.md").write_text(render(root))


if __name__ == "__main__":
    update(Path.cwd())
