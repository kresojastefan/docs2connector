"""GBIF Checklist Bank Species API connector (public API, no authentication)."""

from __future__ import annotations

import email.utils
import itertools
import logging
import re
import time
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.gbif.org"
USER_AGENT = "docs2connector-gbif/1.0 (+https://techdocs.gbif.org)"
DEFAULT_PAGE_SIZE = 100
BASE_BACKOFF = 0.5
MAX_BACKOFF = 30.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
PAGING_KEYS = frozenset({"offset", "limit", "endOfRecords", "count"})


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The request was rejected for missing or invalid credentials."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


@dataclass(frozen=True)
class _Route:
    method: str
    path: str
    operation: str
    records: str | None  # key holding the records in a paged envelope
    paged: bool  # True when the endpoint uses limit/offset paging


_ROUTES: dict[str, _Route] = {
    "species_list": _Route("GET", "/v1/species", "list", "results", True),
    "species_get": _Route("GET", "/v1/species/{usageKey}", "get", None, False),
    "species_children": _Route("GET", "/v1/species/{usageKey}/children", "list", "results", True),
    "species_children_all": _Route("GET", "/v1/species/{usageKey}/childrenAll", "list", None, False),
    "species_parents": _Route("GET", "/v1/species/{usageKey}/parents", "list", None, False),
    "species_synonyms": _Route("GET", "/v1/species/{usageKey}/synonyms", "list", "results", True),
    "species_combinations": _Route("GET", "/v1/species/{usageKey}/combinations", "list", None, False),
    "species_related": _Route("GET", "/v1/species/{usageKey}/related", "list", "results", True),
    "species_vernacular_names": _Route(
        "GET", "/v1/species/{usageKey}/vernacularNames", "list", "results", True
    ),
    "species_verbatim": _Route("GET", "/v1/species/{usageKey}/verbatim", "get", None, False),
    "species_type_specimens": _Route(
        "GET", "/v1/species/{usageKey}/typeSpecimens", "list", "results", True
    ),
    "species_parsed_name": _Route("GET", "/v1/species/{usageKey}/name", "get", None, False),
    "species_metrics": _Route("GET", "/v1/species/{usageKey}/metrics", "get", None, False),
    "species_media": _Route("GET", "/v1/species/{usageKey}/media", "list", "results", True),
    "species_distributions": _Route(
        "GET", "/v1/species/{usageKey}/distributions", "list", "results", True
    ),
    "species_descriptions": _Route(
        "GET", "/v1/species/{usageKey}/descriptions", "list", "results", True
    ),
    "species_references": _Route("GET", "/v1/species/{usageKey}/references", "list", "results", True),
    "species_identifiers": _Route("GET", "/v1/species/{usageKey}/identifier", "list", "results", True),
    "species_profiles": _Route(
        "GET", "/v1/species/{usageKey}/speciesProfiles", "list", "results", True
    ),
    "species_iucn_category": _Route(
        "GET", "/v1/species/{usageKey}/iucnRedListCategory", "get", None, False
    ),
    "species_root": _Route("GET", "/v1/species/root/{datasetKey}", "list", "results", True),
    "species_suggest": _Route("GET", "/v1/species/suggest", "search", None, False),
    "species_search": _Route("GET", "/v1/species/search", "search", "results", True),
    "match_v2": _Route("GET", "/v2/species/match", "search", None, False),
    "match_v2_batch": _Route("POST", "/v2/species/match", "search", None, False),
    "match_metadata": _Route("GET", "/v2/species/match/metadata", "get", None, False),
    "parser_name_get": _Route("GET", "/v1/parser/name", "search", None, False),
    "parser_name_post": _Route("POST", "/v1/parser/name", "search", None, False),
}

ENDPOINTS: dict[str, dict] = {
    eid: {"method": r.method, "url": DEFAULT_BASE_URL + r.path, "operation": r.operation}
    for eid, r in _ROUTES.items()
}


def _route(endpoint: str) -> _Route:
    """Return the route for an endpoint id or raise ConnectorError."""
    try:
        return _ROUTES[endpoint]
    except KeyError:
        raise ConnectorError(f"unknown endpoint {endpoint!r}") from None


def _parse_retry_after(value: str) -> float | None:
    """Parse a Retry-After header given as seconds or an HTTP date."""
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


def _backoff(attempt: int, retry_after: str | None, reason: str) -> None:
    """Sleep before a retry, honouring Retry-After and capping the wait."""
    delay = _parse_retry_after(retry_after) if retry_after else None
    if delay is None:
        delay = BASE_BACKOFF * 2**attempt
    delay = min(max(delay, 0.0), MAX_BACKOFF)
    log.warning("retrying after %s in %.1fs", reason, delay)
    time.sleep(delay)


def _records(payload: Any, records_key: str | None) -> list[dict]:
    """Extract and normalise the records from a response payload."""
    if isinstance(payload, dict):
        if records_key is not None:
            payload = payload.get(records_key) or []
        elif PAGING_KEYS.issuperset(payload):
            payload = []
        else:
            payload = [{"key": k, "value": v} for k, v in payload.items()]
    if isinstance(payload, dict):
        payload = [{"key": k, "value": v} for k, v in payload.items()]
    if not isinstance(payload, list):
        return []
    return [r if isinstance(r, dict) else {"value": r} for r in payload]


