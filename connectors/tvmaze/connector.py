"""TVmaze connector for the public, unauthenticated API at api.tvmaze.com."""

from __future__ import annotations

import email.utils
import logging
import re
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.tvmaze.com"
USER_AGENT = "docs2connector-tvmaze/1.0 (+https://www.tvmaze.com/api)"
FIRST_PAGE = 0
BASE_BACKOFF = 0.5
MAX_BACKOFF = 30.0

_PATH_PARAM = re.compile(r"\{(\w+)\}")

# (endpoint id, operation, path relative to the base URL)
_ENDPOINT_TABLE: list[tuple[str, str, str]] = [
    ("shows_index", "list", "/shows"),
    ("show_get", "get", "/shows/{id}"),
    ("show_episodes", "list", "/shows/{id}/episodes"),
    ("show_seasons", "list", "/shows/{id}/seasons"),
    ("season_episodes", "list", "/seasons/{id}/episodes"),
    ("show_episode_by_number", "get", "/shows/{id}/episodebynumber"),
    ("show_episodes_by_date", "list", "/shows/{id}/episodesbydate"),
    ("show_cast", "list", "/shows/{id}/cast"),
    ("show_crew", "list", "/shows/{id}/crew"),
    ("show_akas", "list", "/shows/{id}/akas"),
    ("show_images", "list", "/shows/{id}/images"),
    ("show_alternatelists", "list", "/shows/{id}/alternatelists"),
    ("alternatelist_get", "get", "/alternatelists/{id}"),
    ("alternatelist_episodes", "list", "/alternatelists/{id}/alternateepisodes"),
    ("episode_get", "get", "/episodes/{id}"),
    ("episode_guestcast", "list", "/episodes/{id}/guestcast"),
    ("episode_guestcrew", "list", "/episodes/{id}/guestcrew"),
    ("person_get", "get", "/people/{id}"),
    ("people_index", "list", "/people"),
    ("person_castcredits", "list", "/people/{id}/castcredits"),
    ("person_crewcredits", "list", "/people/{id}/crewcredits"),
    ("person_guestcastcredits", "list", "/people/{id}/guestcastcredits"),
    ("search_shows", "search", "/search/shows"),
    ("singlesearch_shows", "search", "/singlesearch/shows"),
    ("lookup_shows", "get", "/lookup/shows"),
    ("search_people", "search", "/search/people"),
    ("schedule", "list", "/schedule"),
    ("schedule_web", "list", "/schedule/web"),
    ("schedule_full", "list", "/schedule/full"),
    ("updates_shows", "list", "/updates/shows"),
    ("updates_people", "list", "/updates/people"),
]

ENDPOINTS: dict[str, dict[str, str]] = {
    endpoint_id: {
        "method": "GET",
        "url": DEFAULT_BASE_URL + path,
        "operation": operation,
    }
    for endpoint_id, operation, path in _ENDPOINT_TABLE
}

# Endpoints paged with the `page` parameter (page 0 is the first page).
_PAGED = frozenset({"shows_index", "people_index"})
# Endpoints whose response is an object keyed by id/date rather than an array.
_OBJECT_MAP = frozenset({"updates_shows", "updates_people"})


class ConnectorError(Exception):
    """Base error for TVmaze connector failures."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The API rejected or required missing credentials."""


class RateLimitError(ConnectorError):
    """The API kept rate limiting after all retries."""


def _unwrap(item: Any) -> Any:
    """Remove a single `{"data": {...}}` envelope."""
    if isinstance(item, dict) and list(item) == ["data"] and isinstance(item["data"], dict):
        return item["data"]
    return item


def _records(body: Any, endpoint: str) -> list[dict[str, Any]]:
    """Normalise a response body into a list of record dicts."""
    if endpoint in _OBJECT_MAP and isinstance(body, dict):
        return [{"key": k, "value": v} for k, v in body.items()]
    items = body if isinstance(body, list) else [body]
    records: list[dict[str, Any]] = []
    for item in items:
        if item is None:
            continue
        item = _unwrap(item)
        records.append(item if isinstance(item, dict) else {"value": item})
    return records


