"""Connector for the Nager.Date Community API (v4).

The API requires no authentication and documents no pagination, so every
list endpoint yields at most one page. Errors use JSON problem details.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import re
import time
from typing import Any, Iterator
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "https://nagerholidays.com/api"
USER_AGENT = "docs2connector-nager/1.0 (+https://nagerholidays.com)"
BASE_BACKOFF = 0.5
MAX_BACKOFF = 30.0
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The request was rejected as unauthorised or forbidden."""


class RateLimitError(ConnectorError):
    """The API kept rate limiting after all retries."""


ENDPOINTS: dict[str, dict] = {
    "get_country": {
        "method": "GET",
        "url": "https://nagerholidays.com/api/v4/Countries/{countryCode}",
        "operation": "get",
    },
    "list_countries": {
        "method": "GET",
        "url": "https://nagerholidays.com/api/v4/Countries/Available",
        "operation": "list",
    },
    "list_holidays": {
        "method": "GET",
        "url": "https://nagerholidays.com/api/v4/Holidays/{countryCode}/{year}",
        "operation": "list",
    },
    "list_next_holidays": {
        "method": "GET",
        "url": "https://nagerholidays.com/api/v4/Holidays/{countryCode}/Next",
        "operation": "list",
    },
    "check_today_holiday": {
        "method": "GET",
        "url": "https://nagerholidays.com/api/v4/IotHolidays/{isoCode}/IsToday/{offset}",
        "operation": "get",
    },
    "get_versions": {
        "method": "GET",
        "url": "https://nagerholidays.com/api/v4/Versions",
        "operation": "get",
    },
}

# Per-endpoint behaviour. "shape" is the response form: "object" (one JSON
# object), "array" (JSON array), or "status" (result carried by HTTP status).
# "ranges" bounds integer path parameters.
_SPECS: dict[str, dict[str, Any]] = {
    "get_country": {"shape": "object"},
    "list_countries": {"shape": "array"},
    "list_holidays": {"shape": "array"},
    "list_next_holidays": {"shape": "array"},
    "check_today_holiday": {"shape": "status", "ranges": {"offset": (-12, 12)}},
    "get_versions": {"shape": "object"},
}


def _as_record(item: Any) -> dict[str, Any]:
    """Return JSON objects unchanged; wrap plain values as {"value": x}."""
    return item if isinstance(item, dict) else {"value": item}


def _json_body(resp: httpx.Response) -> Any:
    """Parse the JSON body, or return None when there is no body."""
    if resp.status_code == 204 or not resp.content:
        return None
    try:
        return resp.json()
    except ValueError as exc:
        raise ConnectorError("response is not valid JSON", resp.status_code) from exc


def _records(endpoint: str, resp: httpx.Response) -> list[dict[str, Any]]:
    """Normalise a successful response into a list of records."""
    shape = _SPECS[endpoint]["shape"]
    if shape == "status":
        return [{"isHoliday": resp.status_code == 200, "status": resp.status_code}]
    body = _json_body(resp)
    if isinstance(body, dict) and set(body) == {"data"}:
        body = body["data"]  # unwrap a {"data": ...} envelope
    if body is None:
        return []
    if isinstance(body, list):
        return [_as_record(item) for item in body]
    if isinstance(body, dict):
        return [body]
    return [{"value": body}]


def _problem_detail(resp: httpx.Response) -> str:
    """Extract a short human-readable message from a problem-details body."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200] or resp.reason_phrase
    if isinstance(body, dict):
        parts = [str(body[k]) for k in ("title", "detail") if body.get(k)]
        if parts:
            return "; ".join(parts)
    return resp.text[:200] or resp.reason_phrase


def _error_for(resp: httpx.Response) -> ConnectorError:
    """Map an HTTP error response onto the connector's exception types."""
    status = resp.status_code
    message = f"HTTP {status}: {_problem_detail(resp)}"
    if status == 404:
        return NotFoundError(message, status)
    if status in (401, 403):
        return AuthError(message, status)
    if status == 429:
        return RateLimitError(message, status)
    return ConnectorError(message, status)


def _parse_retry_after(value: str, fallback: float) -> float:
    """Convert a Retry-After header (seconds or HTTP date) into seconds."""
    try:
        return float(value)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return fallback
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return (when - dt.datetime.now(dt.timezone.utc)).total_seconds()


class Connector:
    """Client for the Nager.Date Community API.

    Credentials are accepted for interface compatibility only; the API
    requires none.
    """

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ) -> None:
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

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield records one HTTP page at a time. The API has no paging, so at most one page."""
        if max_pages is not None and max_pages < 1:
            return
        resp = self._call(endpoint, params)
        records = _records(endpoint, resp)
        if records:
            yield records

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield individual records, stopping after `limit` if given."""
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
        """Return a single record. Raises NotFoundError if the response holds none."""
        records = _records(endpoint, self._call(endpoint, params))
        if not records:
            raise NotFoundError(f"{endpoint}: no record returned", 404)
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Not supported: the API exposes no write endpoints."""
        raise ConnectorError("the Nager.Date API has no write endpoints")

    def _call(self, endpoint: str, params: dict | None) -> httpx.Response:
        """Build the request for an endpoint and send it."""
        if endpoint not in ENDPOINTS:
            raise ConnectorError(f"unknown endpoint: {endpoint}")
        method = ENDPOINTS[endpoint]["method"]
        url, query = self._url(endpoint, params)
        return self._send(method, url, query)

    def _url(self, endpoint: str, params: dict | None) -> tuple[str, dict[str, Any]]:
        """Fill path parameters and return the URL plus the remaining query params."""
        query = {k: v for k, v in (params or {}).items() if v is not None}
        url = ENDPOINTS[endpoint]["url"]
        if url.startswith(DEFAULT_BASE_URL):
            url = self._base + url[len(DEFAULT_BASE_URL):]
        ranges = _SPECS[endpoint].get("ranges", {})
        for name in _PLACEHOLDER.findall(ENDPOINTS[endpoint]["url"]):
            if name not in query:
                raise ConnectorError(f"missing path parameter: {name}")
            value = query.pop(name)
            if name in ranges:
                low, high = ranges[name]
                try:
                    number = int(value)
                except (TypeError, ValueError) as exc:
                    raise ConnectorError(f"{name} must be an integer") from exc
                if not low <= number <= high:
                    raise ConnectorError(f"{name} must be between {low} and {high}")
            url = url.replace("{" + name + "}", quote(str(value), safe=""))
        return url, query

    def _send(self, method: str, url: str, query: dict[str, Any]) -> httpx.Response:
        """Send a request, retrying 429, 5xx and transport errors with backoff."""
        attempt = 0
        while True:
            try:
                resp = self._client.request(method, url, params=query or None)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"transport error: {exc}") from exc
                self._pause(attempt, None)
            else:
                if resp.status_code < 400:
                    return resp
                retryable = resp.status_code == 429 or resp.status_code >= 500
                if not retryable or attempt >= self._max_retries:
                    raise _error_for(resp)
                self._pause(attempt, resp.headers.get("Retry-After"))
            attempt += 1

    @staticmethod
    def _pause(attempt: int, retry_after: str | None) -> None:
        """Sleep before a retry, honouring Retry-After and capping the wait."""
        delay = BASE_BACKOFF * (2**attempt)
        if retry_after:
            delay = _parse_retry_after(retry_after, delay)
        time.sleep(min(MAX_BACKOFF, max(0.0, delay)))
