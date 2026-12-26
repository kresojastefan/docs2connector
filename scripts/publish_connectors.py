"""Copy the cheapest passing connector per API from a benchmark run into ./connectors.

Usage: uv run python scripts/publish_connectors.py runs/<bench folder>
"""

import json
import sys
import time
from pathlib import Path

from d2c.checks import load_checks
from d2c.config import Settings
from d2c.pipeline import RunResult
from d2c.suite import load_suite

settings = Settings()
run_dir = Path(sys.argv[1])
suite = {a.id: a for a in load_suite(settings)}
for api_id, api in suite.items():
    checks = load_checks(settings.checks, api_id)
    if checks is None:
        continue
    results = [
        (RunResult.model_validate_json(p.read_text()), p.parent)
        for p in (run_dir / api_id).glob("*/result.json")
    ]
    passing = [r for r in results if r[0].score.passed and r[0].checks_digest == checks.digest()]
    if not passing:
        print(f"{api_id}: nothing passed, skipped")
        continue
    best, folder = min(passing, key=lambda r: r[0].cost_usd)
    target = settings.connectors / api_id
    target.mkdir(parents=True, exist_ok=True)
    for name in ("connector.py", "spec.json"):
        (target / name).write_text((folder / name).read_text())
    built = time.gmtime((folder / "connector.py").stat().st_mtime)
    meta = {
        "api": api.model_dump(exclude_defaults=True),
        "status": best.score.status,
        "checks": f"{best.score.checks_passed}/{best.score.checks_total}",
        "checks_digest": best.checks_digest,
        "docs_sha256": checks.docs_sha256,
        "checks_provenance": best.checks_provenance,
        "checks_written_by": best.checks_written_by,
        "built_by": best.model,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", built),
        "retries": best.loops,
        "cost_usd": best.cost_usd,
    }
    (target / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(f"{api_id}: {best.model}, {meta['checks']} checks, ${best.cost_usd:.4f}")