def _end_reached(payload: Any, next_offset: int) -> bool:
    """Return True when the paged envelope says no more data follows."""
    if not isinstance(payload, dict):
        return False
    if str(payload.get("endOfRecords")).lower() == "true":
        return True
    try:
        return next_offset >= int(payload.get("count"))
    except (TypeError, ValueError):
        return False


def _as_dict(payload: Any) -> dict:
    """Unwrap a single-key envelope such as {"data": {...}} and ensure a dict."""
    if isinstance(payload, dict):
        if len(payload) == 1:
            (value,) = payload.values()
            if isinstance(value, dict):
                return value
        return payload
    return {"value": payload}


class Connector:
    """Client for the GBIF Checklist Bank Species API."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        # The API is public and needs no auth; credentials are accepted for
        # interface compatibility and are never sent or logged.
        self._credentials = dict(credentials or {})
        self._base = (base_url or DEFAULT_BASE_URL).rstrip("/")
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

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        url: str,
        params: dict | None = None,
        *,
        body: Any = None,
        content: bytes | None = None,
        headers: dict | None = None,
    ) -> Any:
        """Perform a request with retries; return the decoded JSON body or None."""
        for attempt in itertools.count():
            try:
                resp = self._http.request(
                    method, url, params=params, json=body, content=content, headers=headers
                )
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"{method} {url} failed: {exc}") from exc
                _backoff(attempt, None, f"transport error on {method} {url}")
                continue

            status = resp.status_code
            if status < 400:
                if not resp.content:
                    return None
                try:
                    return resp.json()
                except ValueError as exc:
                    raise ConnectorError(f"invalid JSON from {url}", status) from exc
            if status in RETRY_STATUSES and attempt < self._max_retries:
                _backoff(attempt, resp.headers.get("Retry-After"), f"HTTP {status} from {url}")
                continue
            if status == 404:
                raise NotFoundError(f"{method} {url} returned 404 (not found)", status)
            if status in (401, 403):
                raise AuthError(f"{method} {url} rejected with HTTP {status}", status)
            if status == 429:
                raise RateLimitError(f"{method} {url} still rate limited", status)
            raise ConnectorError(f"HTTP {status} from {method} {url}", status)

    def _prepare(self, endpoint: str, params: dict | None) -> tuple[_Route, str, dict]:
        """Fill path parameters and return the route, URL and query parameters."""
        route = _route(endpoint)
        url = self._base + route.path
        query = {k: v for k, v in (params or {}).items() if v is not None}
        for name in re.findall(r"\{(\w+)\}", route.path):
            if name not in query:
                raise ConnectorError(f"{endpoint}: missing path parameter {name!r}")
            value = urllib.parse.quote(str(query.pop(name)), safe="")
            url = url.replace(f"{{{name}}}", value)
        return route, url, query

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Lazily yield one list of records per HTTP page."""
        route, url, query = self._prepare(endpoint, params)

        if not route.paged:
            items = _records(self._request("GET", url, query), route.records)
            if items:
                yield items
            return

        size = int(query.get("limit", DEFAULT_PAGE_SIZE))
        offset = int(query.get("offset", 0))
        pages = 0
        while max_pages is None or pages < max_pages:
            query.update(limit=size, offset=offset)
            payload = self._request("GET", url, query)
            items = _records(payload, route.records)
            pages += 1
            if not items:
                return
            yield items
            offset += len(items)
            if len(items) < size or _end_reached(payload, offset):
                return

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records across pages, stopping after `limit` records."""
        if limit is not None and limit <= 0:
            return
        params = dict(params or {})
        if limit is not None and _route(endpoint).paged:
            params.setdefault("limit", min(limit, DEFAULT_PAGE_SIZE))
        taken = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                yield record
                taken += 1
                if limit is not None and taken >= limit:
                    return

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return a single resource, unwrapping envelopes and one-record collections."""
        route, url, query = self._prepare(endpoint, params)
        payload = self._request("GET", url, query)
        if route.records is not None or isinstance(payload, list):
            items = _records(payload, route.records)
            if not items:
                raise NotFoundError(f"{endpoint}: no record found", 404)
            return items[0]
        if payload is None:
            raise NotFoundError(f"{endpoint}: empty response", 404)
        return _as_dict(payload)

    def create(self, endpoint: str, data: Any, params: dict | None = None) -> dict:
        """POST to a write endpoint. `data` is JSON, or a str sent as text/plain."""
        route, url, query = self._prepare(endpoint, params)
        if route.method != "POST":
            raise ConnectorError(f"{endpoint} is not a write endpoint")
        if isinstance(data, str):
            payload = self._request(
                "POST",
                url,
                query,
                content=data.encode("utf-8"),
                headers={"Content-Type": "text/plain; charset=utf-8"},
            )
        else:
            payload = self._request("POST", url, query, body=data)
        return _as_dict(payload)
