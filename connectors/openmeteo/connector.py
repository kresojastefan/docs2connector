"""Open-Meteo Geocoding API connector."""

from __future__ import annotations

import email.utils
import httpx
import itertools
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Iterator
from urllib.parse import quote

DEFAULT_BASE = "https://geocoding-api.open-meteo.com/v1"
CUSTOMER_BASE = "https://customer-geocoding-api.open-meteo.com/v1"
API_KEY_ENV = "OPEN_METEO_API_KEY"
MAX_COUNT = 100
MAX_BACKOFF = 30.0

ENDPOINTS: dict[str, dict] = {
    "search_locations": {
        "method": "GET",
        "url": f"{DEFAULT_BASE}/search",
        "operation": "search",
    },
    "get_location": {
        "method": "GET",
        "url": f"{DEFAULT_BASE}/get",
        "operation": "get",
    },
}

# Per-endpoint behaviour. Open-Meteo does not paginate: "count" caps the result size.
_SPECS: dict[str, dict] = {
    "search_locations": {
        "records_path": "results",
        "page_size": "count",
        "required": ("name",),
    },
    "get_location": {
        "records_path": None,
        "page_size": None,
        "required": ("id",),
    },
}


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The API key is missing or rejected."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


def _retry_after_seconds(value: str) -> float | None:
    """Parse a Retry-After header given as seconds or an HTTP date."""
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _extract(body: Any, records_path: str | None) -> list:
    """Return the raw record list from a response body."""
    if isinstance(body, list):
        return body
    if not isinstance(body, dict):
        raise ConnectorError("unexpected response shape")
    if records_path is not None:
        value = body.get(records_path)
        if value is None:
            return []
        return value if isinstance(value, list) else [value]
    for key in ("results", "data", "result"):
        value = body.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
    return [body]


def _normalise(items: list) -> list[dict]:
    """Wrap plain values so every record is a dict."""
    return [x if isinstance(x, dict) else {"value": x} for x in items]


class Connector:
    """Client for the Open-Meteo Geocoding API."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        api_key = (credentials or {}).get(API_KEY_ENV) or os.environ.get(API_KEY_ENV)
        self._api_key = api_key or None
        if base_url:
            self._base = base_url.rstrip("/")
        elif self._api_key:
            # Commercial keys must use the customer- host.
            self._base = CUSTOMER_BASE
        else:
            self._base = DEFAULT_BASE
        self._max_retries = max(0, max_retries)
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": "docs2connector-open-meteo-geocoding/1.0",
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def _spec(self, endpoint: str) -> dict:
        if endpoint not in ENDPOINTS:
            raise ConnectorError(f"unknown endpoint: {endpoint}")
        return _SPECS[endpoint]

    def _build(self, endpoint: str, params: dict | None) -> tuple[str, dict]:
        """Fill path parameters and assemble the wire query string."""
        spec = self._spec(endpoint)
        url = self._base + ENDPOINTS[endpoint]["url"][len(DEFAULT_BASE):]
        query = dict(params or {})
        for name in re.findall(r"\{(\w+)\}", url):
            if name not in query:
                raise ConnectorError(f"missing path parameter: {name}")
            value = quote(str(query.pop(name)), safe="")
            url = url.replace("{" + name + "}", value)
        for name in spec["required"]:
            if query.get(name) in (None, ""):
                raise ConnectorError(f"missing required parameter: {name}")
        if self._api_key and "apikey" not in query:
            query["apikey"] = self._api_key
        return url, query

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        delay = _retry_after_seconds(retry_after) if retry_after else None
        if delay is None:
            delay = 0.5 * (2**attempt)
        time.sleep(min(delay, MAX_BACKOFF))

    def _request(self, url: str, query: dict) -> Any:
        """Perform a GET with retries and map failures to connector errors."""
        for attempt in itertools.count():
            try:
                resp = self._client.get(url, params=query)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(
                        f"transport error: {type(exc).__name__}"
                    ) from None
                self._backoff(attempt, None)
                continue
            status = resp.status_code
            if status == 429 or status >= 500:
                if attempt >= self._max_retries:
                    if status == 429:
                        raise RateLimitError("rate limited", status)
                    raise ConnectorError(f"server error HTTP {status}", status)
                self._backoff(attempt, resp.headers.get("Retry-After"))
                continue
            break

        reason = _reason(resp)
        if status in (401, 403) or (status == 400 and "apikey" in reason.lower()):
            raise AuthError(f"authentication failed: {reason}", status)
        if status == 404 or "not found" in reason.lower():
            raise NotFoundError(f"not found: {reason}", status)
        if status >= 400:
            raise ConnectorError(f"HTTP {status}: {reason}", status)

        try:
            body = resp.json()
        except ValueError:
            raise ConnectorError("invalid JSON response", status) from None
        if isinstance(body, dict) and body.get("error") is True:
            raise ConnectorError(str(body.get("reason") or "API error"), status)
        return body

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield one page of records. Open-Meteo has no paging, so this yields at most one page."""
        spec = self._spec(endpoint)
        url, query = self._build(endpoint, params)
        body = self._request(url, query)
        records = _normalise(_extract(body, spec["records_path"]))
        if records:
            yield records

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records, sizing the server's count parameter to the limit."""
        params = dict(params or {})
        if limit is not None:
            if limit <= 0:
                return
            size_param = self._spec(endpoint)["page_size"]
            if size_param and size_param not in params:
                params[size_param] = min(limit, MAX_COUNT)
        seen = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                yield record
                seen += 1
                if limit is not None and seen >= limit:
                    return

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return a single record, or raise NotFoundError if there is none."""
        spec = self._spec(endpoint)
        url, query = self._build(endpoint, params)
        body = self._request(url, query)
        records = [r for r in _normalise(_extract(body, spec["records_path"])) if r]
        if not records:
            raise NotFoundError("no record found", 404)
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Not supported: the API exposes no write endpoints."""
        raise ConnectorError("this API has no write endpoints")


def _reason(resp: httpx.Response) -> str:
    """Extract the API's error reason, falling back to the status code."""
    try:
        body = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    if isinstance(body, dict):
        reason = body.get("reason") or body.get("message")
        if reason:
            return str(reason)
    return f"HTTP {resp.status_code}"
