# Architecture

## One build, step by step

1. **Fetch the docs** (`docs.py`). HTML becomes plain text, OpenAPI files are condensed. The text is
   capped at 90,000 characters, hashed and stored as a snapshot. Everything later refers to that hash.
2. **Write the official checks** (`agents/examiner.py`, `checks.py`), if the API has none yet. The
   examiner sees the docs and the connector contract. Each check is run against the raw API with
   plain HTTP; what does not hold there is discarded. The rest is frozen as YAML.
3. **Discover** (`agents/discovery.py`). The docs become a spec that has to validate. Evidence quotes
   must occur in the docs.
4. **Build** (`agents/build.py`). The build agent sees the spec and the contract, never the docs.
5. **Test** (`agents/qa.py`). The QA agent sees the spec and the code, starts with the
   low-confidence sections, and its tests run in the sandbox against the live API.
6. **Repair.** For each failing test, QA decides who is at fault. A connector fault goes to the build
   agent with the recorded HTTP exchange. A misread spec goes back to discovery first. A wrong test
   is dismissed. At most three loops.
7. **Score** (`score.py`). The harness runs the frozen checks. Nothing from step 5 counts here, and
   the result never goes back to an agent.

## Who sees what

| | Docs | Spec | Connector | QA tests | Official checks |
|---|---|---|---|---|---|
| Examiner | yes | no | no | no | writes them |
| Discovery | yes | writes it | no | no | no |
| Build | no | yes | writes it | failures only | no |
| QA | no | yes | yes | writes them | no |
| Harness | no | no | runs it | runs them | runs them |

`tests/test_isolation.py` checks the imports behind this table, and `tests/test_pipeline.py` checks
the actual prompts. `d2c repair` is the one exception: it shows failing checks to the build agent.

## The connector contract

Every connector is one Python module that needs only `httpx`. It has an `ENDPOINTS` table with full
URL templates and a `Connector` class with `list_pages`, `list`, `get` and `create`. The full text the
agents get is in [`contract.md`](../src/d2c/agents/prompts/contract.md).

The harness finds the endpoint for a check by matching the check's URL with those templates. This is
how checks written without knowledge of the connector can be run against it.

## The harness

`sandbox/harness.py` runs inside the container. It loads the module and wraps `httpx`'s transport to
log requests, cap them at 60 per check, inject a 429 for the retry check, and record or replay responses.

## Models

An agent asks `ModelClient` for an answer. The client checks the cost cap, looks in the answer cache,
calls the provider, and books the cost. Agents know nothing about providers. v1 has one, Anthropic;
ids like `vendor/model` are recognised as OpenRouter models and skipped with a message.

## Files

| Path | Content | In git |
|---|---|---|
| `evals/suite.yaml` | the APIs, their hosts and tiers | yes |
| `evals/checks/` | frozen official checks | yes |
| `evals/snapshots/` | docs text or hash | yes |
| `evals/fixtures/` | scrubbed recordings for offline runs | yes |
| `evals/baselines/`, `evals/history.md` | gate results | yes |
| `connectors/` | built connectors with spec and metadata | yes |
| `benchmarks/` | published benchmark results | yes |
| `reports/<date>/` | the report made from them | yes |
| `runs/` | output of every eval and benchmark | no |
| `.d2c/` | answer cache, spend ledger, sandbox audit log | no |
