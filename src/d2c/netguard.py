"""Requests from the host: public addresses only, with limits on size and time."""

from __future__ import annotations

import ipaddress
import socket
import time
from typing import Any
from urllib.parse import urlsplit

import httpx


class BlockedURL(ValueError):
    pass


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def public_addresses(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise BlockedURL(f"cannot resolve {host}: {e}") from None
    found = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not all(ipaddress.ip_address(a).is_global for a in found):
        raise BlockedURL(f"{host} resolves to a non-public address")
    return found


def check_public_url(url: str, allowed_hosts: set[str] | None = None) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise BlockedURL(f"not an http(s) URL: {url[:200]}")
    if allowed_hosts is not None and host not in allowed_hosts:
        raise BlockedURL(f"host {host} is not in the allowed hosts {sorted(allowed_hosts)}")
    public_addresses(host, parts.port or 443)


class PublicTransport(httpx.HTTPTransport):
    """Connects to the address that was checked. Looking the name up again for the connection would
    let a hostile DNS server answer with a private address the second time."""

    def __init__(self) -> None:
        # Connections are opened to an address, so reusing one could serve another host's name.
        super().__init__(limits=httpx.Limits(max_keepalive_connections=0))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        failure: httpx.ConnectError | None = None
        for address in public_addresses(host, request.url.port or 443):
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions=request.extensions | {"sni_hostname": host},
            )
            try:
                return super().handle_request(pinned)
            except httpx.ConnectError as e:
                failure = e
        raise failure or httpx.ConnectError(f"no address for {host}")


def public_client(user_agent: str) -> httpx.Client:
    return httpx.Client(
        timeout=40,
        headers={"User-Agent": user_agent, "Accept-Encoding": "gzip"},
        follow_redirects=False,
        transport=PublicTransport(),
    )


def get_limited(
    client: httpx.Client,
    url: str,
    params: dict[str, Any] | None = None,
    *,
    max_bytes: int,
    max_seconds: float = 120,
) -> httpx.Response:
    """GET that stops reading at a size and a total time. Redirects are returned, not followed."""
    start = time.monotonic()
    with client.stream("GET", url, params=params or None) as r:
        body = bytearray()
        if not r.is_redirect:
            # Stacked encodings turn a few kilobytes into gigabytes within a single chunk.
            encoding = r.headers.get("content-encoding", "identity").strip().lower()
            if encoding not in ("identity", "gzip", ""):
                raise ValueError(f"unexpected content encoding {encoding[:40]!r}")
            for chunk in r.iter_bytes(65536):
                body += chunk
                if len(body) > max_bytes:
                    raise ValueError(f"response is larger than {max_bytes} bytes")
                if time.monotonic() - start > max_seconds:
                    raise ValueError(f"response took longer than {max_seconds:.0f} s")
        headers = {k: v for k, v in r.headers.items() if k != "content-encoding"}
        return httpx.Response(
            r.status_code, headers=headers, content=bytes(body), request=r.request
        )
