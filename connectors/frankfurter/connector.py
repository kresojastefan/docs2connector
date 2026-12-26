"""Connector for the Frankfurter API (v2): exchange rates, providers and currencies.

The API is public and unauthenticated, and it does not paginate: each request returns
its full result in one response. Pagination therefore yields at most one page per call.
"""

from __future__ import annotations

import email.utils
import logging
import re
import time
import urllib.parse
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

import httpx

log = logging.getLogger(__name__)

BASE = "https://api.frankfurter.dev/v2"
USER_AGENT = "docs2connector-frankfurter/1.0 (+https://api.frankfurter.dev)"
RETRYABLE = {429, 500, 502, 503, 504}
BACKOFF_START = 0.5
MAX_WAIT = 30.0
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The request was rejected for authentication or authorisation reasons."""


class RateLimitError(ConnectorError):
    """The API still rate limited the request after all retries."""


ENDPOINTS: dict[str, dict] = {
    "rates_list": {"method": "GET", "url": f"{BASE}/rates", "operation": "list"},
    "rate_pair": {"method": "GET", "url": f"{BASE}/rate/{{base}}/{{quote}}", "operation": "get"},
    "providers_list": {"method": "GET", "url": f"{BASE}/providers", "operation": "list"},
    "provider_get": {"method": "GET", "url": f"{BASE}/providers/{{provider}}", "operation": "get"},
    "currencies_list": {"method": "GET", "url": f"{BASE}/currencies", "operation": "list"},
    "currency_get": {"method": "GET", "url": f"{BASE}/currency/{{code}}", "operation": "get"},
    "provider_rates": {
        "method": "GET",
        "url": f"{BASE}/providers/{{provider}}/rates",
        "operation": "list",
    },
    "provider_rate_pair": {
        "method": "GET",
        "url": f"{BASE}/providers/{{provider}}/rate/{{base}}/{{quote}}",
        "operation": "get",
    },
    "coverage": {"method": "GET", "url": f"{BASE}/coverage", "operation": "get"},
}


def _item(value: Any) -> dict:
    """Wrap a plain scalar as {"value": x}; pass JSON objects through unchanged."""
    return value if isinstance(value, dict) else {"value": value}


def _unwrap(payload: Any) -> Any:
    """Strip a {"data": ...} envelope if present."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), (dict, list)):
        return payload["data"]
    return payload


def _records(payload: Any, collection: bool) -> list[dict]:
    """Normalise a response body into a list of records.

    For collections, a single-key envelope holding a list is unwrapped, and an
    object map keyed by id/code/date becomes {"key": k, "value": v} entries.
    For single resources, a dict is returned as one record.
    """
    payload = _unwrap(payload)
    if payload is None:
        return []
    if isinstance(payload, list):
        return [_item(x) for x in payload]
    if isinstance(payload, dict):
        if not collection:
            return [payload]
        if len(payload) == 1:
            (only,) = payload.values()
            if isinstance(only, list):
                return [_item(x) for x in only]
        return [{"key": k, "value": v} for k, v in payload.items()]
    return [{"value": payload}]


def _query_value(value: Any) -> Any:
    """Render a Python value for the query string."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value)
    return value


class Connector:
    """Read-only client for the Frankfurter API. No credentials are required."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        # The API is unauthenticated; credentials are accepted for interface
        # compatibility and never sent or logged.
        self._base = (base_url or BASE).rstrip("/")
        self._max_retries = max_retries
        self._http = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._http.close()

    def __enter__(self) -> Connector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ----- public API -------------------------------------------------------

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield the records of one response as a single page.

        The API has no paging parameters, so at most one request is made. The
        request happens lazily on the first iteration step.
        """
        if max_pages is not None and max_pages < 1:
            return
        spec = self._spec(endpoint)
        payload = self._call(spec, params)
        records = _records(payload, collection=spec["operation"] == "list")
        if records:
            yield records

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records from list_pages, stopping after `limit` records."""
        if limit is not None and limit <= 0:
            return
        count = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                yield record
                count += 1
                if limit is not None and count >= limit:
                    return

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return one record, unwrapped from any envelope.

        Raises NotFoundError if the response holds no record.
        """
        spec = self._spec(endpoint)
        records = _records(self._call(spec, params), collection=False)
        if not records:
            raise NotFoundError(f"{endpoint}: no record returned", 404)
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Not supported: the Frankfurter API exposes no write endpoints."""
        raise ConnectorError("Frankfurter API has no write endpoints")

    # ----- internals --------------------------------------------------------

    def _spec(self, endpoint: str) -> dict:
        try:
            return ENDPOINTS[endpoint]
        except KeyError:
            raise ConnectorError(f"unknown endpoint: {endpoint!r}") from None

    def _call(self, spec: dict, params: dict | None) -> Any:
        """Build the URL and query from caller params, send it, and return the JSON body."""
        template = spec["url"].replace(BASE, self._base, 1)
        query = dict(params or {})
        path_values: dict[str, str] = {}
        for name in _PLACEHOLDER.findall(template):
            value = query.pop(name, None)
            if value is None or value == "":
                raise ConnectorError(f"missing path parameter: {name!r}")
            path_values[name] = urllib.parse.quote(str(value), safe="")
        url = _PLACEHOLDER.sub(lambda m: path_values[m.group(1)], template)
        wire = {
            k: _query_value(v) for k, v in query.items() if v is not None and v != ""
        }
        return self._send(spec["method"], url, wire)

    def _send(self, method: str, url: str, query: dict[str, Any]) -> Any:
        """Send a request, retrying transport errors and retryable statuses."""
        attempt = 0
        while True:
            try:
                resp = self._http.request(method, url, params=query or None)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"transport error: {exc}") from exc
                self._pause(attempt, None)
                attempt += 1
                continue

            if resp.status_code in RETRYABLE:
                if attempt >= self._max_retries:
                    error_cls = RateLimitError if resp.status_code == 429 else ConnectorError
                    raise error_cls(
                        f"HTTP {resp.status_code} after retries: {self._message(resp)}",
                        resp.status_code,
                    )
                self._pause(attempt, resp.headers.get("Retry-After"))
                attempt += 1
                continue

            return self._decode(resp)

    def _decode(self, resp: httpx.Response) -> Any:
        """Map error statuses to exceptions and decode successful JSON bodies."""
        status = resp.status_code
        if status == 404:
            raise NotFoundError(self._message(resp), status)
        if status in (401, 403):
            raise AuthError(self._message(resp), status)
        if status >= 400:
            raise ConnectorError(self._message(resp), status)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise ConnectorError("response body is not valid JSON", status) from exc

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        """Extract the API's 'message' field, falling back to the raw body."""
        try:
            body = resp.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            return body["message"]
        return resp.text[:200] or f"HTTP {resp.status_code}"

    def _pause(self, attempt: int, retry_after: str | None) -> None:
        """Sleep before a retry: honour Retry-After, else exponential backoff, capped."""
        delay = self._parse_retry_after(retry_after)
        if delay is None:
            delay = BACKOFF_START * (2**attempt)
        delay = min(max(delay, 0.0), MAX_WAIT)
        log.debug("retrying after %.2fs (attempt %d)", delay, attempt + 1)
        time.sleep(delay)

    @staticmethod
    def _parse_retry_after(value: str | None) -> float | None:
        """Parse Retry-After as seconds or as an HTTP date."""
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            pass
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return (when - datetime.now(timezone.utc)).total_seconds()
