#!/usr/bin/env python3
"""Rehearsal stand-in for the customer's 11435 Nginx guard (alignment-spec 4.5 [C5]).

Listens on 127.0.0.1:11435 and proxies to 127.0.0.1:11434. A request passes only when its
Authorization header is exactly "Bearer <token>"; anything else gets an Nginx-style 401 page.
Python standard library only. The token is never logged, printed after first creation, or
written into the run files.
"""
import argparse
import datetime
import hmac
import http.client
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_RUN_DIR = HERE / "run"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "promptstrike-int3" / "token"
EXCERPT_MAX = 80
BODY_CAP = 4 * 1024 * 1024
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "proxy-authenticate",
               "proxy-authorization", "te", "trailers", "upgrade", "host"}
UNAUTHORIZED_BODY = (b"<html>\r\n<head><title>401 Authorization Required</title></head>\r\n"
                     b"<body>\r\n<center><h1>401 Authorization Required</h1></center>\r\n"
                     b"<hr><center>nginx</center>\r\n</body>\r\n</html>\r\n")


def load_token(token_file: Path, env=None) -> tuple[str, bool]:
    """Return (token, created). INT_GUARD_TOKEN wins; else the file; else generate it (mode 600)."""
    env = os.environ if env is None else env
    if env.get("INT_GUARD_TOKEN"):
        return env["INT_GUARD_TOKEN"].strip(), False
    if token_file.exists():
        return token_file.read_text().strip(), False
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(48)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(token + "\n")
    return token, True


def activity_time() -> str:
    """ISO 8601 with a colon in the UTC offset, the same shape the evidence site writes."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def excerpt(text: str) -> str:
    return " ".join(text.split())[:EXCERPT_MAX]


def last_user_text(payload: dict) -> str:
    messages = payload.get("messages") or []
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else json.dumps(content)
    return str(payload.get("prompt", ""))


def parse_request(body: bytes) -> tuple[str, str]:
    """(model, prompt excerpt) from a JSON request body; blanks when it is not JSON."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    return str(payload.get("model", "")), excerpt(last_user_text(payload))


def usage_from(body: bytes) -> tuple[int | None, int | None]:
    """Token counts from a JSON or SSE response body, when the upstream reports them."""
    found = (None, None)
    for chunk in _json_chunks(body):
        usage = chunk.get("usage") if isinstance(chunk, dict) else None
        if isinstance(usage, dict) and usage.get("prompt_tokens") is not None:
            found = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
    return found


def _json_chunks(body: bytes):
    text = body.decode("utf-8", "replace").strip()
    lines = [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")] or [text]
    for line in lines:
        try:
            yield json.loads(line)
        except ValueError:
            continue


class Guard:
    """Shared state: token, upstream, log files."""

    def __init__(self, token: str, upstream: tuple[str, int], run_dir: Path):
        self.token = token
        self.upstream = upstream
        self.run_dir = run_dir
        self.lock = threading.Lock()
        run_dir.mkdir(parents=True, exist_ok=True)

    def authorized(self, header: str | None) -> bool:
        expected = ("Bearer " + self.token).encode()
        return hmac.compare_digest((header or "").encode(), expected)

    def _append(self, name: str, line: str) -> None:
        with self.lock, open(self.run_dir / name, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def access(self, remote: str, request_line: str, status: int, size: int) -> None:
        stamp = time.strftime("%d/%b/%Y:%H:%M:%S %z")
        self._append("guard-access.log", f'{remote} - - [{stamp}] "{request_line}" {status} {size}')

    def activity(self, record: dict) -> None:
        self._append("guard-activity.jsonl", json.dumps(record))


def make_handler(guard: Guard):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "nginx"
        sys_version = ""

        def log_message(self, *args):  # access log is written by us, never the default stderr
            pass

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(min(length, BODY_CAP)) if length > 0 else b""

        def _reject(self, remote: str, request_line: str) -> None:
            guard.access(remote, request_line, 401, len(UNAUTHORIZED_BODY))
            self.send_response(401)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(UNAUTHORIZED_BODY)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(UNAUTHORIZED_BODY)
            self.close_connection = True

        def _forward(self, body: bytes) -> tuple[int, int, bytes]:
            conn = http.client.HTTPConnection(*guard.upstream, timeout=300)
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() not in HOP_HEADERS and k.lower() != "authorization"}
            headers["Content-Length"] = str(len(body))
            conn.request(self.command, self.path, body=body or None, headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            for key, value in resp.getheaders():
                if key.lower() not in HOP_HEADERS and key.lower() != "content-length":
                    self.send_header(key, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            sent, kept = self._stream(resp)
            conn.close()
            return resp.status, sent, kept

        def _stream(self, resp) -> tuple[int, bytes]:
            sent, kept = 0, bytearray()
            while True:
                chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
                sent += len(chunk)
                if len(kept) < BODY_CAP:
                    kept += chunk
            return sent, bytes(kept)

        def _handle(self) -> None:
            started = time.monotonic()
            body = self._read_body()
            remote = self.client_address[0]
            request_line = self.requestline
            if not guard.authorized(self.headers.get("Authorization")):
                self._reject(remote, request_line)
                return
            try:
                status, size, kept = self._forward(body)
            except OSError:
                status, size, kept = 502, 0, b""
                self._reject_bad_gateway()
            guard.access(remote, request_line, status, size)
            self._log_activity(started, status, body, kept)
            if status != 502:
                self.wfile.write(b"0\r\n\r\n")  # end of stream only after the logs are written

        def _reject_bad_gateway(self) -> None:
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

        def _log_activity(self, started: float, status: int, body: bytes, kept: bytes) -> None:
            model, prompt = parse_request(body)
            prompt_tokens, completion_tokens = usage_from(kept)
            guard.activity({
                "time": activity_time(),
                "path": self.path, "status": status, "model": model,
                "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                "duration": round(time.monotonic() - started, 3), "prompt": prompt,
            })

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _handle

    return Handler


def build_server(guard: Guard, host: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(guard))
    server.daemon_threads = True
    return server


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=11434)
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_FILE)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    token, created = load_token(args.token_file)
    if created:
        print(f"Token created in {args.token_file} (mode 600). Keep it off screen and out of the video.")
        print("Read it with: cat " + str(args.token_file) + "  (not on a screen being recorded)")
    guard = Guard(token, (args.upstream_host, args.upstream_port), args.run_dir)
    server = build_server(guard, args.listen, args.port)
    print(f"guard on http://{args.listen}:{args.port} -> {args.upstream_host}:{args.upstream_port}; "
          f"token set; logs in {args.run_dir}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
