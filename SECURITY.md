# Security

docs2connector downloads text from the internet, gives it to a language model, and runs the code the
model writes. All three steps are treated as hostile.

## Reporting a vulnerability

Please use GitHub's private reporting ("Security" tab, "Report a vulnerability") instead of a public
issue. Include the version, the steps, and what an attacker could gain. Escapes from the sandbox,
leaks of credentials, and ways to send traffic to hosts outside the allowlist are the most
interesting ones.

## Generated code runs only in a sandbox

Connectors and QA tests never run on the host. Each run gets a new Docker container:

| Control | Setting |
|---|---|
| User | `65534:65534` (nobody), all capabilities dropped, `no-new-privileges` |
| Filesystem | read-only; `/scratch` is a 16 MB tmpfs, `noexec` |
| Host files | none: no mounts; code goes in on stdin, results come out on stdout |
| Limits | 256 MB memory, 1 CPU, 64 processes, 40 MB of output, 60 API requests per check |
| Time | 90 s per run, a little more for APIs that ask for slow requests; then the container is killed. If `d2c` itself is killed, a limit inside the container ends it 30 s later. 15 min per connector, checked between steps |
| Network | see below |

There is no option to run without the sandbox. Without Docker, `d2c` stops with an error.

### Network

The container is attached to an internal Docker network that has no route to the internet and no
address of the Docker host in it. That needs Docker 28; `d2c` refuses older versions. Its only peer is
a proxy container that opens tunnels to the target API's hosts, on port 443, and only if the name
resolves to a public address. The proxy also reads the server name in the TLS handshake, which must be
the same host, so an allowed host on a shared CDN is not a way to other sites. Everything else is
refused and logged, up to 2,000 events per run. Replays of recorded runs use `--network=none`.

For an API in the suite the hosts are listed in `evals/suite.yaml`. For any other API it is the one
host in the discovered base URL, or the hosts you name with `--host`.

### Credentials

The sandbox does not inherit your environment and cannot see `.env`. If an API needs a key, only that
variable is passed, for that run. An API outside the suite must then be used with `--host`, so docs
cannot decide where your key goes. `d2c monitor` and `d2c repair` ask for `--env` and `--host` too if a
connector wants a key for a host that is not in the suite, because the connector's folder may come from
someone else. The keys for the models are never used as API credentials.

The credential is removed from everything a run returns, also URL-encoded, in base64 or cut off,
before it is logged, recorded or shown to a model.

### Static check

Before anything runs, the code is parsed and compared with an allowlist: `httpx` plus a few standard
modules. `eval`, `exec`, `open`, file access through other modules, `subprocess`, `os.system`, sockets,
computed attribute names, changes to `httpx` and access to interpreter internals are refused.
Violations are recorded, and a connector that still has one at the end fails with the category
`unsafe_code`.

A check like this can be bypassed by a determined attacker. It is the first layer; the container is
the boundary.

### Audit log

`.d2c/sandbox-audit.jsonl` has one line per run: time, label, allowed hosts, outcome, the last 300
requests, how many connections the proxy let through, the blocked ones and the SHA-256 of the code. The code itself is in
`.d2c/sandbox-sources/<sha256>.py`.

## Documentation is untrusted input

- Docs can contain prompt injection. Every agent that reads them is told to use them only as facts.
- That instruction is not what protects you. The agents have no tools: they cannot run commands,
  read files or open URLs. Their only output is text that has to parse as a spec, a check file or
  Python that passes the static check.
- Only the discovery agent and the examiner see docs. The build agent sees the validated spec.
- The fetcher accepts only public http(s) addresses, connects to the address it checked, does so again
  for every redirect, and limits size and time. OpenAPI files that unfold into far more text than they
  contain are refused.
- Text from the docs can still end up in the spec and from there in a connector. Read a generated
  connector before you use it in production.

## Secrets and recordings

- Keys come from environment variables or `.env`, which is git-ignored. Only names that look like
  credentials are read from `.env`, so a file in someone else's folder cannot redirect traffic. The
  pre-commit hook refuses `.env` files and runs gitleaks; CI runs gitleaks over the full history.
- Recorded responses are scrubbed before they are saved: auth headers, cookies, tokens, emails,
  account ids. `tests/test_redact.py` fails if anything key-shaped is in the fixtures.
- Logs and error messages go through the same scrubber. Request headers are never logged.

## Known limits

- Docker shares the host kernel (on macOS and Windows, that of Docker's VM). For stronger isolation
  run Docker with gVisor or on a separate machine.
- The harness that runs the checks shares a process with the connector. The static check blocks the
  usual ways to tamper with it, but code written to cheat could in theory fake its own score.
- The proxy filters by host name. Data could still be sent to the target API itself. It cannot see
  inside TLS: a CDN that ignores the difference between the TLS name and the `Host` header could still
  be asked for another of its sites. Most refuse that.
- A credential that generated code disguises on purpose, for example by reversing it, is not
  recognised by the scrubber, nor is one shorter than 8 characters in base64. Use test keys with few
  rights.
- The requests counted per check are those made through `httpx` in the normal way.
- Connectors you copy out of this project run with your application's rights. The sandbox protects
  you during building and testing only.
