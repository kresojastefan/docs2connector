# Contributing

## Set up

You need [uv](https://docs.astral.sh/uv/), Docker 28 or newer, and gitleaks for the commit hook.

```bash
uv sync
```
```bash
uvx pre-commit install
```
```bash
uv run pytest
```

Tests need no key. Those marked `docker` are skipped if Docker is not running.

## Before a pull request

```bash
uv run d2c gate --no-live
```

The gate runs lint, types, tests, two secret scans and the offline eval, and compares the result with
the last baseline. If you changed a prompt, the spec schema or the model layer, run it without
`--no-live`. That needs `ANTHROPIC_API_KEY` and costs a few cents. The result is added to
`evals/history.md`; commit that line too.

## Rules

- **Never commit a secret**, a real account's data, or anything from a private API.
- **Do not tune on held-out APIs.** They are marked `held_out: true` in `evals/suite.yaml`. Look at
  their results only after a prompt change is final.
- **Do not edit frozen checks to make a model pass.** If a check is wrong about the API, fix it with
  `d2c checks review <api>` and explain why in the pull request. It changes every model's score.
- **Generated code runs in the sandbox.** Changes that loosen it need a very good reason.
- Dependencies are few and pinned. Discuss new ones first.

## Adding an API

1. Add an entry to `evals/suite.yaml`. Tier 1 must work without a key, be read-only and be fine with
   automated use. Set `snapshot: commit` only if the docs' licence allows redistribution,
   and then add its notice to [THIRD_PARTY.md](THIRD_PARTY.md).
2. `uv run d2c checks regenerate <id>` writes the checks and validates them against the live API.
3. `uv run d2c checks review <id>` if you want them to count as human-reviewed.
4. `uv run d2c eval --apis <id> --record` builds it once and saves the offline fixture.

## Adding a model provider

Implement `ModelProvider` from `src/d2c/models/base.py` (one method, `complete`), add its models to
`MODELS` in `registry.py` and their prices to `PRICES` in `cost.py`.
