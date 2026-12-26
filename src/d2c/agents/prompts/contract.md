# Connector interface contract

A connector is ONE self-contained Python 3.12 module. It may import only `httpx` and these
standard modules: abc, base64, collections, contextlib, csv, dataclasses, datetime, decimal,
email.utils, enum, functools, hashlib, hmac, html, io, itertools, json, logging, math, os (only
`os.environ` / `os.getenv`), random, re, string, threading, time, types, typing, urllib.parse,
uuid, xml.etree.ElementTree. No eval/exec/open, no subprocess, no sockets, no async, no file
access, no `getattr` with a computed name, no access to private modules of httpx.

It defines:

```python
class ConnectorError(Exception): ...  # base; has .status (int | None)


class NotFoundError(ConnectorError): ...  # the requested record does not exist


class AuthError(ConnectorError): ...  # 401/403 or rejected/missing credential


class RateLimitError(ConnectorError): ...  # still rate limited after all retries


ENDPOINTS: dict[
    str, dict
]  # endpoint id -> {"method": "GET", "url": "https://host/full/path/{param}", "operation": "list"}


class Connector:
    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ): ...
    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]: ...
    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]: ...
    def get(self, endpoint: str, params: dict | None = None) -> dict: ...
    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict: ...
```

Rules:
- `ENDPOINTS[...]["url"]` is the full URL template including the base URL, with `{name}` for path
  parameters and no query string. `base_url`, when given, replaces the default base URL.
- `params` uses the API's own (wire) parameter names. Names that occur in the URL template fill the
  path; everything else is sent as the query string unchanged, including names the connector does
  not know. The caller's values always win over the connector's defaults.
- `list_pages` yields one list of records per HTTP page and is lazy: it must not request page N+1
  before the caller asks for it. It starts from the caller's page/offset/cursor if one is given and
  keeps the caller's page size. It stops at the end of the data (empty page, short page, no next
  link, or documented total) and never loops forever. It never yields an empty page. For endpoints
  without pagination it yields exactly one page.
- `list` flattens `list_pages` and stops after `limit` records.
- `get` works with any GET endpoint. It returns the single resource as a dict, unwrapped from any
  envelope such as `{"data": {...}}`. If the response is a collection holding one record, it returns
  that record; if it holds none, it raises NotFoundError.
- `create` posts to a write endpoint; if the API has none it raises ConnectorError.
- `credentials` maps environment variable NAMES to values; anything missing falls back to
  `os.environ`. Never hardcode or log a credential.
- 429 and retryable 5xx/transport errors are retried up to `max_retries` times. `Retry-After` is
  honoured (seconds or HTTP date); otherwise use exponential backoff starting at 0.5 s. Waits use
  `time.sleep` and are capped at 30 s.
- A 404, or the API's own documented way of saying "no such record", raises NotFoundError.

Record normalisation (applies to every record from `list_pages`, `list` and `get`):
- JSON objects are returned as they are: do not rename, flatten, drop or add fields.
- If records are plain values (a list of ids or strings), each becomes `{"value": x}`.
- If the collection is an object map keyed by id, code or date (`{"AUD": ..., "BGN": ...}`), each
  entry becomes `{"key": k, "value": v}`.
- XML elements become dicts: keys are local tag names without namespace; an element with only text
  becomes its stripped string; attributes become `"@name"`; an element with attributes and text
  keeps the text under `"#text"`; tags that repeat within one parent become a list.
