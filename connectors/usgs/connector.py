"""Connector for the USGS Earthquake Catalog (FDSN Event Web Service, version 1).

The service needs no authentication.
"""

import csv
import io
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from itertools import islice
from typing import Any

import httpx

_BASE_URL = "https://earthquake.usgs.gov/fdsnws/event/1"
_USER_AGENT = "docs2connector-usgs-earthquake/1.0 (+python-httpx)"
_DEFAULT_PAGE_SIZE = 1000
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_MAX_WAIT = 30.0


@dataclass(frozen=True)
class _Spec:
    """How one endpoint behaves.

    ``kind`` is "events" (event collection), "names" (list of plain names)
    or "single" (the whole document is one record).
    """

    path: str
    operation: str
    kind: str
    fmt: str | None = None
    paginated: bool = False
    required: tuple[str, ...] = ()


_SPECS: dict[str, _Spec] = {
    "search_events": _Spec("/query", "search", "events", "geojson", paginated=True),
    "get_event": _Spec("/query", "get", "events", "geojson", required=("eventid",)),
    "count_events": _Spec("/count", "get", "single", "geojson"),
    "list_catalogs": _Spec("/catalogs", "list", "names"),
    "list_contributors": _Spec("/contributors", "list", "names"),
    "get_enumerations": _Spec("/application.json", "get", "single"),
    "get_wadl": _Spec("/application.wadl", "get", "single"),
    "get_version": _Spec("/version", "get", "single"),
}

ENDPOINTS: dict[str, dict] = {
    name: {"method": "GET", "url": _BASE_URL + spec.path, "operation": spec.operation}
    for name, spec in _SPECS.items()
}


class ConnectorError(Exception):
    """Base error of the connector."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ConnectorError):
    """The requested record does not exist (or has been deleted)."""


class AuthError(ConnectorError):
    """The request was rejected as unauthorised."""


class RateLimitError(ConnectorError):
    """Still rate limited after all retries."""


def _wire_value(value: Any) -> Any:
    """Render dates as ISO 8601; leave everything else to httpx."""
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def _positive_int(value: Any, default: int) -> int:
    """Interpret a paging parameter, falling back to ``default``."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
    """Seconds to wait before the next attempt."""
    delay = None
    header = response.headers.get("Retry-After") if response is not None else None
    if header:
        try:
            delay = float(header)
        except ValueError:
            with suppress(TypeError, ValueError):
                when = parsedate_to_datetime(header)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                delay = (when - datetime.now(timezone.utc)).total_seconds()
    if delay is None or not math.isfinite(delay):
        delay = 0.5 * 2 ** min(attempt, 10)
    return min(max(delay, 0.0), _MAX_WAIT)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xml_value(element: ET.Element) -> Any:
    """Convert an XML element to a string or dict."""
    result: dict[str, Any] = {
        "@" + _local_name(key): value for key, value in element.attrib.items()
    }
    for child in element:
        name, value = _local_name(child.tag), _xml_value(child)
        if name not in result:
            result[name] = value
        elif isinstance(result[name], list):
            result[name].append(value)
        else:
            result[name] = [result[name], value]
    text = (element.text or "").strip()
    if not result:
        return text
    if text:
        result["#text"] = text
    return result


def _as_record(value: Any) -> dict:
    return value if isinstance(value, dict) else {"value": value}


def _xml_records(content: bytes, kind: str) -> list:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ConnectorError(f"Invalid XML in response: {exc}", 200) from exc
    if kind == "names":
        return [_xml_value(child) for child in root]
    if kind == "events":
        tags = {"quakeml": "event", "kml": "Placemark"}
        wanted = tags.get(_local_name(root.tag))
        if wanted is None:
            raise ConnectorError(f"Unexpected XML document <{_local_name(root.tag)}>", 200)
        return [_xml_value(el) for el in root.iter() if _local_name(el.tag) == wanted]
    return [_xml_value(root)]


def _json_records(text: str, kind: str) -> list:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ConnectorError(f"Invalid JSON in response: {exc}", 200) from exc
    if isinstance(data, list):
        return data
    if kind == "events":
        if isinstance(data, dict):
            if isinstance(data.get("features"), list):
                return data["features"]
            if data.get("type") == "Feature":
                return [data]
        raise ConnectorError("Response is not a GeoJSON feature or collection", 200)
    if kind == "names" and isinstance(data, dict):
        values = list(data.values())
        if len(values) == 1 and isinstance(values[0], list):
            return values[0]
        return [{"key": key, "value": value} for key, value in data.items()]
    return [data]


