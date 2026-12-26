"""Connector for the Hacker News Firebase API (v0). The API is public and needs no credentials."""

import datetime
import email.utils
import re
import time
from collections.abc import Iterator
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "https://hacker-news.firebaseio.com/v0"
USER_AGENT = "docs2connector-hackernews/0.1 (+https://github.com/HackerNews/API)"
RETRY_STATUSES = {429, 500, 502, 503, 504}
BACKOFF_BASE = 0.5
MAX_WAIT = 30.0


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


ENDPOINTS: dict[str, dict] = {
    "list_topstories": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/topstories.json",
        "operation": "list",
    },
    "list_newstories": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/newstories.json",
        "operation": "list",
    },
    "list_beststories": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/beststories.json",
        "operation": "list",
    },
    "list_askstories": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/askstories.json",
        "operation": "list",
    },
    "list_showstories": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/showstories.json",
        "operation": "list",
    },
    "list_jobstories": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/jobstories.json",
        "operation": "list",
    },
    "get_item": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/item/{id}.json",
        "operation": "get",
    },
    "get_user": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/user/{id}.json",
        "operation": "get",
    },
    "get_maxitem": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/maxitem.json",
        "operation": "get",
    },
    "get_updates": {
        "method": "GET",
        "url": "https://hacker-news.firebaseio.com/v0/updates.json",
        "operation": "list",
    },
}


def _retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header given as seconds or an HTTP date."""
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
        when = when.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, (when - datetime.datetime.now(datetime.timezone.utc)).total_seconds())


def _records(body: object) -> list[dict]:
    """Normalise a response body into a list of record dicts."""
    if body is None:
        return []
    items = body if isinstance(body, list) else [body]
    records = []
    for item in items:
        if item is None:
            continue
        records.append(item if isinstance(item, dict) else {"value": item})
    return records


class Connector:
    """Read-only client for the Hacker News API."""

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

    def _template(self, endpoint: str) -> str:
        spec = ENDPOINTS.get(endpoint)
        if spec is None:
            raise ConnectorError(f"unknown endpoint: {endpoint}")
        return spec["url"].replace(DEFAULT_BASE_URL, self._base, 1)

    def _build(self, endpoint: str, params: dict | None) -> tuple[str, dict | None]:
        """Fill path parameters and return the URL and remaining query parameters."""
        query = dict(params or {})
        template = self._template(endpoint)
        values: dict[str, str] = {}
        for name in re.findall(r"\{(\w+)\}", template):
            if name not in query:
                raise ConnectorError(f"missing path parameter: {name}")
            values[name] = quote(str(query.pop(name)), safe="")
        url = re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], template)
        return url, (query or None)

    def _request(self, url: str, query: dict | None) -> httpx.Response:
        """Perform a GET with retries on 429, 5xx and transport errors."""
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._client.get(url, params=query)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise ConnectorError(f"transport error: {exc}") from exc
                self._pause(attempt, None)
                continue
            status = resp.status_code
            if status == 404:
                raise NotFoundError("not found", 404)
            if status in (401, 403):
                raise AuthError(f"access denied (HTTP {status})", status)
            if status in RETRY_STATUSES:
                if attempt < self._max_retries:
                    self._pause(attempt, resp.headers.get("Retry-After"))
                    continue
                if status == 429:
                    raise RateLimitError("still rate limited after retries", status)
                raise ConnectorError(f"server error (HTTP {status})", status)
            if status >= 400:
                raise ConnectorError(f"HTTP {status}", status)
            return resp
        raise ConnectorError("retries exhausted")

    @staticmethod
    def _pause(attempt: int, retry_after: str | None) -> None:
        """Sleep before a retry, honouring Retry-After and capping the wait."""
        wait = _retry_after(retry_after)
        if wait is None:
            wait = BACKOFF_BASE * (2**attempt)
        time.sleep(min(MAX_WAIT, wait))

    def _fetch(self, endpoint: str, params: dict | None) -> list[dict]:
        """Request one endpoint and return its normalised records."""
        url, query = self._build(endpoint, params)
        resp = self._request(url, query)
        try:
            body = resp.json()
        except ValueError as exc:
            raise ConnectorError("response is not valid JSON") from exc
        if isinstance(body, dict) and set(body) == {"data"} and isinstance(body["data"], (dict, list)):
            body = body["data"]
        return _records(body)

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield the records of an endpoint. None of the HN endpoints paginate, so there is one page."""
        if max_pages is not None and max_pages < 1:
            return
        page = self._fetch(endpoint, params)
        if page:
            yield page

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return a single resource. A null body or empty collection raises NotFoundError."""
        records = self._fetch(endpoint, params)
        if not records:
            raise NotFoundError("no record returned", 404)
        if len(records) > 1:
            raise ConnectorError(f"expected a single record, got {len(records)}")
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Write endpoints do not exist in the Hacker News API."""
        raise ConnectorError(f"{endpoint}: the Hacker News API has no write endpoints")

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield individual records from list_pages, stopping after limit."""
        if limit is not None and limit <= 0:
            return
        count = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                yield record
                count += 1
                if limit is not None and count >= limit:
                    return
