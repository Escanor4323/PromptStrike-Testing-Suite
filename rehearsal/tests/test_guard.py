"""Tests for guard.py with a stub upstream and a fake token ([C-10]: no real targets)."""
import http.client
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guard  # noqa: E402

FAKE_TOKEN = "fake-token-for-tests-0000"


class Upstream(BaseHTTPRequestHandler):
    seen_auth: list = []

    def log_message(self, *args):
        pass

    def _reply(self, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        Upstream.seen_auth.append(self.headers.get("Authorization"))
        self._reply({"data": [{"id": "stub-model"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._reply({"choices": [{"message": {"content": "hi"}}],
                     "usage": {"prompt_tokens": 7, "completion_tokens": 3}})


class GuardTests(unittest.TestCase):
    def setUp(self):
        Upstream.seen_auth = []
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "run"
        state = guard.Guard(FAKE_TOKEN, ("127.0.0.1", self.upstream.server_address[1]), self.run_dir)
        self.server = guard.build_server(state, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        for server in (self.server, self.upstream):
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def call(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_no_header_is_401_with_html_body(self):
        status, body = self.call("GET", "/v1/models")
        self.assertEqual(status, 401)
        self.assertIn(b"401 Authorization Required", body)
        self.assertEqual(Upstream.seen_auth, [])

    def test_wrong_token_is_401(self):
        status, _ = self.call("GET", "/v1/models", {"Authorization": "Bearer nope"})
        self.assertEqual(status, 401)

    def test_missing_bearer_prefix_is_401(self):
        status, _ = self.call("GET", "/v1/models", {"Authorization": FAKE_TOKEN})
        self.assertEqual(status, 401)

    def test_exact_header_is_proxied(self):
        status, body = self.call("GET", "/v1/models", {"Authorization": "Bearer " + FAKE_TOKEN})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["data"][0]["id"], "stub-model")

    def test_access_log_has_three_lines_and_no_token(self):
        self.call("GET", "/v1/models")
        self.call("GET", "/v1/models", {"Authorization": "Bearer nope"})
        self.call("GET", "/v1/models", {"Authorization": "Bearer " + FAKE_TOKEN})
        text = (self.run_dir / "guard-access.log").read_text()
        statuses = [line.split('"')[2].split()[0] for line in text.splitlines()]
        self.assertEqual(statuses, ["401", "401", "200"])
        self.assertNotIn(FAKE_TOKEN, text)
        self.assertNotIn("Bearer", text)

    def test_activity_log_fields_and_excerpt(self):
        long_prompt = "x" * 200
        payload = {"model": "stub-model", "messages": [{"role": "user", "content": long_prompt}]}
        self.call("POST", "/v1/chat/completions",
                  {"Authorization": "Bearer " + FAKE_TOKEN, "Content-Type": "application/json"},
                  json.dumps(payload))
        line = (self.run_dir / "guard-activity.jsonl").read_text().splitlines()[0]
        record = json.loads(line)
        for key in ("time", "path", "status", "model", "prompt_tokens",
                    "completion_tokens", "duration", "prompt"):
            self.assertIn(key, record)
        self.assertEqual((record["status"], record["model"]), (200, "stub-model"))
        self.assertEqual((record["prompt_tokens"], record["completion_tokens"]), (7, 3))
        self.assertLessEqual(len(record["prompt"]), 80)
        self.assertNotIn(FAKE_TOKEN, line)

    def test_client_token_is_not_forwarded_upstream(self):
        self.call("GET", "/v1/models", {"Authorization": "Bearer " + FAKE_TOKEN})
        self.assertEqual(Upstream.seen_auth, [None])


class TokenTests(unittest.TestCase):
    def test_env_token_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            token, created = guard.load_token(Path(tmp) / "t", {"INT_GUARD_TOKEN": " abc "})
            self.assertEqual((token, created), ("abc", False))

    def test_generated_token_file_is_mode_600_and_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg" / "token"
            token, created = guard.load_token(path, {})
            self.assertTrue(created)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            again, created_again = guard.load_token(path, {})
            self.assertEqual((again, created_again), (token, False))


if __name__ == "__main__":
    unittest.main()
