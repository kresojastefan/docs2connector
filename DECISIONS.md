# Decisions

Choices made while building v1, with the alternatives. Newest last within each group.

## Security and sandbox

- **Egress control: internal Docker network plus an allowlisting proxy.** The sandbox container has
  no route out; its only peer is a small CONNECT proxy that tunnels to the target API's hosts on
  port 443. Alternatives: iptables rules (needs root on the host, does not work on Docker Desktop)
  or trusting an in-process hook (generated code could bypass it).
- **No mounts at all.** Code goes in on stdin and results come out on stdout behind a random marker.
  A read-only bind mount would also work, but a mistake in the path could expose host files.
- **Docker is required, also for the demo and the offline eval.** Recorded connectors are still
  generated code, so they run in the same sandbox, with `--network=none`. There is no "run without
  sandbox" switch.
- **An unsafe-code violation goes through the QA loop like any other failure.** It is always logged,
  and code that violates the rules never runs. A connector whose final version still violates them
  scores FAIL / `unsafe_code`. Failing at once would punish an accidental `import sys`.
- **The static check was tightened after the benchmark.** A self-review found that `io.open`,
  `logging.FileHandler` and `ElementTree.parse` passed it. (Inside the container they could only read
  the image's own files.) All 321 stored sources were checked again and none is newly refused, so the
  benchmark results are unaffected.
- **Credentials for an API outside the suite need `--host`.** Otherwise the host would come from
  untrusted docs, and a malicious page could have the credential sent to itself.
- **An independent review before publishing found gaps between SECURITY.md and the code.** Fixed: the
  proxy compares the TLS server name with the allowed host; the network hides the Docker host;
  credentials are removed from sandbox results in all common spellings; a connector's `meta.json` can no
  longer choose where a key goes; `.env` supplies credentials only; output is limited; the docs fetcher
  connects to the address it checked. `tests/test_boundaries.py` has one attack for each. A second review of those fixes
  found no way out of the sandbox, but ways to hang the docs parser, spellings of a key the scrubber
  missed, and runs that outlived a killed `d2c`. These are fixed and tested as well.
- **Docker 28 is the minimum.** Older versions cannot hide the host's address on an internal network.
  A clear error is better than a weaker sandbox.
- **Connectors may not change `httpx`; QA tests may.** The harness counts and records requests there. In
  a test, faking a response that way is normal. All stored connectors and test files (277 different
  ones) were checked again and none is newly refused.
- **Commits use GitHub's no-reply address**, set for this repository only. It links them to the
  author's profile without putting a private address in public history.
- **No Dockerfile for the tool itself.** The repository's Dockerfile is the sandbox image. Running
  `d2c` in a container would need the host's Docker socket, which is root on the host.

## Pipeline

- **Fenced JSON or Python plus validation, not provider-specific structured outputs.** Every answer
  is parsed and checked with Pydantic or the static checker, and errors go back to the model (three
  attempts). This works the same for every provider.
- **No refusal fallbacks.** Anthropic's API can hand a declined request to another model. That would
  put one model's work under another model's name in the benchmark, so a refusal is a failed run.
- **Evidence quotes are checked against the docs.** Quotes that do not occur there are dropped and
  the section becomes low confidence, which makes QA test it first.
- **Checks address URLs, not connector endpoints.** The examiner never sees the spec, so it cannot
  know endpoint names. The harness matches each check's URL to the URL templates in the connector's
  `ENDPOINTS`.
- **The QA agent judges its own failing tests** (connector, spec or test at fault). It can dismiss a
  wrong test, but it has no influence on the official score.
- **Medium effort for every model**, set explicitly. Defaults differ between model generations.

## Evals

- **Examiner: Sonnet 5.6, one set of checks shared by all models.** The default builder is Haiku, so
  they differ. In the Sonnet 5.6 rows of the benchmark the builder and the examiner are the same
  model. A second examiner only for those rows would have made the scores incomparable.
- **Checks are labelled "auto" until a person has reviewed them.** `d2c checks review` changes the
  label. Nobody has done this yet, and the README says so.
- **The examiner prompt was adjusted on tuning APIs before the checks were frozen.** The first drafts
  for Hacker News, PokéAPI and USGS contained unfair checks (one endpoint used both as a list and as
  a single record; obscure resources), so the prompt got a "one fair reading" rule and those three
  files were written again. The held-out APIs' checks were generated once, with the final prompt.
- **`pagination_stop` allows a 5% difference in the record count**, rounded down, so it is exact below
  20 records. Large live collections grow.
- **The visual report states results and recommends nothing.** Its headlines are computed, so they stay
  true for the next benchmark. Blue marks the lowest average cost and the page says so. Failure
  reasons are the recorded check messages. The HTML page loads two fonts from Google Fonts and
  falls back to system fonts offline. The README version uses SVG files, because GitHub runs no scripts.
- **Reports are dated and carry their own data** (`reports/<date>/results.json`), so an older report
  stays correct after the benchmark is run again. They explain results, not how to use the tool.
- **No check was changed after the benchmark**, although one is debatable: Sonnet 5.6 fails the
  `/users/1` check on JSONPlaceholder in every run, and the docs only imply that URL.
- **API substitutions.** REST Countries (free API deprecated) and Gutendex (timed out repeatedly)
  were dropped. Nager.Date now lives at nagerholidays.com, so that version is used.
- **Docs snapshots.** The text is committed only when the docs' licence allows it. For the others the
  repository has the URL and the hash, and the text is fetched on first use.
- **Repeats are independent but resumable.** The answer cache key includes the repeat number, so run
  2 never reuses run 1's answers, and an interrupted benchmark continues without paying twice.
  Reported cost and time are always those of the original calls.
- **Offline eval compares with the recording instead of demanding a pass.** One recorded Haiku build
  (USGS) fails two checks. Replacing it with a lucky one would hide that, so the test is that every
  replay scores exactly as recorded.
- **Repaired connectors are not benchmark entries**, because `d2c repair` shows failing official
  checks to the builder.

## Cost

- **Opus runs once per API, Sonnet and Haiku three times**, to keep the benchmark affordable.
- **The estimator was recalibrated once.** It first predicted $47 for the full benchmark. Measured
  runs used about half the assumed tokens, so it now uses those measurements, rounded up.

## Monitoring

- **History is JSONL, status is a Markdown table**, kept on a `monitor-status` branch by the nightly
  workflow. No database, no service, and `main` gets no nightly commits.
- **Docs drift is measured against the docs the connector was built from.** After a repair or
  `d2c monitor --accept-docs` the new docs become the reference; otherwise DOCS_ONLY would never
  clear.
- **BLOCKED is its own status.** Open Brewery DB failed every check in the first run on GitHub and
  passed elsewhere. An API that refuses every request is not a broken connector, so it does not count
  as a breakage and `d2c repair` spends nothing on it. A 401 stays API_BROKEN: the API wants a key.

## Tooling

- **pytest-xdist** is an extra development dependency; the suite starts many containers and runs
  about four times faster in parallel.
