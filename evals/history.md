# Gate history

Appended by `d2c gate`. Offline costs are the recorded costs of the replayed answers.

| Date (UTC) | Milestone | Result | Static checks | Offline eval | Live smoke eval | Spent | Prompts | Regressions |
|---|---|---|---|---|---|---|---|---|
| 2026-12-25 11:32 | M2-M4 core, loop, examiner | FAIL | 5/6 | 9/10, $0.0189/connector | 3/3, $0.0189/connector | $0.0000 | same as next row | fake key in tests/test_spec.py; offline: openmeteo was recorded as PASS_FIRST_TRY, now FAIL (scrubbed query value did not match on replay). Row re-entered by hand. |
| 2026-12-25 11:34 | M2-M4 core, loop, examiner | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0189/connector | $0.0000 | `af642b743b` | none |
| 2026-12-25 11:37 | M5 before benchmark (sandbox lock change) | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0189/connector | $0.0000 | `af642b743b` | none |
| 2026-12-25 11:41 | M5 time accounting in the model layer | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0598 | `af642b743b` | none |
| 2026-12-25 12:21 | M5-M7 benchmark, monitoring, docs | FAIL | 5/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | mypy failed |
| 2026-12-25 12:22 | M5-M7 benchmark, monitoring, docs | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-25 12:25 | M8-M9 Tier 2 mock tests, self-review | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-26 08:53 | Visual benchmark report | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-26 08:58 | Report folder for GitHub | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-26 09:06 | Dated report for sharing | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-26 09:22 | Security review fixes | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-26 09:52 | Second audit fixes | PASS | 6/6 | 9/10, $0.0197/connector | 3/3, $0.0199/connector | $0.0000 | `af642b743b` | none |
| 2026-12-26 16:13 | monitor: reasons and BLOCKED | PASS | 6/6 | 9/10, $0.0197/connector | not run | $0.0000 | `af642b743b` | none |
| 2026-12-26 17:28 | monitor: faked 429 kept apart | PASS | 6/6 | 9/10, $0.0197/connector | not run | $0.0000 | `af642b743b` | none |
