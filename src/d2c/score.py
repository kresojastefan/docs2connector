"""Turns harness results into an official score. No agent has a say in this."""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field

from d2c.sandbox import SandboxResult

Status = Literal["PASS_FIRST_TRY", "PASS_AFTER_RETRIES", "PARTIAL", "FAIL"]
Category = Literal[
    "auth",
    "pagination",
    "rate_limit",
    "schema",
    "params",
    "errors",
    "unsafe_code",
    "timeout",
    "cost_cap",
    "other",
]


class Score(BaseModel):
    status: Status
    category: Category | None = None
    checks_passed: int = 0
    checks_total: int = 0
    reason: str = ""
    checks: list[dict[str, Any]] = Field(default_factory=list)
    # How often the API answered with each HTTP status. Used by the monitor, not saved with results.
    statuses: dict[int, int] = Field(default_factory=dict, exclude=True)

    @property
    def passed(self) -> bool:
        return self.status in ("PASS_FIRST_TRY", "PASS_AFTER_RETRIES")


def failed(category: Category, reason: str, total: int = 0) -> Score:
    return Score(status="FAIL", category=category, reason=reason[:600], checks_total=total)


def score(result: SandboxResult, loops: int, total: int) -> Score:
    if result.violations:
        return failed("unsafe_code", "; ".join(result.violations[:5]), total)
    if result.timed_out:
        return failed("timeout", "the official check run hit its time limit", total)
    if result.load_error:
        return failed("other", result.load_error, total)
    required = [r for r in result.results if r["required"]]
    bad = [r for r in required if not r["passed"]]
    base: dict[str, Any] = {
        "checks_passed": sum(r["passed"] for r in result.results),
        "checks_total": len(result.results),
        "checks": result.results,
        "statuses": Counter(
            r["status"] for r in result.http_log if r["status"] and not r.get("fault")
        ),
    }
    if not required:
        return failed("other", "no required checks were run", total)
    if not bad:
        return Score(status="PASS_AFTER_RETRIES" if loops else "PASS_FIRST_TRY", **base)
    category: Category = Counter(r["category"] or "other" for r in bad).most_common(1)[0][0]
    core = [r for r in required if r["kind"] == "list_records"]
    core_failed = bool(core) and not any(r["passed"] for r in core)
    reason = "; ".join(f"{r['id']}: {r['message']}" for r in bad)[:600]
    status: Status = "FAIL" if core_failed else "PARTIAL"
    return Score(status=status, category=category, reason=reason, **base)
