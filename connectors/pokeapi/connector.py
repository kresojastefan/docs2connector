"""Connector for the PokéAPI v2 (https://pokeapi.co/api/v2). No authentication is needed."""

from __future__ import annotations

import email.utils
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Iterator
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://pokeapi.co/api/v2"
USER_AGENT = "docs2connector-pokeapi/1.0 (+https://pokeapi.co)"
DEFAULT_PAGE_SIZE = 100
BACKOFF_START = 0.5
MAX_WAIT = 30.0
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class ConnectorError(Exception):
    """Base error for all connector failures."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The credential was rejected or is missing."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


def _endpoint(method: str, path: str, operation: str) -> dict:
    return {"method": method, "url": DEFAULT_BASE_URL + path, "operation": operation}


_RESOURCES = [
    "pokemon", "pokemon-species", "type", "ability", "move", "item", "generation",
    "region", "berry", "nature", "egg-group", "evolution-chain", "stat", "version",
    "location",
]

ENDPOINTS: dict[str, dict] = {}
for _res in _RESOURCES:
    _name = _res.replace("-", "_")
    ENDPOINTS[f"list_{_name}"] = _endpoint("GET", f"/{_res}/", "list")
    ENDPOINTS[f"get_{_name}"] = _endpoint("GET", f"/{_res}/{{id}}/", "get")
ENDPOINTS["get_pokemon_encounters"] = _endpoint("GET", "/pokemon/{pokemon_id}/encounters", "get")
ENDPOINTS["get_meta"] = _endpoint("GET", "/meta/", "get")


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _retry_after(resp: httpx.Response) -> float | None:
    """Parse a Retry-After header given as seconds or as an HTTP date."""
    value = resp.headers.get("Retry-After")
    if not value:
        return None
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


def _normalise(items: list) -> list[dict]:
    """Wrap plain values as {"value": x}; JSON objects pass through unchanged."""
    return [item if isinstance(item, dict) else {"value": item} for item in items]


class Connector:
    """Client for PokéAPI. The API is public, so `credentials` is accepted but unused."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        self._base = (base_url or DEFAULT_BASE_URL).rstrip("/")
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

    # ----- public API -----

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Lazily yield one list of records per HTTP page, following `next` links."""
        spec = self._spec(endpoint)
        url, query = self._build(spec, params)
        paged = spec["operation"] == "list"
        if paged:
            query.setdefault("limit", DEFAULT_PAGE_SIZE)
        page_size = _as_int(query.get("limit")) if paged else None
        seen: set[str] = set()
        pages = 0
        while True:
            body = self._request(url, query or None)
            pages += 1
            records = self._records(spec, body)
            if records is None:
                records = [] if paged else [body]
            page = _normalise(records)
            if page:
                yield page
            if not paged or not page:
                return
            nxt = body.get("next") if isinstance(body, dict) else None
            if not nxt or (max_pages is not None and pages >= max_pages):
                return
            if page_size is not None and len(page) < page_size:
                return
            url = self._rebase(nxt)
            if url in seen:
                return
            seen.add(url)
            query = {}  # the next link already carries its query string

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records across all pages, stopping after `limit` records."""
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
        """Fetch a single resource, unwrapping `data` envelopes and one-item collections."""
        spec = self._spec(endpoint)
        url, query = self._build(spec, params)
        body = self._request(url, query or None)
        if isinstance(body, dict) and set(body) == {"data"} and isinstance(body["data"], dict):
            body = body["data"]
        records = self._records(spec, body)
        if records is None:
            if not isinstance(body, dict):
                raise ConnectorError(f"{endpoint}: unexpected response shape")
            return body
        if not records:
            raise NotFoundError(f"{endpoint}: no record found", 404)
        if len(records) > 1:
            raise ConnectorError(f"{endpoint}: expected one record, got {len(records)}")
        return _normalise(records)[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """PokéAPI is read-only, so this always raises."""
        raise ConnectorError("PokéAPI has no write endpoints; create is not supported")

    # ----- helpers -----

    def _spec(self, endpoint: str) -> dict:
        try:
            return ENDPOINTS[endpoint]
        except KeyError:
            raise ConnectorError(f"unknown endpoint {endpoint!r}") from None

    def _rebase(self, url: str) -> str:
        """Point default-host URLs at the configured base URL."""
        if url.startswith(DEFAULT_BASE_URL):
            return self._base + url[len(DEFAULT_BASE_URL):]
        return url

    def _build(self, spec: dict, params: dict | None) -> tuple[str, dict]:
        """Fill path placeholders and split the remaining params into the query string."""
        params = dict(params or {})
        names = _PLACEHOLDER.findall(spec["url"])
        missing = [n for n in names if params.get(n) is None]
        if missing:
            raise ConnectorError(f"missing path parameter(s): {', '.join(missing)}")
        url = _PLACEHOLDER.sub(
            lambda m: quote(str(params[m.group(1)]), safe=""),
            self._rebase(spec["url"]),
        )
        query = {k: v for k, v in params.items() if k not in names and v is not None}
        return url, query

    def _records(self, spec: dict, body: Any) -> list | None:
        """Return the record list of a collection response, or None for a single object."""
        if isinstance(body, list):
            return body
        if spec["operation"] == "list" and isinstance(body, dict) and isinstance(body.get("results"), list):
            return body["results"]
        return None

    def _request(self, url: str, params: dict | None = None) -> Any:
        """GET with retries on 429, 5xx and transport errors. Returns parsed JSON."""
        for attempt in range(self._max_retries + 1):
            last = attempt == self._max_retries
            try:
                resp = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if last:
                    raise ConnectorError(f"transport error: {exc}") from exc
                self._sleep(attempt, None)
                continue
            status = resp.status_code
            if status == 429 or status >= 500:
                if last:
                    if status == 429:
                        raise RateLimitError("rate limited (HTTP 429)", status)
                    raise ConnectorError(f"server error (HTTP {status})", status)
                self._sleep(attempt, _retry_after(resp))
                continue
            if status in (401, 403):
                raise AuthError(f"access denied (HTTP {status})", status)
            if status == 404:
                raise NotFoundError("resource not found (HTTP 404)", 404)
            if status >= 400:
                raise ConnectorError(f"HTTP {status} from {url}", status)
            try:
                return resp.json()
            except ValueError as exc:
                raise ConnectorError("response body is not valid JSON", status) from exc
        raise ConnectorError("retries exhausted")

    def _sleep(self, attempt: int, retry_after: float | None) -> None:
        delay = retry_after if retry_after is not None else BACKOFF_START * (2 ** attempt)
        delay = min(delay, MAX_WAIT)
        log.warning("retrying PokéAPI request in %.2fs (attempt %d)", delay, attempt + 1)
        time.sleep(delay)
