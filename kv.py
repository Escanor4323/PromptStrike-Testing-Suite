"""Tiny Redis client (standard library only) shared by the evidence site and the tracker.

Redis is the fast, persistent store; every caller also keeps a disk copy, so the site works
when Redis is down. Set PS_REDIS=off to disable Redis (the tests do), or PS_REDIS=host:port.
"""
from __future__ import annotations

import json
import os
import socket
import threading

_LOCK = threading.Lock()


def _addr():
    spec = os.environ.get("PS_REDIS", "127.0.0.1:6379").strip()
    if spec.lower() in ("", "off", "0", "false", "none"):
        return None
    host, _, port = spec.rpartition(":")
    return (host or "127.0.0.1", int(port or 6379))


def _encode(*args) -> bytes:
    out = [b"*%d\r\n" % len(args)]
    for a in args:
        b = a if isinstance(a, bytes) else str(a).encode()
        out.append(b"$%d\r\n%s\r\n" % (len(b), b))
    return b"".join(out)


def _read(f):
    line = f.readline()
    if not line:
        raise ConnectionError("redis closed the connection")
    kind, rest = line[:1], line[1:-2]
    if kind == b"+":
        return rest.decode()
    if kind == b"-":
        raise RuntimeError("redis: " + rest.decode())
    if kind == b":":
        return int(rest)
    if kind == b"$":
        n = int(rest)
        if n < 0:
            return None
        data = f.read(n + 2)
        return data[:-2]
    if kind == b"*":
        n = int(rest)
        return None if n < 0 else [_read(f) for _ in range(n)]
    raise RuntimeError("redis: unexpected reply")


def command(*args, timeout=1.0):
    """Run one command. Returns None (not raising) when Redis is disabled or unreachable."""
    addr = _addr()
    if addr is None:
        return None
    try:
        with _LOCK, socket.create_connection(addr, timeout=timeout) as s:
            s.sendall(_encode(*args))
            with s.makefile("rb") as f:
                return _read(f)
    except (OSError, ConnectionError, RuntimeError, ValueError):
        return None


def available() -> bool:
    return command("PING") == "PONG"


def get_json(key):
    raw = command("GET", key)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        return None


def set_json(key, value) -> bool:
    return command("SET", key, json.dumps(value)) == "OK"


def get_str(key):
    raw = command("GET", key)
    return raw.decode("utf-8") if isinstance(raw, bytes) else None


def set_str(key, value) -> bool:
    return command("SET", key, value) == "OK"
