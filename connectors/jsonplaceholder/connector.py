"""Connector for JSONPlaceholder, a free fake REST API that needs no credentials."""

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

DEFAULT_BASE_URL = "https://jsonplaceholder.typicode.com"
USER_AGENT = "docs2connector-jsonplaceholder/1.0 (+https://jsonplaceholder.typicode.com)"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_START = 0.5
MAX_WAIT = 30.0

logger = logging.getLogger(__name__)


class ConnectorError(Exception):
    """Base error for all connector failures."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """The request was rejected as unauthenticated or unauthorised."""


class RateLimitError(ConnectorError):
    """The API still rate limited the request after all retries."""


def _ep(method: str, path: str, operation: str) -> dict[str, str]:
    return {"method": method, "url": DEFAULT_BASE_URL + path, "operation": operation}


ENDPOINTS: dict[str, dict] = {
    "list_posts": _ep("GET", "/posts", "list"),
    "get_post": _ep("GET", "/posts/{id}", "get"),
    "list_post_comments": _ep("GET", "/posts/{id}/comments", "list"),
    "list_comments": _ep("GET", "/comments", "list"),
    "get_comment": _ep("GET", "/comments/{id}", "get"),
    "list_albums": _ep("GET", "/albums", "list"),
    "get_album": _ep("GET", "/albums/{id}", "get"),
    "list_album_photos": _ep("GET", "/albums/{id}/photos", "list"),
    "list_photos": _ep("GET", "/photos", "list"),
    "get_photo": _ep("GET", "/photos/{id}", "get"),
    "list_todos": _ep("GET", "/todos", "list"),
    "get_todo": _ep("GET", "/todos/{id}", "get"),
    "list_users": _ep("GET", "/users", "list"),
    "get_user": _ep("GET", "/users/{id}", "get"),
    "list_user_posts": _ep("GET", "/users/{id}/posts", "list"),
    "list_user_albums": _ep("GET", "/users/{id}/albums", "list"),
    "list_user_todos": _ep("GET", "/users/{id}/todos", "list"),
    "create_post": _ep("POST", "/posts", "create"),
    "update_post": _ep("PUT", "/posts/{id}", "update"),
    "patch_post": _ep("PATCH", "/posts/{id}", "update"),
    "delete_post": _ep("DELETE", "/posts/{id}", "delete"),
}


def _unwrap(payload: Any) -> Any:
    """Return the inner value of a single-key `{"data": ...}` envelope."""
    if (
        isinstance(payload, dict)
        and set(payload) == {"data"}
        and isinstance(payload["data"], (dict, list))
    ):
        return payload["data"]
    return payload


def _as_record(item: Any) -> dict:
    """Wrap plain values as `{"value": x}`; objects are returned unchanged."""
    return item if isinstance(item, dict) else {"value": item}


def _records(payload: Any) -> list[dict]:
    """Normalise a collection response into a list of records."""
    payload = _unwrap(payload)
    if isinstance(payload, list):
        return [_as_record(item) for item in payload]
    if isinstance(payload, dict):
        return [{"key": key, "value": value} for key, value in payload.items()]
    return [{"value": payload}]


def _retry_after(resp: httpx.Response) -> float | None:
    """Parse Retry-After (seconds or HTTP date) into a capped delay."""
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    return min(MAX_WAIT, max(0.0, seconds))


def _backoff(attempt: int) -> float:
    """Exponential backoff delay for the given zero-based attempt."""
    return min(MAX_WAIT, BACKOFF_START * (2**attempt))


class Connector:
    """Client for the JSONPlaceholder API. No credentials are required."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ) -> None:
        # The API is public; credentials are accepted only for interface compatibility.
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
        """Yield the collection as pages. JSONPlaceholder has no pagination, so one request is one page."""
        spec = self._spec(endpoint, "GET")
        if max_pages is not None and max_pages < 1:
            return
        records = _records(self._call(spec, params))
        if records:
            yield records

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records across pages, stopping after `limit` records if given."""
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
        """Return a single record, unwrapped from any envelope."""
        spec = self._spec(endpoint, "GET")
        payload = _unwrap(self._call(spec, params))
        if payload is None or payload == []:
            raise NotFoundError("no record found", 404)
        if isinstance(payload, dict):
            return payload
        if isinstance(payload, list):
            if len(payload) > 1:
                raise ConnectorError(f"{endpoint} returned {len(payload)} records, expected one")
            return _as_record(payload[0])
        return {"value": payload}

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """POST `data` to a write endpoint and return the created resource."""
        spec = self._spec(endpoint, "POST")
        payload = _unwrap(self._call(spec, params, method="POST", body=dict(data)))
        return _as_record(payload)

    def _spec(self, endpoint: str, method: str) -> dict:
        """Look up an endpoint and check that it uses the expected HTTP method."""
        spec = ENDPOINTS.get(endpoint)
        if spec is None:
            raise ConnectorError(f"unknown endpoint {endpoint!r}")
        if spec["method"] != method:
            raise ConnectorError(f"{endpoint} is not a {method} endpoint")
        return spec

    def _build(self, spec: dict, params: dict | None) -> tuple[str, dict]:
        """Fill path parameters and return the URL with the remaining query parameters."""
        query = {k: v for k, v in (params or {}).items() if v is not None}
        url = spec["url"].replace(DEFAULT_BASE_URL, self._base, 1)
        for name in dict.fromkeys(re.findall(r"\{(\w+)\}", url)):
            if name not in query:
                raise ConnectorError(f"missing path parameter {name!r}")
            value = urllib.parse.quote(str(query.pop(name)), safe="")
            url = url.replace("{" + name + "}", value)
        return url, query

    def _call(
        self,
        spec: dict,
        params: dict | None,
        method: str = "GET",
        body: dict | None = None,
    ) -> Any:
        """Send one request and return its decoded JSON payload."""
        url, query = self._build(spec, params)
        resp = self._send(method, url, query, body)
        self._check(resp)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise ConnectorError("response is not valid JSON", resp.status_code) from exc

    def _send(
        self, method: str, url: str, query: dict, body: dict | None
    ) -> httpx.Response:
        """Send a request, retrying on transport errors and retryable statuses."""
        attempt = 0
        while True:
            try:
                resp = self._client.request(method, url, params=query, json=body)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"network error: {exc}") from exc
                delay = _backoff(attempt)
            else:
                if resp.status_code not in RETRY_STATUSES or attempt >= self._max_retries:
                    return resp
                delay = _retry_after(resp)
                if delay is None:
                    delay = _backoff(attempt)
            logger.warning("retrying %s %s in %.1fs (attempt %d)", method, url, delay, attempt + 1)
            time.sleep(delay)
            attempt += 1

    @staticmethod
    def _check(resp: httpx.Response) -> None:
        """Raise the matching connector error for a non-2xx response."""
        if resp.is_success:
            return
        status = resp.status_code
        if status in (401, 403):
            raise AuthError(f"authentication failed (HTTP {status})", status)
        if status == 404:
            raise NotFoundError("resource not found", status)
        if status == 429:
            raise RateLimitError("rate limited after retries", status)
        raise ConnectorError(f"HTTP {status} from API", status)
