"""Read-only connector for the Datamuse word-finding API.

Datamuse needs no credential today. The docs say an API key will be required
from 2027-02-01, but the header or parameter name is undocumented, so this
module sends no key. The ``credentials`` argument is accepted for interface
compatibility and is not used.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "https://api.datamuse.com"
USER_AGENT = "docs2connector-datamuse/1.0 (+https://www.datamuse.com/api/)"
MAX_BACKOFF_SECONDS = 30.0
BASE_BACKOFF_SECONDS = 0.5
_ENVELOPE_KEYS = ("data", "results", "items", "records")
_PATH_PARAM = re.compile(r"\{(\w+)\}")


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist or no results matched."""


class AuthError(ConnectorError):
    """The request was rejected or lacked a required credential."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


# Per-endpoint table: path, size parameter used by list(), and required params.
_SPECS: dict[str, dict[str, Any]] = {
    "search_words": {
        "path": "/words",
        "operation": "list",
        "size_param": "max",
        "max_size": 1000,
        "required": (),
    },
    "suggest_words": {
        "path": "/sug",
        "operation": "list",
        "size_param": "max",
        "max_size": 1000,
        "required": ("s",),
    },
}

ENDPOINTS: dict[str, dict] = {
    name: {
        "method": "GET",
        "url": DEFAULT_BASE_URL + spec["path"],
        "operation": spec["operation"],
    }
    for name, spec in _SPECS.items()
}


def _normalise(item: Any) -> dict:
    """Wrap plain values as {"value": x}; leave objects untouched."""
    return item if isinstance(item, dict) else {"value": item}


def _records(body: Any) -> list[dict]:
    """Extract normalised records from a response body."""
    if isinstance(body, list):
        return [_normalise(item) for item in body]
    if isinstance(body, dict):
        for key in _ENVELOPE_KEYS:
            inner = body.get(key)
            if isinstance(inner, list):
                return [_normalise(item) for item in inner]
            if isinstance(inner, dict):
                return [inner]
        # Object map keyed by id, code or date.
        return [{"key": k, "value": v} for k, v in body.items()]
    return []


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse Retry-After as seconds or an HTTP date."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class Connector:
    """Client for the Datamuse API (search and suggest endpoints)."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ) -> None:
        self._credentials = credentials or {}
        self._base = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._max_retries = max(0, max_retries)
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> "Connector":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _spec(self, endpoint: str) -> dict[str, Any]:
        if endpoint not in _SPECS:
            raise ConnectorError(f"unknown endpoint: {endpoint}")
        return _SPECS[endpoint]

    def _url(self, endpoint: str) -> str:
        url = ENDPOINTS[endpoint]["url"]
        if self._base != DEFAULT_BASE_URL:
            url = self._base + url[len(DEFAULT_BASE_URL):]
        return url

    def _build(self, endpoint: str, params: dict | None) -> tuple[str, dict]:
        """Fill path parameters and return (url, query params)."""
        spec = self._spec(endpoint)
        query = {k: v for k, v in (params or {}).items() if v is not None}
        for name in spec["required"]:
            if query.get(name) in (None, ""):
                raise ConnectorError(f"missing required parameter: {name}")
        template = self._url(endpoint)
        values: dict[str, str] = {}
        for name in _PATH_PARAM.findall(template):
            if name not in query:
                raise ConnectorError(f"missing path parameter: {name}")
            values[name] = quote(str(query.pop(name)), safe="")
        url = _PATH_PARAM.sub(lambda m: values[m.group(1)], template)
        return url, query

    def _send(self, method: str, url: str, query: dict) -> Any:
        """Send a request with retries; return the decoded JSON body."""
        attempt = 0
        while True:
            try:
                response = self._client.request(method, url, params=query)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(
                        f"transport error: {type(exc).__name__}"
                    ) from None
                self._backoff(attempt, None)
                attempt += 1
                continue

            status = response.status_code
            if status == 429 or status >= 500:
                if attempt >= self._max_retries:
                    if status == 429:
                        raise RateLimitError("rate limited; retries exhausted", 429)
                    raise ConnectorError(f"server error {status}", status)
                self._backoff(attempt, _retry_after_seconds(response))
                attempt += 1
                continue
            if status in (401, 403):
                raise AuthError(f"request rejected with status {status}", status)
            if status == 404:
                raise NotFoundError("resource not found", 404)
            if status >= 400:
                raise ConnectorError(f"request failed with status {status}", status)
            try:
                return response.json()
            except ValueError:
                raise ConnectorError("response was not valid JSON", status) from None

    @staticmethod
    def _backoff(attempt: int, retry_after: float | None) -> None:
        wait = retry_after if retry_after is not None else BASE_BACKOFF_SECONDS * (2**attempt)
        time.sleep(min(wait, MAX_BACKOFF_SECONDS))

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield the single response page for this endpoint.

        Datamuse has no paging; result count is controlled by the ``max``
        parameter. Empty results yield nothing.
        """
        if max_pages is not None and max_pages < 1:
            return
        url, query = self._build(endpoint, params)
        records = _records(self._send("GET", url, query))
        if records:
            yield records

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records, stopping after ``limit`` if given."""
        if limit is not None and limit <= 0:
            return
        spec = self._spec(endpoint)
        query = dict(params or {})
        size = spec["size_param"]
        if limit is not None and query.get(size) is None:
            query[size] = min(limit, spec["max_size"])
        count = 0
        for page in self.list_pages(endpoint, query):
            for record in page:
                yield record
                count += 1
                if limit is not None and count >= limit:
                    return

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return one record; raise NotFoundError if the response is empty."""
        url, query = self._build(endpoint, params)
        body = self._send("GET", url, query)
        if isinstance(body, dict) and not any(
            isinstance(body.get(k), (dict, list)) for k in _ENVELOPE_KEYS
        ):
            if not body:
                raise NotFoundError("no record returned", 200)
            return body
        records = _records(body)
        if not records:
            raise NotFoundError("no record returned", 200)
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Create a record. Datamuse is read-only, so this always raises."""
        raise ConnectorError(f"endpoint does not support create: {endpoint}")