def _parse(response: httpx.Response, kind: str, params: dict) -> list[dict]:
    """Turn a successful response into a list of records."""
    text = response.text.strip().lstrip("\ufeff")
    if response.status_code == 204 or not text:
        return []
    fmt = str(params.get("format", "")).lower()
    if params.get("callback"):
        wrapped = re.fullmatch(r"[\w.$]+\s*\((.*)\)\s*;?", text, re.DOTALL)
        if wrapped:
            text = wrapped.group(1).strip()
    records: list
    if text.startswith("<"):
        records = _xml_records(response.content, kind)
    elif text.startswith(("{", "[")):
        records = _json_records(text, kind)
    elif kind == "events" and fmt == "csv":
        records = list(csv.DictReader(io.StringIO(text)))
    elif kind == "events" and fmt == "text":
        rows = csv.reader(io.StringIO(text.lstrip("#")), delimiter="|", quoting=csv.QUOTE_NONE)
        header = next(rows, [])
        records = [dict(zip(header, row)) for row in rows]
    elif kind == "events":
        raise ConnectorError(f"Unrecognised response: {text[:200]}", response.status_code)
    elif kind == "names":
        records = [line.strip() for line in text.splitlines() if line.strip()]
    else:
        records = [text]
    return [_as_record(record) for record in records]


class Connector:
    """Client for the USGS earthquake catalog."""

    def __init__(
        self,
        credentials: dict[str, str] | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
    ):
        # The API is anonymous, so ``credentials`` are accepted but never sent.
        self._base_url = (base_url or _BASE_URL).rstrip("/")
        self._max_retries = max(0, max_retries)
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        )

    def _prepare(self, endpoint: str, params: dict | None) -> tuple[_Spec, dict]:
        """Look up the endpoint and merge the caller's parameters over defaults."""
        spec = _SPECS.get(endpoint)
        if spec is None:
            raise ConnectorError(f"Unknown endpoint: {endpoint}")
        query: dict[str, Any] = {"format": spec.fmt} if spec.fmt else {}
        for key, value in (params or {}).items():
            if value is not None:
                query[key] = _wire_value(value)
        missing = [name for name in spec.required if query.get(name) in (None, "")]
        if missing:
            raise ConnectorError(f"{endpoint} requires parameter(s): {', '.join(missing)}")
        return spec, query

    def _request(self, spec: _Spec, params: dict) -> httpx.Response:
        """GET an endpoint with retries and map error statuses to exceptions."""
        url = self._base_url + spec.path
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise ConnectorError(f"Transport error: {exc}") from exc
                time.sleep(_retry_delay(None, attempt))
                continue
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise ConnectorError(f"Request failed: {exc}") from exc
            if response.status_code not in _RETRY_STATUS or attempt >= self._max_retries:
                break
            time.sleep(_retry_delay(response, attempt))

        status = response.status_code
        if 200 <= status < 300:
            return response
        message = f"HTTP {status} from {spec.path}: {response.text[:500]}"
        if status == 404 or (status == 409 and spec.kind == "events"):
            raise NotFoundError(message, status)
        if status in (401, 403):
            raise AuthError(message, status)
        if status == 429:
            raise RateLimitError(message, status)
        raise ConnectorError(message, status)

    def _fetch(self, spec: _Spec, params: dict) -> list[dict]:
        return _parse(self._request(spec, params), spec.kind, params)

    def list_pages(
        self, endpoint: str, params: dict | None = None, max_pages: int | None = None
    ) -> Iterator[list[dict]]:
        """Yield one list of records per HTTP page, requesting pages lazily."""
        spec, query = self._prepare(endpoint, params)
        if max_pages is not None and max_pages <= 0:
            return
        if not spec.paginated:
            records = self._fetch(spec, query)
            if records:
                yield records
            return

        size = _positive_int(query.setdefault("limit", _DEFAULT_PAGE_SIZE), _DEFAULT_PAGE_SIZE)
        offset = _positive_int(query.get("offset"), 1)
        previous: list[dict] | None = None
        pages = 0
        while max_pages is None or pages < max_pages:
            try:
                records = self._fetch(spec, query)
            except NotFoundError as exc:
                # With nodata=404, a 404 after the first page only means "no more data".
                if pages and exc.status == 404 and str(query.get("nodata")) == "404":
                    return
                raise
            # A repeated page means the offset was ignored; stop rather than loop.
            if not records or records == previous:
                return
            previous = list(records)
            count = len(records)
            yield records
            if count < size:
                return
            pages += 1
            offset += size
            query = {**query, "offset": offset}

    def list(
        self, endpoint: str, params: dict | None = None, limit: int | None = None
    ) -> Iterator[dict]:
        """Yield records one by one, stopping after ``limit`` records."""
        records = (record for page in self.list_pages(endpoint, params) for record in page)
        yield from records if limit is None else islice(records, max(0, limit))

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Return the single resource of a GET endpoint."""
        spec, query = self._prepare(endpoint, params)
        records = self._fetch(spec, query)
        if not records:
            raise NotFoundError(f"No data returned by {endpoint}", 204)
        if len(records) > 1:
            raise ConnectorError(f"{endpoint} returned {len(records)} records; use list()")
        return records[0]

    def create(self, endpoint: str, data: dict, params: dict | None = None) -> dict:
        """The API is read-only."""
        raise ConnectorError("The USGS Earthquake Catalog API has no write endpoints")
