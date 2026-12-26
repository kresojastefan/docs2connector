from datetime import UTC, datetime

import pytest

from d2c.docs import make_snapshot
from d2c.gate import regressions
from d2c.monitor import MonitorRow, classify, differs, status_table, summarise_diff, why
from d2c.pipeline import RunResult
from d2c.report import leaderboard, matrix, summarise
from d2c.sandbox import SandboxResult
from d2c.score import failed, score


def row(passed, kind="get_by_id", category="schema", required=True):
    return {
        "id": kind, "kind": kind, "required": required, "passed": passed,
        "category": None if passed else category, "message": "",
    }  # fmt: skip


def scored(*rows, loops=0, **kw):
    return score(SandboxResult(results=list(rows), **kw), loops, len(rows))


def test_statuses():
    ok = row(True, "list_records")
    assert scored(ok, row(True)).status == "PASS_FIRST_TRY"
    assert scored(ok, row(True), loops=2).status == "PASS_AFTER_RETRIES"
    partial = scored(ok, row(False, "pagination", "pagination"))
    assert (partial.status, partial.category) == ("PARTIAL", "pagination")
    assert scored(row(False, "list_records"), row(True)).status == "FAIL"
    assert scored(ok, row(False, required=False)).status == "PASS_FIRST_TRY"


@pytest.mark.parametrize(
    "kw,category",
    [
        ({"violations": ["import os"]}, "unsafe_code"),
        ({"timed_out": True}, "timeout"),
        ({"load_error": "x"}, "other"),
        ({}, "other"),  # no results at all is never a pass
    ],
)
def test_hard_failures(kw, category):
    s = scored(**kw)
    assert (s.status, s.category) == ("FAIL", category)


def result(api, model="claude-haiku-5-5", ok=True, run=0, held=False, cost=0.01):
    s = scored(row(True, "list_records")) if ok else failed("auth", "x", 4)
    return RunResult(api=api, model=model, score=s, run=run, held_out=held, cost_usd=cost)


def test_summary_and_tables():
    rows = [result("a"), result("b", ok=False, held=True), result("a", run=1), result("b", run=1)]
    s = summarise(rows)
    assert s["pass_rate"] == 0.75 and s["held_out_pass_rate"] == 0
    assert s["pass_rate_stdev"] == 0.25 and s["failures"] == {"auth": 1}
    assert "75% ± 25" in leaderboard(rows)
    assert "| b (held out) | fail 0/4 (auth), pass |" in matrix(rows)


def test_monitor_classification():
    good, bad = scored(row(True, "list_records")), failed("other", "x")
    assert classify([good], False) == "OK"
    assert classify([good], True) == "DOCS_ONLY"
    assert classify([bad, bad, good], False) == "FLAKY"
    assert classify([bad] * 3, True) == "API_CHANGED"
    assert classify([bad] * 3, False) == classify([bad] * 3, None) == "API_BROKEN"


def answered(*statuses, passed=False):
    log = [{"method": "GET", "url": "https://x.io", "status": s} for s in statuses]
    log.append({"method": "GET", "url": "https://x.io", "status": 429, "fault": True})  # ours
    return scored(row(passed, "list_records"), http_log=log)


def test_an_api_that_refuses_every_request_is_blocked():
    no = answered(403, 403, 429)
    assert classify([no] * 3, False) == classify([no] * 3, True) == "BLOCKED"
    assert why(no) == "every request was answered with HTTP 403 or 429"
    assert "statuses" not in no.model_dump()  # saved results keep their format
    # one real answer, a 401, a server error, or no answer at all is something else
    for other in (answered(403, 200), answered(401), answered(500), answered()):
        assert classify([other] * 3, False) == classify([no, no, other], False) == "API_BROKEN"
    assert classify([no, no, answered(200, passed=True)], False) == "FLAKY"


def test_diff_summary_and_status_table():
    text = summarise_diff("GET /v1/a\nlimit\nx", "GET /v2/a\nlimit\nx\nneeds token")
    assert "+2 -1" in text and "endpoints: 2" in text and "auth: 1" in text
    rows = [
        MonitorRow(api="a", ts="2026-01-01T00:00:00Z", health="API_BROKEN", attempts=["0/2"]),
        MonitorRow(api="a", ts="2026-01-05T00:00:00Z", health="OK", attempts=["2/2"]),
    ]
    table = status_table(rows, datetime(2026, 1, 11, tzinfo=UTC))
    assert "| a | OK | 2/2 | 2026-01-05 | 10 | unreachable |  |" in table
    blocked = MonitorRow(api="b", ts="2026-01-05T00:00:00Z", health="BLOCKED", attempts=["0/2"],
                         docs_changed=False, reason="a | b")  # fmt: skip
    table = status_table([blocked], datetime(2026, 1, 11, tzinfo=UTC))
    assert "| b | BLOCKED | 0/2 | never | none recorded | unchanged | `a / b` |" in table


def test_docs_that_print_the_time_are_not_changed():
    def snap(text):
        return make_snapshot("https://example.com", "html", text)

    old, later = snap("now 2026-12-25T11:17:27+00:00"), snap("now 2026-12-26T09:00:01+00:00")
    assert not differs(old, later, old.sha256)
    assert differs(None, later, old.sha256)
    assert differs(old, snap("now 2026-12-25T11:17:27+00:00 beta"), old.sha256)


def test_gate_regressions():
    base = {"apis": ["a", "b"], "failed_apis": ["b"], "pass_rate": 0.5, "failures": {"auth": 1},
            "cost_per_connector": 0.01}  # fmt: skip
    assert regressions("x", base, None) == regressions("x", base, base) == []
    worse = base | {"failed_apis": ["a", "b"], "pass_rate": 0.0, "failures": {"schema": 2},
                    "cost_per_connector": 0.02}  # fmt: skip
    assert len(regressions("x", worse, base)) == 4
    grown = base | {"apis": ["a", "b", "c"], "failed_apis": ["b", "c"], "pass_rate": 0.33}
    assert regressions("x", grown, base) == []
