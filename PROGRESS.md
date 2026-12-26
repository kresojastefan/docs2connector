# Progress

Status of the v1 build. Details of each gate run are in [evals/history.md](evals/history.md), the
reasons behind choices in [DECISIONS.md](DECISIONS.md).

| # | Milestone | Status |
|---|---|---|
| 1 | Repository skeleton, secret scanning, CI | done |
| 2 | Spec schema, model layer, cost tracking, sandbox | done |
| 3 | Discovery, build and QA loop | done |
| 4 | Examiner, frozen checks, scoring | done |
| 5 | Tier 1 suite (14 APIs) and four-model benchmark | done |
| 6 | Monitoring, repair, nightly workflow | done |
| 7 | README, docs, demo recording | done |
| 8 | Tier 2 entries, tested with a mock API | done |
| 9 | Self-review, history scan, fresh-clone test, report | done |

## Log

- 2026-12-25: Skeleton and secret scanning committed first; `.env` was ignored before that commit.
- 2026-12-25: Sandbox isolation verified live: other hosts blocked, no direct route, no host
  environment visible.
- 2026-12-25: First Haiku builds: 7 of 8 APIs passed. SWAPI failed on pagination because QA did not
  see what the API returned. Failing tests now carry the start of each response; SWAPI passes.
- 2026-12-25: Gate for milestones 2 to 4 failed once (a fake key in a test, and scrubbed URLs that did
  not match on replay), fixed, then passed. Baseline saved.
- 2026-12-25: Full benchmark started, estimated $29, capped at $32.
- 2026-12-25: Pipeline tests found that `d2c repair` always timed out. Fixed.
- 2026-12-25: Repair verified live: broke the Frankfurter connector's 404 handling, the monitor
  reported API_BROKEN, `d2c repair` fixed it with one Haiku loop for $0.008.
- 2026-12-25: Benchmark finished: 112 builds, $24.49. Opus 5.5 and 5.6 100%, Sonnet 5.6 93%, Haiku 5.5
  90%, held-out APIs 100% for all four.
- 2026-12-25: All 14 published connectors pass in the live monitor. USGS docs print the current time,
  which looked like a docs change; timestamps are now ignored.
- 2026-12-25: Self-review: the static check missed some ways to open files. Fixed, with tests.
- 2026-12-25: Fresh clone without a key follows the README: sync, demo and offline eval work.
- 2026-12-26: Added `d2c report`: the benchmark as a visual HTML page. `d2c bench` writes it too.
- 2026-12-26: The report is now a folder that reads on GitHub: a README with SVG charts, and the page.
- 2026-12-26: Reports are dated (`reports/<date>`), show each model, and are written for sharing.
- 2026-12-26: Independent security review before publishing. Its findings are fixed, with an attack test
  for each (`tests/test_boundaries.py`).
- 2026-12-26: Second audit of the public copy, with another review. Fixed: the README's code example, limits
  in the docs parser, gaps in the scrubber, clean-up when `d2c` is killed.
- 2026-12-26: First monitor run on GitHub: 13 of 14 OK. The monitor now records why checks fail and has a
  BLOCKED status for APIs that refuse every request.
