"""Connector for the Open Library Search API (https://openlibrary.org).

The search API documents no authentication, so ``credentials`` is accepted
for interface compatibility and otherwise ignored.
"""

from __future__ import annotations

import email.utils
import logging
import re
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

import httpx

log = logging.getLogger(__name__)

DEFAULT_BASE = "https://openlibrary.org"
USER_AGENT = "docs2connector-openlibrary/1.0 (+https://openlibrary.org/dev/docs/api/search)"
DEFAULT_LIMIT = 100
MAX_BACKOFF = 30.0
RETRY_STATUS = {429, 500, 502, 503, 504}


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """Access was denied."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


ENDPOINTS: dict[str, dict] = {
    "search_works": {
        "method": "GET",
        "url": f"{DEFAULT_BASE}/search.json",
        "operation": "list",
    },
    "search_authors": {
        "method": "GET",
        "url": f"{DEFAULT_BASE}/search/authors.json",
        "operation": "list",
    },
}

# Per-endpoint behaviour: where the records live and whether the endpoint pages.
# The authors endpoint's pagination is undocumented, so it yields a single page.
_CONFIG: dict[str, dict[str, Any]] = {
    "search_works": {"records": "docs", "paginated": True},
    "search_authors": {"records": "docs", "paginated": False},
}


def _endpoint(endpoint: str) -> dict:
    """Return the ENDPOINTS entry or raise ConnectorError for unknown ids."""
    if endpoint not in ENDPOINTS:
        raise ConnectorError(f"unknown endpoint {endpoint!r}")
    return ENDPOINTS[endpoint]


def _parse_retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header given as seconds or as an HTTP date."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class Connector:
    """Read-only client for the Open Library Search API."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ) -> None:
        self._base = (base_url or DEFAULT_BASE).rstrip("/")
        self._max_retries = max_retries
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> Connector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ----------------------------------------------------------------- public

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Lazily yield one list of normalised records per HTTP page."""
        cfg = _CONFIG[endpoint] if endpoint in _CONFIG else _endpoint(endpoint) and {}
        url, query = self._resolve(endpoint, params)

        if not cfg.get("paginated"):
            records = self._extract(endpoint, self._request(url, query))
            if records:
                yield records
            return

        size = int(query.get("limit", DEFAULT_LIMIT))
        query["limit"] = size
        offset_mode = "offset" in query
        if offset_mode:
            cursor = int(query.pop("offset"))
            query.pop("page", None)
            position = cursor
        else:
            cursor = int(query.pop("page", 1))
            position = (cursor - 1) * size

        pages = 0
        previous: list[dict] | None = None
        while max_pages is None or pages < max_pages:
            query["offset" if offset_mode else "page"] = cursor
            body = self._request(url, query)
            records = self._extract(endpoint, body)
            # Stop on empty data or a server that ignores paging (same page again).
            if not records or records == previous:
                return
            yield records
            pages += 1
            previous = records
            position += len(records)

            total = self._total(body)
            if len(records) < size or (total is not None and position >= total):
                return
            cursor = position if offset_mode else cursor + 1

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return one resource, unwrapped from any envelope."""
        url, query = self._resolve(endpoint, params)
        body = self._request(url, query)
        records = self._extract(endpoint, body)
        if records is not None:
            if not records:
                raise NotFoundError("no record matched the request", 404)
            if len(records) > 1:
                raise ConnectorError(
                    f"{endpoint} returned {len(records)} records; expected one"
                )
            return records[0]
        if isinstance(body, dict):
            data = body.get("data")
            return data if isinstance(data, dict) else body
        raise ConnectorError("unexpected response shape")

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Write endpoints do not exist for this API."""
        raise ConnectorError(
            f"{endpoint!r}: the Open Library Search API has no write endpoints"
        )

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Flatten list_pages and stop after ``limit`` records."""
        if limit is not None and limit <= 0:
            return
        count = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                yield record
                count += 1
                if limit is not None and count >= limit:
                    return

    # ---------------------------------------------------------------- helpers

    def _resolve(self, endpoint: str, params: dict | None) -> tuple[str, dict]:
        """Build the URL (filling path parameters) and the query dict."""
        url = _endpoint(endpoint)["url"]
        if self._base != DEFAULT_BASE:
            url = self._base + url[len(DEFAULT_BASE):]
        query = dict(params or {})
        for name in re.findall(r"\{(\w+)\}", url):
            if name not in query:
                raise ConnectorError(f"missing path parameter {name!r}")
            url = url.replace("{" + name + "}", str(query.pop(name)))
        return url, query

    def _request(self, url: str, params: dict | None) -> Any:
        """GET with retries on 429, 5xx and transport errors."""
        attempt = 0
        while True:
            try:
                resp = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"transport error: {exc}") from exc
                self._backoff(attempt, None)
                attempt += 1
                continue
            if resp.status_code in RETRY_STATUS and attempt < self._max_retries:
                self._backoff(attempt, resp.headers.get("Retry-After"))
                attempt += 1
                continue
            return self._check(resp)

    @staticmethod
    def _backoff(attempt: int, retry_after: str | None) -> None:
        """Sleep for Retry-After if given, otherwise exponential backoff."""
        delay = _parse_retry_after(retry_after)
        if delay is None:
            delay = 0.5 * (2**attempt)
        delay = min(delay, MAX_BACKOFF)
        log.debug("retrying after %.2fs (attempt %d)", delay, attempt + 1)
        time.sleep(delay)

    @staticmethod
    def _check(resp: httpx.Response) -> Any:
        """Return the decoded JSON body or raise the matching error."""
        status = resp.status_code
        if status < 400:
            try:
                return resp.json()
            except ValueError as exc:
                raise ConnectorError("response is not valid JSON", status) from exc
        if status == 404:
            raise NotFoundError("not found", status)
        if status in (401, 403):
            raise AuthError(f"access denied (HTTP {status})", status)
        if status == 429:
            raise RateLimitError("rate limited; retries exhausted", status)
        raise ConnectorError(f"HTTP {status}", status)

    @staticmethod
    def _extract(endpoint: str, body: Any) -> list[dict] | None:
        """Pull normalised records out of a response, or None if no collection."""
        if isinstance(body, list):
            container: Any = body
        elif isinstance(body, dict):
            path = _CONFIG.get(endpoint, {}).get("records", "docs")
            if path in body:
                container = body[path]
            else:
                container = next(
                    (v for v in body.values() if isinstance(v, list)), None
                )
        else:
            return None

        if isinstance(container, dict):
            return [{"key": k, "value": v} for k, v in container.items()]
        if not isinstance(container, list):
            return None
        return [item if isinstance(item, dict) else {"value": item} for item in container]

    @staticmethod
    def _total(body: Any) -> int | None:
        """Read the total result count (num_found or numFound)."""
        if not isinstance(body, dict):
            return None
        for key in ("num_found", "numFound"):
            value = body.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
        return None
