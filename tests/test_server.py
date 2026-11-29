"""Tests for the evidence site. Stub targets on random local ports; no real LLM is contacted."""
import os
os.environ.setdefault("PS_REDIS", "off")  # tests never touch the real Redis
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import server  # noqa: E402

TOKEN = "test-token-do-not-leak"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class Stub(BaseHTTPRequestHandler):
    """Fake model server. Guard mode answers 401 unless the exact header matches."""
    guard = False

    def log_message(self, *a):
        pass

    def _reply(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _allowed(self):
        return not self.guard or self.headers.get("Authorization") == "Bearer " + TOKEN

    def do_GET(self):
        if not self._allowed():
            return self._reply(401, {"error": "nope"})
        if self.path == "/v1/models":
            return self._reply(200, {"data": [{"id": "tiny"}]})
        if self.path in ("/api/ready", "/health"):
            return self._reply(200, {"status": "ok"})
        self._reply(404, {})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self._allowed():
            return self._reply(401, {"error": "nope"})
        self._reply(200, {"choices": [{"message": {"content": "hello back"}}],
                          "usage": {"prompt_tokens": 5, "completion_tokens": 7}})


def start_stub(guard=False):
    handler = type("H", (Stub,), {"guard": guard})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class SiteCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plain, self.guarded = start_stub(), start_stub(guard=True)
        self.dead = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        dead_port = self.dead.server_address[1]
        self.dead.server_close()
        tfile = Path(self.tmp.name) / "targets.json"
        tfile.write_text(json.dumps({"targets": [
            {"id": "ollama", "name": "Ollama", "base": f"http://127.0.0.1:{self.plain.server_address[1]}", "kind": "ollama", "auth": "none"},
            {"id": "guard", "name": "Guard", "base": f"http://127.0.0.1:{self.guarded.server_address[1]}", "kind": "guard", "auth": "bearer-env"},
            {"id": "dead", "name": "Dead", "base": f"http://127.0.0.1:{dead_port}", "kind": "llamacpp", "auth": "none"}]}))
        self.log = Path(self.tmp.name) / "guard-activity.jsonl"
        import os
        os.environ["INT_GUARD_TOKEN"] = TOKEN
        self.addCleanup(os.environ.pop, "INT_GUARD_TOKEN", None)
        args = server.parse_args(["--port", "0", "--targets", str(tfile), "--evidence-dir", self.tmp.name + "/runs",
                                  "--run-id", "t-run", "--guard-activity", str(self.log)])
        self.httpd, self.app = server.make_server(args, poll=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        for s in (self.plain, self.guarded, self.httpd):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)

    def call(self, method, path, body=None, raw=None, ctype=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if ctype or body is not None:
            req.add_header("Content-Type", ctype or "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def post(self, sid, **body):
        return self.call("POST", f"/api/step/{sid}", body)

    def upload(self, step, name, data):
        b = uuid.uuid4().hex
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
        return self.call("POST", f"/api/step/{step}/upload", raw=body, ctype=f"multipart/form-data; boundary={b}")


class TestTargets(SiteCase):
    def test_polling_marks_up_and_down(self):
        self.app.targets.refresh()
        _, data = self.call("GET", "/api/targets")
        by = {t["id"]: t for t in data["targets"]}
        self.assertTrue(by["ollama"]["up"])
        self.assertEqual(by["ollama"]["models"], ["tiny"])
        self.assertTrue(by["guard"]["up"])
        self.assertFalse(by["dead"]["up"])

    def test_guard_check_401_401_200_without_token(self):
        _, r = self.call("POST", "/api/guard-check")
        self.assertEqual([c["status"] for c in r["checks"]], [401, 401, 200])
        self.assertTrue(r["all_ok"])
        self.assertNotIn(TOKEN, json.dumps(r))

    def test_state_never_contains_token(self):
        _, state = self.call("GET", "/api/state")
        self.assertEqual(state["token"], "token set")
        self.app.targets.refresh()
        self.assertNotIn(TOKEN, json.dumps(self.call("GET", "/api/targets")[1]) + json.dumps(state))

    def test_send_returns_reply_and_usage(self):
        code, r = self.call("POST", "/api/send", {"target": "guard", "model": "tiny", "prompt": "hi"})
        self.assertEqual(code, 200)
        self.assertEqual(r["reply"], "hello back")
        self.assertEqual((r["entry"]["prompt_tokens"], r["entry"]["completion_tokens"]), (5, 7))
        _, act = self.call("GET", "/api/activity")
        self.assertEqual(act["entries"][0]["target"], "Guard")

    def test_activity_reads_guard_log_and_tolerates_missing(self):
        self.assertFalse(self.call("GET", "/api/activity")[1]["guard_log"])
        self.log.write_text(json.dumps({"time": "2026-11-18T10:00:00", "path": "/v1/chat/completions", "status": 200,
                                        "model": "m", "prompt_tokens": 3, "completion_tokens": 4, "prompt": "x" * 200}) + "\nnot json\n")
        _, act = self.call("GET", "/api/activity")
        self.assertTrue(act["guard_log"])
        self.assertLessEqual(len(act["entries"][0]["prompt"]), 80)
        self.assertEqual(act["totals"]["Guard"]["completion_tokens"], 4)


class TestSteps(SiteCase):
    def test_upload_stores_file_and_rejects_bad_input(self):
        code, st = self.upload("start-revision", "shot.png", PNG)
        self.assertEqual(code, 200)
        stored = st["files"][0]["name"]
        self.assertTrue((Path(self.tmp.name) / "runs/t-run/files/start-revision" / stored).is_file())
        self.assertEqual(self.upload("start-revision", "../../evil.png", PNG)[0], 200)
        self.assertNotIn("..", self.call("GET", "/api/state")[1]["sections"][0]["steps"][0]["files"][1]["name"])
        self.assertEqual(self.upload("start-revision", "a.png", b"not an image")[0], 400)
        self.assertEqual(self.upload("start-revision", "a.txt", PNG)[0], 400)
        self.assertEqual(self.upload("no-such-step", "a.png", PNG)[0], 404)

    def test_delete_rejects_traversal(self):
        self.assertEqual(self.call("DELETE", "/api/step/start-revision/file/..%2F..%2Fstate.json")[0], 400)
        self.assertEqual(self.call("DELETE", "/api/step/start-revision/file/abc.png")[0], 400)

    def test_pass_bug_wrong_need_screenshot_and_observed(self):
        sid = "start-revision"
        for outcome in ("pass", "bug", "wrong"):
            self.assertEqual(self.post(sid, outcome=outcome, observed="x", problem="p")[0], 400, outcome)
        self.upload(sid, "a.png", PNG)
        for outcome in ("pass", "bug", "wrong"):
            self.assertEqual(self.post(sid, outcome=outcome, observed="  ", problem="p")[0], 400, outcome)
        self.assertEqual(self.post(sid, outcome="pass", observed="ok")[0], 200)

    def test_bug_and_wrong_need_problem(self):
        sid = "start-revision"
        self.upload(sid, "a.png", PNG)
        for outcome in ("bug", "wrong"):
            self.assertEqual(self.post(sid, outcome=outcome, observed="saw it", problem="")[0], 400, outcome)
            code, st = self.post(sid, outcome=outcome, observed="saw it", problem="steps to reproduce")
            self.assertEqual((code, st["outcome"], st["problem"]), (200, outcome, "steps to reproduce"))

    def test_blocked_and_na_need_reason(self):
        sid = "start-ready"
        for outcome in ("blocked", "n/a"):
            self.assertEqual(self.post(sid, outcome=outcome, reason="")[0], 400)
            self.assertEqual(self.post(sid, outcome=outcome, reason="stack down", problem="slow start")[0], 200)
            self.post(sid, outcome="todo", reason="")

    def test_unknown_outcome_and_output_type_rejected(self):
        self.assertEqual(self.post("start-ready", outcome="done")[0], 400)
        self.assertEqual(self.post("start-ready", outcome="todo", output_type="screenshot of vibes")[0], 400)
        self.assertEqual(self.post("start-ready", outcome="todo", output_type="log line")[0], 200)

    def test_removing_last_screenshot_resets_evidence_outcome(self):
        sid = "start-revision"
        name = self.upload(sid, "a.png", PNG)[1]["files"][0]["name"]
        self.post(sid, outcome="pass", observed="ok")
        _, st = self.call("DELETE", f"/api/step/{sid}/file/{name}")
        self.assertEqual(st["outcome"], "todo")

    def test_kali_steps_counted_as_expected_open(self):
        _, state = self.call("GET", "/api/state")
        steps = [s for sec in state["sections"] for s in sec["steps"]]
        self.assertEqual(state["progress"]["kali_open"], sum(1 for s in steps if s["kali"]))
        self.assertEqual(state["summary"]["todo"], state["summary"]["total"])
        self.assertGreater(state["progress"]["kali_open"], 0)


class TestExport(SiteCase):
    def test_export_writes_reports_without_token(self):
        sid = "start-revision"
        self.upload(sid, "a.png", PNG)
        self.post(sid, outcome="wrong", observed=f"seen {TOKEN} on screen", problem="header slow")
        self.call("POST", "/api/send", {"target": "guard", "model": "tiny", "prompt": "hi " + TOKEN})
        code, r = self.call("POST", "/api/export")
        self.assertEqual(code, 200)
        folder = Path(r["folder"])
        self.assertTrue((folder / "report.html").is_file())
        self.assertTrue((folder / "report.md").is_file())
        self.assertIn("header slow", (folder / "report.md").read_text())
        self.assertIn("Problems found", (folder / "report.html").read_text())
        self.assertTrue(Path(r["zip"]).is_file())
        for p in folder.rglob("*"):
            if p.is_file() and p.name != "state.json" and p.suffix in (".md", ".html"):
                self.assertNotIn(TOKEN, p.read_text())
        self.assertNotIn(TOKEN.encode(), Path(r["zip"]).read_bytes())


class TestRunJson(SiteCase):
    def fill(self):
        for sid, outcome, extra in (("start-revision", "pass", {}), ("start-operators", "bug", {"problem": "crash"}),
                                    ("start-ready", "wrong", {"problem": "differs"})):
            self.upload(sid, "a.png", PNG)
            self.post(sid, outcome=outcome, observed=f"saw {TOKEN}", output_type="UI screen", **extra)
        self.post("start-offline", outcome="n/a", reason="Kali run")
        self.post("start-recording", outcome="blocked", reason="no recorder")

    def test_run_json_shape_summary_and_passed_mapping(self):
        self.fill()
        code, r = self.call("GET", "/api/run.json")
        self.assertEqual(code, 200)
        self.assertEqual(set(r), {"run", "summary", "steps"})
        for key in ("id", "started_at", "exported_at", "revision", "clean", "host_os", "operators", "targets"):
            self.assertIn(key, r["run"])
        self.assertEqual(set(r["run"]["targets"][0]), {"name", "base_url", "status", "models"})
        total = r["summary"]["total"]
        self.assertEqual(r["summary"], {"pass": 1, "bug": 1, "wrong": 1, "blocked": 1, "n/a": 1, "todo": total - 5, "total": total})
        by = {s["id"]: s for s in r["steps"]}
        self.assertEqual(len(r["steps"]), total)
        self.assertEqual([by[i]["passed"] for i in ("start-revision", "start-operators", "start-ready", "start-offline", "disc-csv")],
                         [True, False, False, None, None])
        for key in ("id", "section", "title", "team", "proves", "kali_run", "expected", "outcome", "passed", "output_type",
                    "observed", "problem", "screenshots", "updated_at"):
            self.assertIn(key, by["start-revision"])
        self.assertTrue(by["start-offline"]["kali_run"])
        self.assertRegex(by["start-revision"]["screenshots"][0], r"^images/start-revision-[a-f0-9]{12}\.png$")

    def test_export_writes_run_json_without_token(self):
        self.fill()
        _, r = self.call("POST", "/api/export")
        path = Path(r["run_json"])
        self.assertEqual(path, Path(r["folder"]) / "run.json")
        data = json.loads(path.read_text())
        self.assertEqual(data["summary"]["bug"], 1)
        self.assertNotIn(TOKEN, path.read_text())
        self.assertNotIn(TOKEN, self.urlread("/api/run.json"))
        for shot in data["steps"][0]["screenshots"]:
            self.assertTrue((Path(r["folder"]) / shot).is_file())

    def test_run_json_download_header(self):
        with urllib.request.urlopen(self.base + "/api/run.json") as resp:
            self.assertIn("attachment", resp.headers["Content-Disposition"])

    def urlread(self, path):
        with urllib.request.urlopen(self.base + path) as resp:
            return resp.read().decode()


class TestStatic(SiteCase):
    def test_pages_served(self):
        for path in ("/", "/run", "/tracker", "/app.js", "/style.css"):
            with urllib.request.urlopen(self.base + path) as r:
                self.assertEqual(r.status, 200)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base + "/server.py")


if __name__ == "__main__":
    unittest.main()