def _parse_retry_after(value: str, default: float) -> float:
    """Parse a Retry-After header given as seconds or as an HTTP date."""
    try:
        return float(value)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return default
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (when - datetime.now(timezone.utc)).total_seconds()


def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
    """Seconds to wait before the next attempt, capped at MAX_BACKOFF."""
    delay = BASE_BACKOFF * 2**attempt
    header = response.headers.get("Retry-After") if response is not None else None
    if header:
        delay = _parse_retry_after(header, delay)
    return min(max(delay, 0.0), MAX_BACKOFF)


class Connector:
    """Client for the TVmaze public API. No credentials are required."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ) -> None:
        # The public API needs no credentials; the mapping is accepted for interface compatibility.
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.max_retries = max_retries
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            limits=httpx.Limits(max_keepalive_connections=1),
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> Connector:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _build_url(self, endpoint: str, query: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Fill path parameters from `query` and return the URL and remaining query."""
        if endpoint not in ENDPOINTS:
            raise ConnectorError(f"unknown endpoint {endpoint!r}")
        remaining = dict(query)

        def fill(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in remaining:
                raise ConnectorError(f"{endpoint}: missing path parameter {name!r}")
            return quote(str(remaining.pop(name)), safe="")

        url = _PATH_PARAM.sub(fill, ENDPOINTS[endpoint]["url"])
        if url.startswith(DEFAULT_BASE_URL):
            url = self.base_url + url[len(DEFAULT_BASE_URL):]
        return url, remaining

    def _get_json(self, endpoint: str, query: dict[str, Any]) -> Any:
        """Perform a GET with retries and return the decoded JSON body."""
        url, remaining = self._build_url(endpoint, query)
        params = {k: v for k, v in remaining.items() if v is not None} or None
        attempt = 0
        while True:
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if attempt >= self.max_retries:
                    raise ConnectorError(f"{endpoint}: transport error: {exc}") from exc
                delay = _retry_delay(None, attempt)
            else:
                status = response.status_code
                if status < 400:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise ConnectorError(f"{endpoint}: invalid JSON body", status) from exc
                if status == 404:
                    raise NotFoundError(f"{endpoint}: not found", status)
                if status in (401, 403):
                    raise AuthError(f"{endpoint}: HTTP {status}", status)
                if status != 429 and status < 500:
                    raise ConnectorError(f"{endpoint}: HTTP {status}", status)
                if attempt >= self.max_retries:
                    if status == 429:
                        raise RateLimitError(f"{endpoint}: still rate limited", status)
                    raise ConnectorError(f"{endpoint}: HTTP {status} after retries", status)
                delay = _retry_delay(response, attempt)
            logger.debug("retrying %s (attempt %d) in %.2fs", endpoint, attempt + 1, delay)
            time.sleep(delay)
            attempt += 1

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield one list of records per HTTP page, fetching each page lazily.

        For paged endpoints, a 404 past the last page or an empty page ends the
        stream. Short pages do not end it, because deletions can leave pages
        with fewer than the usual number of items.
        """
        paged = endpoint in _PAGED
        query = dict(params or {})
        if paged:
            query["page"] = int(query.get("page", FIRST_PAGE))
        pages = 0
        while max_pages is None or pages < max_pages:
            try:
                body = self._get_json(endpoint, query)
            except NotFoundError:
                if paged:
                    return
                raise
            records = _records(body, endpoint)
            if not records:
                return
            yield records
            pages += 1
            if not paged:
                return
            query["page"] += 1

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict[str, Any]]:
        """Yield records across all pages, stopping after `limit` records."""
        if limit is not None and limit <= 0:
            return
        taken = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                yield record
                taken += 1
                if limit is not None and taken >= limit:
                    return

    def get(self, endpoint: str, params: dict | None = None) -> dict[str, Any]:
        """Return a single record; raise NotFoundError if the response holds none."""
        records = _records(self._get_json(endpoint, params or {}), endpoint)
        if not records:
            raise NotFoundError(f"{endpoint}: no record returned", 404)
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict[str, Any]:
        """TVmaze exposes no write endpoints, so this always raises."""
        raise ConnectorError(f"{endpoint}: TVmaze exposes no write endpoints")
