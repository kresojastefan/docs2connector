"""Connector for the Open Brewery DB v1 API (public, no authentication)."""

from __future__ import annotations

import email.utils
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Iterator
from urllib.parse import quote

import httpx

__all__ = [
    "AuthError",
    "Connector",
    "ConnectorError",
    "ENDPOINTS",
    "NotFoundError",
    "RateLimitError",
]

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openbrewerydb.org/v1"
USER_AGENT = "docs2connector-openbrewerydb/1.0 (+https://www.openbrewerydb.org)"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_BACKOFF = 30.0
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

ENDPOINTS: dict[str, dict] = {
    "get_brewery": {
        "method": "GET",
        "url": "https://api.openbrewerydb.org/v1/breweries/{obdb-id}",
        "operation": "get",
    },
    "list_breweries": {
        "method": "GET",
        "url": "https://api.openbrewerydb.org/v1/breweries",
        "operation": "list",
    },
    "random_brewery": {
        "method": "GET",
        "url": "https://api.openbrewerydb.org/v1/breweries/random",
        "operation": "get",
    },
    "search_breweries": {
        "method": "GET",
        "url": "https://api.openbrewerydb.org/v1/breweries/search",
        "operation": "search",
    },
    "brewery_meta": {
        "method": "GET",
        "url": "https://api.openbrewerydb.org/v1/breweries/meta",
        "operation": "get",
    },
}

# Endpoints whose responses are paged with page/per_page. brewery_meta returns a
# single count object, so it is treated as non-paged even though it accepts the
# same filter and paging parameters.
PAGED_ENDPOINTS = {"list_breweries", "search_breweries"}


class ConnectorError(Exception):
    """Base error for all connector failures."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The request was rejected as unauthenticated or unauthorised."""


class RateLimitError(ConnectorError):
    """The API still returned 429 after all retries."""


def _unwrap(payload: Any) -> Any:
    """Strip a single-key {"data": ...} envelope."""
    if isinstance(payload, dict) and len(payload) == 1:
        (value,) = payload.values()
        if "data" in payload and isinstance(value, (dict, list)):
            return value
    return payload


def _records(payload: Any, paged: bool) -> list[dict]:
    """Normalise a response payload into a list of record dicts."""
    payload = _unwrap(payload)
    if payload is None:
        return []
    if isinstance(payload, dict):
        if paged:
            # Object map keyed by id/code/date.
            return [{"key": k, "value": v} for k, v in payload.items()]
        return [payload]
    items = payload if isinstance(payload, list) else [payload]
    return [x if isinstance(x, dict) else {"value": x} for x in items]


class Connector:
    """Client for the Open Brewery DB API."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        """Create a client.

        `credentials` is accepted for interface compatibility; the API needs none.
        """
        self._credentials = dict(credentials or {})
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

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ----------------------------------------------------------------- public

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield one list of records per HTTP page, lazily."""
        url, query = self._prepare(endpoint, params)
        if endpoint not in PAGED_ENDPOINTS:
            records = _records(self._fetch(url, query), paged=False)
            if records:
                yield records
            return

        query.setdefault("page", 1)
        query.setdefault("per_page", DEFAULT_PAGE_SIZE)
        page = int(query["page"])
        expected = min(int(query["per_page"]), MAX_PAGE_SIZE)
        pages = 0
        last_signature: str | None = None

        while max_pages is None or pages < max_pages:
            query["page"] = page
            records = _records(self._fetch(url, dict(query)), paged=True)
            if not records:
                return
            # Guard against a server that keeps returning the same page.
            signature = repr(records[0])
            if signature == last_signature:
                return
            last_signature = signature
            yield records
            pages += 1
            if len(records) < expected:
                return
            page += 1

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records across pages, stopping after `limit` records."""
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
        """Return a single record; raise NotFoundError if none is returned."""
        url, query = self._prepare(endpoint, params)
        records = _records(self._fetch(url, query), paged=False)
        if not records:
            raise NotFoundError(f"{endpoint}: no record found", status=404)
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """POST to a write endpoint. This API defines none, so this always fails."""
        spec = self._spec(endpoint)
        if spec["method"] != "POST":
            raise ConnectorError(
                f"{endpoint} is not a write endpoint; the API has none"
            )
        url, query = self._prepare(endpoint, params)
        response = self._request("POST", url, params=query or None, json=data)
        records = _records(self._json(response), paged=False)
        return records[0] if records else {}

    # ---------------------------------------------------------------- helpers

    def _spec(self, endpoint: str) -> dict:
        if endpoint not in ENDPOINTS:
            raise ConnectorError(f"unknown endpoint {endpoint!r}")
        return ENDPOINTS[endpoint]

    def _prepare(self, endpoint: str, params: dict | None) -> tuple[str, dict]:
        """Fill path parameters and return (url, query_params)."""
        url = self._spec(endpoint)["url"]
        if self._base != DEFAULT_BASE_URL and url.startswith(DEFAULT_BASE_URL):
            url = self._base + url[len(DEFAULT_BASE_URL):]
        query = {k: v for k, v in (params or {}).items() if v is not None}
        for name in re.findall(r"\{([^{}]+)\}", url):
            if name not in query:
                raise ConnectorError(f"{endpoint}: missing path parameter {name!r}")
            value = quote(str(query.pop(name)), safe="")
            url = url.replace("{" + name + "}", value)
        return url, query

    def _fetch(self, url: str, query: dict) -> Any:
        return self._json(self._request("GET", url, params=query or None))

    def _json(self, response: httpx.Response) -> Any:
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ConnectorError(
                "response body was not valid JSON", status=response.status_code
            ) from exc

    def _request(
        self,
        method: str,
        url: str,
        params: dict | None = None,
        json: Any = None,
    ) -> httpx.Response:
        """Send a request, retrying 429, 5xx and transport failures."""
        attempt = 0
        while True:
            try:
                response = self._client.request(method, url, params=params, json=json)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"transport error: {exc}") from exc
                log.debug("transport error on attempt %d: %s", attempt + 1, exc)
                self._backoff(attempt, None)
                attempt += 1
                continue

            status = response.status_code
            if status in (401, 403):
                raise AuthError(f"request rejected with HTTP {status}", status=status)
            if status == 404:
                raise NotFoundError("resource not found", status=404)
            if status in RETRYABLE_STATUS:
                if attempt >= self._max_retries:
                    if status == 429:
                        raise RateLimitError("rate limited after retries", status=429)
                    raise ConnectorError(
                        f"server error HTTP {status} after retries", status=status
                    )
                log.debug("retryable HTTP %d on attempt %d", status, attempt + 1)
                self._backoff(attempt, response.headers.get("Retry-After"))
                attempt += 1
                continue
            if status >= 400:
                raise ConnectorError(f"HTTP {status}", status=status)
            return response

    @staticmethod
    def _backoff(attempt: int, retry_after: str | None) -> None:
        """Sleep per Retry-After (seconds or HTTP date) or exponential backoff."""
        delay: float | None = None
        if retry_after:
            try:
                delay = float(retry_after)
            except ValueError:
                try:
                    when = email.utils.parsedate_to_datetime(retry_after)
                    delay = (when - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError):
                    delay = None
        if delay is None:
            delay = 0.5 * (2 ** attempt)
        time.sleep(min(max(delay, 0.0), MAX_BACKOFF))
