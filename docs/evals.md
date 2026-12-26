# Evals

## What a check is

A check is a small declarative statement about the real API, for example:

```yaml
- id: natures_pagination_stops
  kind: pagination_stop
  url: https://pokeapi.co/api/v2/nature/
  params: { limit: 10 }
  records_path: results
  expected_total: 25
```

| Kind | The connector must | Category on failure |
|---|---|---|
| `list_records` | return at least N records with the expected fields | schema |
| `get_by_id` | return one record with the expected values | schema |
| `pagination` | return three different pages in a row | pagination |
| `pagination_stop` | iterate a whole collection and stop at the right count (within 5%) | pagination |
| `filter` | return something else with a filter than without it | params |
| `not_found` | raise `NotFoundError` for an unknown id | errors |
| `retry_429` | wait as `Retry-After` says and retry after an injected 429 | rate_limit |
| `invalid_auth` | raise `AuthError` for a wrong credential (keyed APIs) | auth |

Further categories: `unsafe_code`, `timeout`, `cost_cap`, `other`.

## Status

| Status | Meaning |
|---|---|
| PASS_FIRST_TRY | all checks pass, no QA loop was needed |
| PASS_AFTER_RETRIES | all checks pass after 1 to 3 QA loops |
| PARTIAL | the basics work, but at least one check fails |
| FAIL | it does not load, breaks the sandbox rules, runs out of time or budget, or cannot list or read records |

"Passed" in the tables means one of the first two. There is no partial credit in the pass rate; the
"checks passed" column shows how close the others came.

## Why the score can be trusted, and where it cannot

- The examiner works from the docs alone and never sees a connector.
- Every check held against the live API before it was frozen, so a connector cannot fail because
  the examiner misunderstood the API. A check can still be ambiguous.
- All models are scored on the same frozen file. Its digest is stored with every result.
- Checks written by a model share that model's blind spots. That is why they are labelled `auto`
  until a person runs `d2c checks review <api>`.
- When Sonnet 5.6 builds, the examiner and the builder are the same model.
- Some checks are open to debate. Sonnet 5.6 lost points in all three runs because JSONPlaceholder's
  docs imply `/users/{id}` without stating it. The check stays, because changing checks after seeing
  who fails them would make them worthless; a human review can still drop it for everyone.
- Public APIs change and go down. A failure can be the API's fault; `d2c monitor` tells these apart.
- The APIs are well known and probably part of the models' training data. Results on an obscure or
  internal API can be worse.

## Tuning and held-out APIs

Prompts were tuned on ten APIs. Four more (`openbrewerydb`, `tvmaze`, `datamuse`, `gbif`) are held out:
their results were first looked at in the final benchmark and have their own column.

## Tiers

Tier 1 needs no keys and is what the published numbers use. Tier 2 (Stripe test mode, GitHub, Notion,
HubSpot, OpenWeather) runs when you set the matching variable from `.env.example` and is skipped with
a message otherwise. No Tier 2 checks or results are published yet: the keyed path is tested with a
mock API only.

```bash
uv run d2c checks regenerate github && uv run d2c eval --tier 2 --apis github
```

## Repeats, cost and time

Models are not deterministic, so each API is built several times. The tables give the mean and the
standard deviation of the pass rate over repeats. Opus runs once per API to save money, so it has no
deviation, and its numbers are less certain.

Cost is computed from token usage and list prices. Time is wall-clock time per connector, without
waiting for other runs. Writing the checks (about $0.05 per API, once) is not included.

## Offline eval

`d2c eval --offline` replays recorded model answers and HTTP responses. Discovery, build, QA and
scoring all run for real, only the model and the network are recordings. It has to reproduce the
recorded status exactly, including the recorded failure. It finds regressions in the code, not in
prompts; that is what the live smoke eval is for.

A query parameter named like a credential (`token`, `key`...) is stored as a placeholder. An API that
pages with such a parameter can therefore not be replayed offline.

## The gate

`d2c gate` runs before every milestone and after every change to prompts, schema or model layer. It
fails on a lower pass rate, a new failure category, or a cost per connector more than 25% above the
baseline. Every result, also a failed one, is in [`evals/history.md`](../evals/history.md).
