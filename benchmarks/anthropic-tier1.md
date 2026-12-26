# Benchmark: profile `anthropic`, tier 1

Date: 2026-12-25. Prompts version: `af642b743b`. Checks written by: `claude-sonnet-5-6`. Official checks were auto-generated and validated against the live APIs.

| Model | Passed | First try | Checks passed | Held-out passed | Cost / connector | Time / connector | Runs |
|---|---|---|---|---|---|---|---|
| Claude Opus 5.5 (`claude-opus-5-5`) | 100% | 93% | 100% | 100% | $0.469 | 176s | 14 APIs x 1 |
| Claude Opus 5.6 (`claude-opus-5-6`) | 100% | 86% | 100% | 100% | $0.515 | 156s | 14 APIs x 1 |
| Claude Sonnet 5.6 (`claude-sonnet-5-6`) | 93% ± 0 | 71% | 99% | 100% | $0.236 | 120s | 14 APIs x 3 |
| Claude Haiku 5.5 (`claude-haiku-5-5`) | 90% ± 3 | 86% | 98% | 100% | $0.019 | 145s | 14 APIs x 3 |

Passed means every official check passed, at the first try or within the retry cap. ± is the standard deviation of the pass rate between repeats.

## Per API

| API | Claude Opus 5.6 | Claude Opus 5.5 | Claude Sonnet 5.6 | Claude Haiku 5.5 |
|---|---|---|---|---|
| jsonplaceholder | pass | pass | partial 7/8 (schema), partial 7/8 (schema), partial 7/8 (schema) | pass, pass, pass |
| pokeapi | pass | pass | pass, pass, pass | pass, pass, partial 7/8 (schema) |
| frankfurter | pass | pass | pass, pass, pass | pass, pass, pass |
| hackernews | pass* | pass | pass, pass, pass | pass, pass, pass |
| nager | pass | pass | pass, pass, pass | pass, pass, pass |
| usgs | pass | pass | pass, pass, pass* | partial 6/8 (schema), partial 6/8 (schema), partial 6/8 (schema) |
| swapi | pass | pass | pass*, pass*, pass* | pass, pass, pass |
| openmeteo | pass | pass | pass, pass*, pass | pass, pass, pass |
| openlibrary | pass | pass* | pass, pass*, pass | pass, pass, pass* |
| arxiv | pass* | pass | pass*, pass*, pass* | pass, pass, pass |
| openbrewerydb (held out) | pass | pass | pass, pass, pass | pass, pass, pass |
| tvmaze (held out) | pass | pass | pass, pass, pass | pass, pass*, pass |
| datamuse (held out) | pass | pass | pass, pass, pass | pass, pass, pass |
| gbif (held out) | pass | pass | pass, pass, pass | pass, pass, pass |

`pass*` needed at least one QA retry. Comma-separated values are repeats.

Total nominal model cost: $24.49.
