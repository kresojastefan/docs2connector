"""Plain HTTP access to an API, with no connector involved.

Used only to validate official checks. It is also the reference implementation of the record
normalisation described in the interface contract.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree

import httpx

from d2c.docs import MAX_BYTES, USER_AGENT
from d2c.netguard import check_public_url, get_limited, public_client
from d2c.sandbox.harness import dig

__all__ = ["RawAPI", "RawError", "dig", "normalise_record", "records_at"]


class RawError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def xml_value(el: ElementTree.Element) -> Any:
    out: dict[str, Any] = {f"@{k.split('}')[-1]}": v for k, v in el.attrib.items()}
    for child in el:
        key, value = child.tag.split("}")[-1], xml_value(child)
        if key in out:
            if not isinstance(out[key], list):
                out[key] = [out[key]]
            out[key].append(value)
        else:
            out[key] = value
    text = (el.text or "").strip()
    if not out:
        return text
    if text:
        out["#text"] = text
    return out


def parse_body(text: str, content_type: str) -> Any:
    if "xml" in content_type or text.lstrip().startswith("<?xml"):
        return xml_value(ElementTree.fromstring(text))  # noqa: S314 - expat blocks entity bombs
    return json.loads(text)


def normalise_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {"value": value}


def is_xml(response: httpx.Response) -> bool:
    return "xml" in response.headers.get("content-type", "")


def records_at(payload: Any, path: str, *, xml: bool = False) -> list[dict[str, Any]]:
    try:
        node = dig(payload, path)
    except KeyError:
        if xml:  # an empty XML collection simply has no such elements
            return []
        raise RawError(f"records_path {path!r} not found in the response") from None
    if node is None or node == "":
        return []
    if isinstance(node, dict):
        # In XML one matching element is one record; in JSON an object here is a keyed map.
        return [node] if xml else [{"key": k, "value": v} for k, v in node.items()]
    if not isinstance(node, list):
        raise RawError(f"records_path {path!r} is a {type(node).__name__}, not a collection")
    return [normalise_record(v) for v in node]


class RawAPI:
    def __init__(self, hosts: set[str], min_interval: float = 0.0) -> None:
        self.hosts = hosts
        self.min_interval = min_interval
        self._last = 0.0
        self.http = public_client(USER_AGENT)

    def get(self, url: str, params: dict[str, Any]) -> tuple[Any, httpx.Response]:
        """Return (parsed body, response). Raises RawError on any non-200 status."""
        for attempt in range(4):
            check_public_url(url, self.hosts)
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = get_limited(self.http, url, params, max_bytes=MAX_BYTES)
            except ValueError as e:
                raise RawError(f"{e} ({url})") from None
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise RawError(f"{type(e).__name__} for {url}") from None
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.is_redirect:
                url, params = str(r.url.join(r.headers["location"])), {}
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2.0 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise RawError(f"HTTP {r.status_code} for {r.url}", r.status_code)
            try:
                return parse_body(r.text, r.headers.get("content-type", "")), r
            except (ValueError, ElementTree.ParseError):
                raise RawError(f"response from {r.url} is not JSON or XML") from None
        raise RawError(f"gave up on {url}")

    def pages(self, check: dict[str, Any], limit: int) -> Iterator[list[dict[str, Any]]]:
        paging = check["paging"]
        url, params = check["url"], dict(check.get("params", {}))
        style, param = paging["style"], paging.get("param")
        if param and style in ("page", "offset", "cursor") and paging.get("start") is not None:
            params.setdefault(param, paging["start"])
        for _ in range(limit):
            payload, response = self.get(url, params)
            records = records_at(payload, check.get("records_path", ""), xml=is_xml(response))
            if not records:
                return
            yield records
            if style in ("page", "offset"):
                params[param] = int(params[param]) + int(paging.get("step") or 1)
            elif style == "link_header":
                found = re.search(
                    r'<([^>]+)>\s*;[^,]*rel="?next"?', response.headers.get("link", "")
                )
                if not found:
                    return
                url, params = _split(found.group(1))
            else:
                try:
                    nxt = dig(payload, paging["next_path"])
                except KeyError:
                    return
                if not nxt:
                    return
                if style == "next_url":
                    url, params = _split(str(httpx.URL(url).join(str(nxt))))
                else:
                    params[param] = nxt


def _split(url: str) -> tuple[str, dict[str, Any]]:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}", dict(parse_qsl(parts.query))
