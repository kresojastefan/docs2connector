"""Egress proxy: the sandbox's only way out. Tunnels to allowlisted hosts on port 443 only.

The TLS server name inside the tunnel must be the allowed host too. Otherwise code could open a
tunnel to an allowed host on a shared CDN and ask that CDN for a different site.

Runs in its own container, stdlib only. Usage: proxy.py host1,host2
"""

import ipaddress
import json
import select
import socket
import sys
import threading

ALLOWED = {h.strip().lower() for h in "".join(sys.argv[1:2]).split(",") if h.strip()}


MAX_EVENTS = 2000  # generated code can cause events, so the log must not grow without end
MAX_HELLO = 65536
_events = 0


def log(**row):
    global _events
    _events += 1
    if _events <= MAX_EVENTS:
        print(json.dumps(row), flush=True)


class Refused(Exception):
    pass


def read_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise Refused("connection closed before the TLS hello")
        data += chunk
    return data


def read_hello(sock):
    """Return (raw bytes to forward, the ClientHello message). It may span TLS records."""
    raw = message = b""
    while len(message) < 4 or len(message) < 4 + int.from_bytes(message[1:4], "big"):
        header = read_exact(sock, 5)
        if header[0] != 22:
            raise Refused("not TLS")
        body = read_exact(sock, int.from_bytes(header[3:5], "big"))
        raw += header + body
        message += body
        if message[:1] != b"\x01" or len(raw) > MAX_HELLO:
            raise Refused("not a TLS client hello")
    return raw, message


def server_name(message):
    """The one server name in a ClientHello. Anything unusual is refused, not interpreted."""
    size = int.from_bytes(message[1:4], "big")
    if len(message) != 4 + size:
        raise Refused("data after the TLS hello")
    at = 4 + 2 + 32  # header, version, random
    at += 1 + message[at]  # session id
    at += 2 + int.from_bytes(message[at : at + 2], "big")  # cipher suites
    at += 1 + message[at]  # compression methods
    end = at + 2 + int.from_bytes(message[at : at + 2], "big")
    at += 2
    names = []
    while at + 4 <= end:
        kind = int.from_bytes(message[at : at + 2], "big")
        length = int.from_bytes(message[at + 2 : at + 4], "big")
        data = message[at + 4 : at + 4 + length]
        at += 4 + length
        if kind == 0xFE0D:
            raise Refused("encrypted client hello")
        if kind == 0:
            entry = int.from_bytes(data[3:5], "big")
            if data[2] != 0 or len(data) != 5 + entry:
                raise Refused("unusual server name")
            names.append(data[5:].decode("ascii").lower())
    if len(names) != 1:
        raise Refused("no server name")
    return names[0]


def resolve_public(host):
    for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        if ipaddress.ip_address(info[4][0]).is_global:
            return info[4][0]
    raise OSError("no public address")


def pump(a, b):
    socks = [a, b]
    while True:
        ready, _, _ = select.select(socks, [], [], 60)
        if not ready:
            return
        for s in ready:
            data = s.recv(65536)
            if not data:
                return
            (b if s is a else a).sendall(data)


def handle(client):
    upstream = None
    try:
        client.settimeout(20)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = client.recv(4096)
            if not chunk or len(head) > 16384:
                return
            head += chunk
        method, target, _ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
        host, _, port = target.rpartition(":")
        host = host.lower()
        if method != "CONNECT" or port != "443" or host not in ALLOWED:
            log(event="blocked", method=method, target=target[:200])
            client.sendall(b"HTTP/1.1 403 Blocked by sandbox\r\nContent-Length: 0\r\n\r\n")
            return
        client.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        try:
            hello, message = read_hello(client)
            name = server_name(message)
            if name != host:
                raise Refused(f"server name {name[:200]}")
        except (Refused, IndexError, UnicodeDecodeError) as e:
            log(event="blocked", method=method, target=f"{target[:200]} ({e})")
            return
        upstream = socket.create_connection((resolve_public(host), 443), timeout=20)
        log(event="tunnel", host=host)
        upstream.sendall(hello)
        pump(client, upstream)
    except (OSError, ValueError) as e:
        log(event="error", error=type(e).__name__)
    finally:
        client.close()
        if upstream:
            upstream.close()


def main():
    server = socket.create_server(("0.0.0.0", 3128), backlog=32)
    log(event="ready", allowed=sorted(ALLOWED))
    while True:
        client, _ = server.accept()
        threading.Thread(target=handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()
