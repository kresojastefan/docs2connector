"""Connector for the arXiv API (Atom 1.0 XML over HTTP GET; no authentication)."""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE = "https://export.arxiv.org/api"
USER_AGENT = "docs2connector-arxiv/1.0 (+https://info.arxiv.org/help/api/index.html)"
ATOM = "{http://www.w3.org/2005/Atom}"
OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 2000
MAX_OFFSET = 30000          # start + max_results may not exceed this
MIN_INTERVAL = 3.0          # documented courtesy delay between calls
MAX_WAIT = 30.0             # cap for any sleep


class ConnectorError(Exception):
    """Base error for this connector."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist."""


class AuthError(ConnectorError):
    """Access was denied or a credential was rejected."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


ENDPOINTS: dict[str, dict] = {
    "search_articles": {
        "method": "GET",
        "url": "https://export.arxiv.org/api/query",
        "operation": "list",
    },
    "get_articles_by_id": {
        "method": "GET",
        "url": "https://export.arxiv.org/api/query",
        "operation": "get",
    },
}


def _local(tag: str) -> str:
    """Strip any namespace from an XML tag or attribute name."""
    return tag.split("}", 1)[-1]


def _xml_to_obj(el: ET.Element):
    """Convert an XML element into plain Python values (see module rules)."""
    attrs = {f"@{_local(k)}": v for k, v in el.attrib.items()}
    text = (el.text or "").strip()
    children = list(el)
    if not children:
        if not attrs:
            return text
        if text:
            attrs["#text"] = text
        return attrs
    obj: dict = dict(attrs)
    if text:
        obj["#text"] = text
    for child in children:
        key = _local(child.tag)
        value = _xml_to_obj(child)
        if key not in obj:
            obj[key] = value
        elif isinstance(obj[key], list):
            obj[key].append(value)
        else:
            obj[key] = [obj[key], value]
    return obj


def _wire(value) -> str:
    """Render a parameter value for the query string."""
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class Connector:
    """Client for the arXiv query API."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        """Create a connector. arXiv needs no credentials; the argument is accepted for interface compatibility."""
        self._base = base_url.rstrip("/") if base_url else None
        self.max_retries = max_retries
        self._last_call: float | None = None
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/atom+xml"},
        )

    def __enter__(self) -> "Connector":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    # ----- public API -------------------------------------------------

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield one list of records per HTTP page, fetching lazily."""
        base = dict(params or {})
        start = int(base.pop("start", 0))
        size = int(base.pop("max_results", DEFAULT_PAGE_SIZE))
        size = max(1, min(size, MAX_PAGE_SIZE))
        pages = 0
        while max_pages is None or pages < max_pages:
            if start >= MAX_OFFSET:
                return
            want = min(size, MAX_OFFSET - start)
            root = self._fetch_feed(endpoint, {**base, "start": start, "max_results": want})
            records = [_xml_to_obj(e) for e in root.findall(ATOM + "entry")]
            if not records:
                return
            yield records
            pages += 1
            start += len(records)
            raw_total = root.findtext(OPENSEARCH + "totalResults")
            total = int(raw_total) if raw_total and raw_total.strip().isdigit() else None
            if len(records) < want or (total is not None and start >= total):
                return

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield individual records across pages, stopping after `limit`."""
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
        """Return the first record of an endpoint, or raise NotFoundError."""
        merged = {"max_results": 1, **(params or {})}
        for page in self.list_pages(endpoint, merged, max_pages=1):
            return page[0]
        raise NotFoundError(f"{endpoint}: no matching record", 404)

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """Not supported: the arXiv API has no write endpoints."""
        raise ConnectorError(f"{endpoint}: arXiv API has no write endpoints")

    # ----- internals --------------------------------------------------

    def _spec(self, endpoint: str) -> dict:
        if endpoint not in ENDPOINTS:
            raise ConnectorError(f"unknown endpoint: {endpoint}")
        return ENDPOINTS[endpoint]

    def _fetch_feed(self, endpoint: str, params: dict) -> ET.Element:
        """Request one Atom feed and return its root, raising on API-level errors."""
        spec = self._spec(endpoint)
        url = spec["url"]
        if self._base:
            url = self._base + url[len(DEFAULT_BASE):]
        query = {k: _wire(v) for k, v in params.items() if v is not None}
        for name in re.findall(r"\{(\w+)\}", url):
            if name not in query:
                raise ConnectorError(f"{endpoint}: missing path parameter {name!r}")
            url = url.replace("{" + name + "}", quote(query.pop(name), safe=""))

        resp = self._send(url, query)
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError as exc:
            raise ConnectorError(f"{endpoint}: invalid Atom response: {exc}") from exc

        entries = root.findall(ATOM + "entry")
        if len(entries) == 1 and _text(entries[0].find(ATOM + "title")) == "Error":
            summary = _text(entries[0].find(ATOM + "summary")) or "unknown error"
            raise ConnectorError(f"{endpoint}: API error: {summary}", 200)
        return root

    def _send(self, url: str, params: dict) -> httpx.Response:
        """Perform a GET with throttling, retries and status mapping."""
        for attempt in range(self.max_retries + 1):
            self._throttle()
            last = attempt >= self.max_retries
            try:
                resp = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if last:
                    raise ConnectorError(f"transport failure: {exc}") from exc
                logger.debug("transport error, retrying: %s", exc)
                self._wait(self._retry_delay(attempt, None))
                continue

            status = resp.status_code
            if 200 <= status < 300:
                return resp
            if status == 404:
                raise NotFoundError("resource not found", 404)
            if status in (401, 403):
                raise AuthError(f"access denied (HTTP {status})", status)
            if status == 429 or status >= 500:
                if last:
                    if status == 429:
                        raise RateLimitError("rate limited after retries", status)
                    raise ConnectorError(f"server error HTTP {status}", status)
                logger.debug("HTTP %s, retrying", status)
                self._wait(self._retry_delay(attempt, resp))
                continue
            raise ConnectorError(f"HTTP {status}: {resp.text[:200]}", status)
        raise ConnectorError("retries exhausted")

    def _throttle(self) -> None:
        """Keep at least MIN_INTERVAL seconds between sequential calls."""
        if self._last_call is not None:
            wait = MIN_INTERVAL - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
        self._last_call = time.monotonic()

    def _retry_delay(self, attempt: int, resp: httpx.Response | None) -> float:
        """Delay from Retry-After (seconds or HTTP date) or exponential backoff."""
        if resp is not None:
            header = resp.headers.get("Retry-After")
            if header:
                try:
                    return float(header)
                except ValueError:
                    try:
                        when = parsedate_to_datetime(header)
                        return (when - datetime.now(timezone.utc)).total_seconds()
                    except (TypeError, ValueError):
                        pass
        return 0.5 * (2 ** attempt)

    @staticmethod
    def _wait(delay: float) -> None:
        time.sleep(min(max(delay, 0.0), MAX_WAIT))


def _text(el: ET.Element | None) -> str:
    """Stripped text of an element, or an empty string."""
    return el.text.strip() if el is not None and el.text else ""
