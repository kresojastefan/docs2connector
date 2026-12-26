# docs2connector

Give it the URL of an API's documentation and get back a tested Python connector. A separate
examiner model writes the tests from the docs alone, checks them against the real API, and never sees
the connector, so the score does not come from the model that wrote the code.

![d2c build turning the Hacker News docs into a scored connector](docs/demo.gif)

*Recorded with cached model answers. A fresh build with the default model takes a few minutes.*

## Features

- **From docs to connector.** Reads HTML, Markdown or OpenAPI, and writes one Python module that needs
  only `httpx`: list, get and create, authentication, pagination, retries and rate limits.
- **Independent score.** The official checks are frozen files. Every model is scored on the same ones.
- **A repair loop.** A QA agent tests the connector, finds out whether the code or the reading of the
  docs is wrong, and sends it back, up to three times.
- **Sandboxed.** Generated code runs only in a locked-down container that can reach only the target API.
- **Benchmarks.** Compare models on pass rate, cost and time over 14 public APIs
  ([report, 25 December 2026](reports/2026-12-25/README.md)).
- **Monitoring.** Finds out when an API or its docs change, and repairs the connector.
- **Cost limits.** Every command that calls a model has a cap, and those that build or benchmark have a
  dry run.

## Quickstart

You need [uv](https://docs.astral.sh/uv/) and a running Docker, version 28 or newer.

```bash
git clone https://github.com/kresojastefan/docs2connector && cd docs2connector && uv sync
```

**Without a key:** replay a recorded build. The model answers and API responses are recordings; the
rest, including the sandbox and the scoring, really runs. The first run builds the sandbox image.

```bash
uv run d2c demo
```

**With an Anthropic API key:** do the [setup](#setup-the-env-file) below once, then build a connector.

```bash
uv run d2c build https://raw.githubusercontent.com/HackerNews/API/HEAD/README.md --name hn
```

The result is in `connectors/hn/`:

```python
from connector import Connector

hn = Connector()
for story in hn.list("list_topstories", limit=3):
    print(hn.get("get_item", {"id": story["value"]})["title"])
```

Endpoint names are chosen by the model. They are listed in `ENDPOINTS` in `connector.py`.

To use `d2c` outside a checkout, install it with
`uv tool install git+https://github.com/kresojastefan/docs2connector`. `build`, `checks review`, `monitor` and
`repair` work in any folder; `demo`, `eval`, `bench` and `gate` need the checkout.

## Setup: the .env file

`d2c` reads keys from a file named `.env` in the folder you run it in. Create it from the template:

```bash
cp .env.example .env
```

Open `.env` and replace the placeholder with your key from the
[Claude Console](https://platform.claude.com/settings/keys):

```
ANTHROPIC_API_KEY=your-anthropic-key-here
```

| Variable | Needed for |
|---|---|
| `ANTHROPIC_API_KEY` | every command that calls a model, such as `build`, `bench` and `repair` |
| `STRIPE_TEST_KEY`, `GITHUB_TOKEN`, `NOTION_TOKEN`, `HUBSPOT_TOKEN`, `OPENWEATHER_API_KEY` | optional: only for building against that API; use test keys with few rights |
| `OPENROUTER_API_KEY` | nothing yet; leave it empty |

- `.env` is git-ignored in this repository. Never commit it or paste a key into an issue.
- Variables that are already set in your shell win over the file.
- `demo` and `eval --offline` need no key.

## CLI reference

`d2c -v <command>` shows progress logs, `d2c --version` the version, and `--help` works everywhere.

### `d2c build DOCS_URL`

Builds and scores a connector. `DOCS_URL` can also be the id of an API in the suite. Exits with 1 if
not all checks pass.

| Option | Example | |
|---|---|---|
| `--name` | `--name hn` | short name, used for the output folder |
| `--model` | `--model sonnet` | model for discovery, build and QA; default Haiku 5.5 |
| `--examiner-model` | `--examiner-model opus` | model that writes the checks; default Sonnet 5.6 |
| `--host` | `--host api.acme.com` | host the sandbox may reach; repeatable; default: from the docs |
| `--env` | `--env ACME_API_KEY` | name of a variable with a credential; repeatable; needs `--host` |
| `--out` | `--out my/folder` | default `connectors/<name>` |
| `--require-review` | `--require-review` | stop until you have reviewed the checks |
| `--cost-cap` | `--cost-cap 0.50` | USD, default 2 |
| `--dry-run` | `--dry-run` | print the cost estimate and stop |

```bash
uv run d2c build https://docs.acme.com/api --host api.acme.com --env ACME_API_KEY --dry-run
```

### `d2c eval`

Scores one model on the suite.

| Option | Example | |
|---|---|---|
| `--apis` | `--apis arxiv,usgs` | default: all of the tier |
| `--tier` | `--tier 2` | 1 (no keys, default) or 2 (keyed) |
| `--model` | `--model sonnet` | default Haiku 5.5 |
| `--runs` | `--runs 3` | repeats per API, default 1 |
| `--offline` | `--offline` | replay the recordings: no key, no network |
| `--record` | `--record` | save scrubbed recordings for `--offline` |
| `--workers` | `--workers 8` | parallel builds, default 4 |
| `--cost-cap` | `--cost-cap 1` | USD, default 2 |
| `--dry-run` | `--dry-run` | print the cost estimate and stop |

```bash
uv run d2c eval --offline
```

### `d2c bench`

Compares models and writes `benchmarks/<profile>-tier<n>.md`, the results as `.json`, and a
[dated report](#d2c-report-results) with charts.

| Option | Example | |
|---|---|---|
| `--profile` | `--profile general` | a profile from `bench_profiles.yaml`; default `anthropic` |
| `--models` | `--models haiku,sonnet` | use these models instead of a profile |
| `--runs` | `--runs 1` | repeats per API; default: from the profile, 3 with `--models` |
| `--apis` | `--apis arxiv,usgs` | default: all of the tier |
| `--tier` | `--tier 1` | 1 (default) or 2 |
| `--workers` | `--workers 8` | parallel builds, default 6 |
| `--resume` | `--resume runs/bench-main` | continue in this folder; finished answers are not paid again |
| `--cost-cap` | `--cost-cap 30` | USD, default 10; partial results are kept |
| `--dry-run` | `--dry-run` | print the cost estimate per model and stop |

```bash
uv run d2c bench --profile anthropic --dry-run
```

The `general` profile is prepared for other vendors through OpenRouter. v1 does not implement that
provider, so those models are skipped with a message.

### `d2c report [RESULTS]`

Turns benchmark results into a report to share, in `reports/<date>`: a `README.md` with charts that
GitHub shows, and `report.html`, the same results as an interactive page. It shows how each model did.
All text is worked out from the results. It makes no model calls. `RESULTS` is a benchmark `.json`
file or a `runs/bench-*` folder; the default is the published benchmark.

| Option | Example | |
|---|---|---|
| `--out` | `--out my-report` | folder to write into; default: `reports/<date>`, or inside the run folder |

```bash
uv run d2c report
```

The published report: [reports/2026-12-25](reports/2026-12-25/README.md).

### `d2c checks review API`

Shows each official check so you can keep, edit or drop it. After you approve, the file is marked
`human-reviewed`.

```bash
uv run d2c checks review arxiv
```

### `d2c checks regenerate API`

Writes new official checks for one or more APIs, or for `all`.

| Option | Example | |
|---|---|---|
| `--examiner-model` | `--examiner-model opus` | default Sonnet 5.6 |
| `--refresh-docs` | `--refresh-docs` | fetch the docs again first |
| `--missing-only` | `--missing-only` | leave existing files alone |
| `--cost-cap` | `--cost-cap 1` | USD, default 2 |

```bash
uv run d2c checks regenerate arxiv,usgs --refresh-docs
```

### `d2c monitor [APIS]`

Runs the frozen checks for built connectors against the live APIs. Calls no model unless you ask.

| Option | Example | |
|---|---|---|
| `--summarize` | `--summarize` | let Haiku describe what changed in the docs |
| `--accept-docs` | `--accept-docs` | make today's docs the new reference |
| `--strict` | `--strict` | exit with 1 if an API is broken or cannot be checked |
| `--history` | `--history h.jsonl` | default `monitor/history.jsonl` |
| `--status` | `--status s.md` | default `monitor/STATUS.md` |
| `--env` | `--env MY_TOKEN` | credential a connector outside the suite may use; repeatable |
| `--host` | `--host api.example.com` | host that credential may be sent to; repeatable |

```bash
uv run d2c monitor pokeapi,arxiv
```

### `d2c repair API`

Fixes a connector whose checks fail. The old one stays unless the new one passes every check.

| Option | Example | |
|---|---|---|
| `--model` | `--model opus` | default Sonnet 5.6 |
| `--cost-cap` | `--cost-cap 1` | USD, default 2 |
| `--env` | `--env MY_TOKEN` | credential a connector outside the suite may use; repeatable |
| `--host` | `--host api.example.com` | host that credential may be sent to; repeatable |

```bash
uv run d2c repair pokeapi
```

### `d2c gate`

Runs lint, types, tests, secret scans, the offline eval and a small live eval, and compares them with
the baseline.

| Option | Example | |
|---|---|---|
| `--milestone` | `--milestone "new prompt"` | label in `evals/history.md` |
| `--no-live` | `--no-live` | skip the live eval, which needs a key (`--live` is the default) |
| `--save-baseline` | `--save-baseline` | store the result as the new baseline |

```bash
uv run d2c gate --no-live
```

### Small commands

| Command | |
|---|---|
| `d2c demo [API]` | replay a recorded build, by default of JSONPlaceholder |
| `d2c spend` | total model spend recorded in this folder |
| `d2c schema --out FILE` | print the spec's JSON Schema, or write it to a file |
| `d2c scan` | look for key-shaped strings in the repository |
| `d2c clean` | delete `runs/`, after asking |

## Benchmark results

<!-- bench:start -->
**[Report, 25 December 2026](reports/2026-12-25/README.md)**: how each model did, with every connector.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="reports/2026-12-25/charts/scoreboard-dark.svg">
  <img alt="Bar charts of pass rate, cost and time per model" src="reports/2026-12-25/charts/scoreboard-light.svg">
</picture>

### Benchmark: profile `anthropic`, tier 1

Date: 2026-12-25. Prompts version: `af642b743b`. Checks written by: `claude-sonnet-5-6`. Official checks were auto-generated and validated against the live APIs.

| Model | Passed | First try | Checks passed | Held-out passed | Cost / connector | Time / connector | Runs |
|---|---|---|---|---|---|---|---|
| Claude Opus 5.5 (`claude-opus-5-5`) | 100% | 93% | 100% | 100% | $0.469 | 176s | 14 APIs x 1 |
| Claude Opus 5.6 (`claude-opus-5-6`) | 100% | 86% | 100% | 100% | $0.515 | 156s | 14 APIs x 1 |
| Claude Sonnet 5.6 (`claude-sonnet-5-6`) | 93% ± 0 | 71% | 99% | 100% | $0.236 | 120s | 14 APIs x 3 |
| Claude Haiku 5.5 (`claude-haiku-5-5`) | 90% ± 3 | 86% | 98% | 100% | $0.019 | 145s | 14 APIs x 3 |

Passed means every official check passed, at the first try or within the retry cap. ± is the standard deviation of the pass rate between repeats.

### Per API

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
<!-- bench:end -->

How to read this:

- The differences between models are small and come from three APIs. With 14 APIs, and one run per API
  for Opus, this is not enough to rank the two Opus models.
- Sonnet 5.6 failed the same check on JSONPlaceholder in all three runs: its connectors leave out
  `/users/{id}`, which the docs imply but do not state.
- Haiku 5.5 failed the same two USGS checks in all three runs: it returned a list wrapped in an object
  as one record.
- All 14 APIs are public and well known, so the models may have seen them in training.

## Architecture

```mermaid
flowchart TD
    docs[API docs] --> snap[Docs snapshot, hashed]
    snap --> disc[Discovery agent]
    snap --> exam[Examiner agent]
    disc --> spec[Connector spec]
    spec --> build[Build agent]
    build --> conn[Connector]
    subgraph sandbox [Sandbox: reaches only the target API]
        qa_run[QA tests]
        score_run[Official checks]
    end
    spec --> qa[QA agent]
    conn --> qa
    qa --> qa_run
    qa_run -- code is wrong --> build
    qa_run -- docs were misread --> disc
    exam --> raw[Validated against the raw API]
    raw --> checks[Frozen checks]
    checks --> score_run
    conn --> score_run
    score_run --> score[Score]
```

There is deliberately no path from the examiner or the frozen checks to the agents that build. The
build agent never sees the docs, so whatever discovery missed shows up as a gap instead of being
patched silently. Details: [docs/architecture.md](docs/architecture.md).

## How the evals work

1. The examiner writes 6 to 9 checks per API from the docs: listing, fetching by id, pagination, the
   end of pagination, filters, unknown ids, and retrying after a 429.
2. Each one is run against the raw API without any connector. What does not hold is thrown away.
3. The rest is frozen in `evals/checks/`. A connector passes only if it passes all of them.

The published checks were written by a model and validated against the live APIs (`provenance: auto` in
each file). `d2c checks review <api>` lets you go through them yourself.

Four of the 14 APIs are held out: they were not used while tuning the prompts and have their own column.
Check kinds, statuses and known weaknesses: [docs/evals.md](docs/evals.md).

## Spec schema

The spec is what discovery extracts from the docs. JSON Schema:
[docs/spec.schema.json](docs/spec.schema.json).

| Field | Content |
|---|---|
| `api` | name, version, `base_url`, other environments, docs URL and snapshot hash, docs type |
| `auth` | type (`none`, `api_key`, `bearer`, `basic`, two OAuth 2 flows, `custom`), where the credential goes, and the *name* of its environment variable |
| `endpoints[]` | id, method, path, operation type, path, query and body parameters, response shape, `records_path`, `read_only` |
| `pagination` | style (`none`, `page`, `offset_limit`, `cursor`, `link_header`, `next_url`, `token`), parameters, first page, maximum page size |
| `rate_limits` | documented limit, headers, backoff rule |
| `errors` | format, retryable status codes, what "not found" and "unauthorized" look like |
| `quirks[]` | anything that would surprise a developer |
| `confidence` | for each section above `high`, `medium` or `low`, with quotes from the docs |
| `unknowns[]` | what the docs do not say |

An excerpt of a real one:

<!-- spec:start -->
```json
{
  "api": {
    "name": "Hacker News API",
    "version": "v0",
    "base_url": "https://hacker-news.firebaseio.com/v0",
    "docs_type": "markdown"
  },
  "auth": {
    "type": "none"
  },
  "endpoints": [
    {
      "id": "list_topstories",
      "method": "GET",
      "path": "/topstories.json",
      "operation_type": "list",
      "response": {
        "shape": "scalar_array",
        "key_fields": [],
        "records_path": ""
      }
    }
  ],
  "pagination": {
    "style": "none"
  },
  "rate_limits": {
    "documented": "There is currently no rate limit."
  },
  "quirks": [
    "Paths end in .json (for example /item/8863.json). Omitting the suffix is not documented.",
    "Responses are JSON. The ?print=pretty parameter in the docs is only for human reading."
  ],
  "confidence": {
    "rate_limits": {
      "level": "high",
      "evidence": [
        {
          "claim": "No rate limit documented",
          "quote": "There is currently no rate limit.",
          "source": "URI and Versioning"
        }
      ]
    }
  },
  "unknowns": [
    "Whether authentication, API keys, or tokens are required is not stated in the docs; no auth section exists."
  ]
}
```

The whole file: [hackernews/spec.json](connectors/hackernews/spec.json).
<!-- spec:end -->

Quotes that do not occur in the docs are dropped and the section becomes `low`. QA tests
low-confidence sections first.

## Monitoring

`d2c monitor` runs the frozen checks again and compares the current docs with those the connector was
built from.

| Status | Checks | Docs |
|---|---|---|
| OK | pass | unchanged |
| DOCS_ONLY | pass | changed |
| FLAKY | pass in some of three attempts | any |
| API_CHANGED | fail | changed |
| API_BROKEN | fail | unchanged or unreachable |
| BLOCKED | the API refuses every request (HTTP 403, 429 or 451) | any |

The table also gives the reason for a failure. BLOCKED says nothing about the connector: some APIs
turn away cloud servers, such as those of GitHub Actions, and work from other places.

`.github/workflows/monitor.yml` does this every night without keys and publishes the table on the
`monitor-status` branch. For keyed APIs, add the key as a repository secret and uncomment the
two lines in the workflow. When something is broken, `d2c repair <api>` gives the failing checks and
the docs changes to the build loop.

## Security model

- Generated code runs only in a container: no root, read-only, no host files, limited CPU, memory and
  time, and a proxy that lets through the target API's hosts only.
- Before that, a static check refuses `eval`, `exec`, `open`, `subprocess` and everything else that is
  not on a short allowlist.
- Docs are treated as hostile. The agents that read them have no tools and can only fill in a schema.
- Keys come from the environment or `.env`, which can supply nothing but credentials. The sandbox gets
  only the target API's own key, if there is one, and that key is removed from everything it returns.
- Recordings are scrubbed, and secrets are scanned for at commit time and in CI.
- Every sandbox run is logged in `.d2c/sandbox-audit.jsonl`.

Read a generated connector before you use it in production; there it runs without this sandbox.
Details and known limits: [SECURITY.md](SECURITY.md).

## Cost and budget

- `--dry-run` on `build`, `eval` and `bench` estimates the cost without calling a model.
- `--cost-cap` is checked before every model call. Parallel calls that are already running still
  finish, so the total can end slightly above it.
- Model answers and docs are cached in `.d2c/`. An interrupted benchmark continues where it stopped.
- `d2c spend` shows the total so far.

What it cost here: about $0.02 per connector with Haiku 5.5, $0.24 with Sonnet 5.6 and $0.50 with
Opus, plus about $0.05 per API for the checks, once. The benchmark above cost $24.

## Extending it

- **A new API:** add an entry to `evals/suite.yaml`, then run `d2c checks regenerate` and
  `d2c eval --record`. The steps are in [CONTRIBUTING.md](CONTRIBUTING.md#adding-an-api).
- **A new model provider:** implement `ModelProvider` in `src/d2c/models/base.py` (one method) and
  register its models and prices.
- **Another connector language:** the parts that know Python are the contract
  (`agents/prompts/contract.md`), the build prompt, `sandbox/static_check.py` and `sandbox/harness.py`.
  The spec, the checks and the scoring do not depend on the language.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in
[SECURITY.md](SECURITY.md). MIT license, see [LICENSE](LICENSE).
Documentation and recorded responses of other projects keep their own terms, see
[THIRD_PARTY.md](THIRD_PARTY.md).

This project is not affiliated with the providers of the APIs it uses in its examples and evals.
