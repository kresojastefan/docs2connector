"""SWAPI (The Star Wars API) read-only connector.

SWAPI needs no credentials, so the ``credentials`` argument is accepted only
for interface compatibility. List endpoints are paginated with ``?page=N`` and
return an envelope of ``{"count", "next", "previous", "results"}``; bare arrays
and missing ``next`` keys are also handled.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE = "https://swapi.dev/api"
USER_AGENT = "docs2connector-swapi/1.0 (+https://swapi.dev/documentation)"
BACKOFF_BASE = 0.5
MAX_WAIT = 30.0
_PATH_RE = re.compile(r"\{(\w+)\}")


class ConnectorError(Exception):
    """Base error for connector failures."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """Credentials were rejected or missing."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


_RESOURCES = ("people", "films", "starships", "vehicles", "species", "planets")

ENDPOINTS: dict[str, dict] = {"root": {"method": "GET", "url": f"{DEFAULT_BASE}/", "operation": "get"}}
for _r in _RESOURCES:
    ENDPOINTS[f"{_r}_list"] = {"method": "GET", "url": f"{DEFAULT_BASE}/{_r}/", "operation": "list"}
    ENDPOINTS[f"{_r}_get"] = {"method": "GET", "url": f"{DEFAULT_BASE}/{_r}/{{id}}/", "operation": "get"}
    ENDPOINTS[f"{_r}_schema"] = {"method": "GET", "url": f"{DEFAULT_BASE}/{_r}/schema/", "operation": "get"}


def _retry_delay(header: str | None, attempt: int) -> float:
    """Return the wait before a retry, honouring Retry-After (seconds or HTTP date)."""
    seconds: float | None = None
    if header:
        try:
            seconds = float(header)
        except ValueError:
            try:
                when = parsedate_to_datetime(header)
            except (TypeError, ValueError):
                when = None
            if when is not None:
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
    if seconds is None:
        seconds = BACKOFF_BASE * (2**attempt)
    return min(max(seconds, 0.0), MAX_WAIT)


def _spec(endpoint: str) -> dict:
    try:
        return ENDPOINTS[endpoint]
    except KeyError:
        raise ConnectorError(f"unknown endpoint {endpoint!r}") from None


def _norm(item: Any) -> dict:
    """Return dict records unchanged; wrap plain values as {"value": x}."""
    return item if isinstance(item, dict) else {"value": item}


def _split(body: Any) -> tuple[list, bool, Any, int | None]:
    """Split a response into (items, has_next_key, next_value, total)."""
    if isinstance(body, list):
        return body, False, None, None
    if isinstance(body, dict) and isinstance(body.get("results"), list):
        total = body.get("count")
        return body["results"], "next" in body, body.get("next"), total if isinstance(total, int) else None
    return [body], False, None, None


class Connector:
    """Read-only client for SWAPI."""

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

    def _rebase(self, url: str) -> str:
        if self._base != DEFAULT_BASE and url.startswith(DEFAULT_BASE):
            return self._base + url[len(DEFAULT_BASE):]
        return url

    def _fill(self, endpoint: str, params: dict | None) -> tuple[str, dict]:
        """Fill path parameters from params; return the URL and remaining query params."""
        url = _spec(endpoint)["url"]
        query = dict(params or {})
        for name in _PATH_RE.findall(url):
            value = query.pop(name, None)
            if value is None or value == "":
                raise ConnectorError(f"missing path parameter {name!r}")
            url = url.replace("{%s}" % name, quote(str(value), safe=""))
        return self._rebase(url), query

    def _send(self, url: str, params: dict | None) -> Any:
        """GET with retries on 429, 5xx and transport errors; return parsed JSON."""
        for attempt in range(self._max_retries + 1):
            last = attempt >= self._max_retries
            try:
                resp = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if last:
                    raise ConnectorError(f"transport error: {exc}") from exc
                logger.debug("transport error, retrying: %s", exc)
                time.sleep(_retry_delay(None, attempt))
                continue

            status = resp.status_code
            if status == 429 or status >= 500:
                if last:
                    if status == 429:
                        raise RateLimitError(f"rate limited (HTTP {status})", status=status)
                    raise ConnectorError(f"server error (HTTP {status})", status=status)
                wait = _retry_delay(resp.headers.get("Retry-After"), attempt)
                logger.debug("HTTP %s, retrying in %.2fs", status, wait)
                time.sleep(wait)
                continue
            if status == 404:
                raise NotFoundError("resource not found", status=404)
            if status in (401, 403):
                raise AuthError(f"access denied (HTTP {status})", status=status)
            if status >= 400:
                raise ConnectorError(f"request failed (HTTP {status})", status=status)
            try:
                return resp.json()
            except ValueError as exc:
                raise ConnectorError("response is not valid JSON", status=status) from exc
        raise ConnectorError("retries exhausted")

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Lazily yield one list of records per HTTP page."""
        cfg = _spec(endpoint)
        url, query = self._fill(endpoint, params)

        if cfg["operation"] != "list":
            items, _, _, _ = _split(self._send(url, query or None))
            if items:
                yield [_norm(i) for i in items]
            return

        page = int(query.get("page", 1))
        seen = 0
        pages = 0
        prev_first: Any = None
        while True:
            try:
                body = self._send(url, query or None)
            except NotFoundError:
                if pages == 0:
                    raise
                return  # ran past the last page

            items, has_next_key, next_value, total = _split(body)
            if not items or (prev_first is not None and items[0] == prev_first):
                return  # empty page, or server ignores paging
            yield [_norm(i) for i in items]

            pages += 1
            seen += len(items)
            prev_first = items[0]
            if max_pages is not None and pages >= max_pages:
                return
            if total is not None and seen >= total:
                return

            if has_next_key:
                if not isinstance(next_value, str) or not next_value:
                    return
                url, query = self._rebase(next_value), {}
            else:
                page += 1
                query = {**query, "page": page}

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return a single resource, unwrapped from any envelope."""
        url, query = self._fill(endpoint, params)
        body = self._send(url, query or None)
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            body = body["data"]
        items, _, _, _ = _split(body)
        if not items:
            raise NotFoundError("no record returned", status=404)
        return _norm(items[0])

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """SWAPI is GET-only; writes are not supported."""
        raise ConnectorError("SWAPI is read-only; create is not supported")

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Flatten list_pages, stopping after ``limit`` records."""
        if limit is not None and limit <= 0:
            return
        count = 0
        for batch in self.list_pages(endpoint, params):
            for record in batch:
                yield record
                count += 1
                if limit is not None and count >= limit:
                    return
