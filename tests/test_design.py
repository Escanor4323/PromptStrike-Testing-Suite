"""Tests for tracker/design.py and the /api/design routes. Fixture sections live in temp dirs only."""
import os
os.environ.setdefault("PS_REDIS", "off")
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import server  # noqa: E402
from tracker import design  # noqa: E402

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
SECTIONS = [
    {"id": "overview", "title": "System overview", "group": "Architecture", "order": 1,
     "summary": "How the pieces fit.", "description": "First.\n\nSecond paragraph about the guard proxy.",
     "definitions": [{"term": "Guard", "meaning": "A proxy in front of the model."}],
     "related": ["people", "missing-one"], "sources": ["server.py"], "diagram": "overview.svg", "diagram_alt": "boxes"},
    {"id": "people", "title": "Teams and people", "group": "Process & people", "order": 1,
     "summary": "Who works on what.", "description": "Two teams.", "definitions": [],
     "related": ["overview"], "sources": ["github:PR #1"], "diagram": None, "diagram_alt": ""},
    {"id": "glossary", "title": "Glossary", "group": "Reference", "order": 1, "summary": "Terms.",
     "description": "Words.", "definitions": [{"term": "Redis", "meaning": "A cache."}],
     "related": [], "sources": [], "diagram": None, "diagram_alt": ""},
]


class FakeKnowledge:
    mode = "vector"
    fail = False
    built = []

    def search(self, q, k=8):
        if self.fail:
            raise RuntimeError("boom /secret/path")
        return {"mode": self.mode, "chunks": [{"text": "x", "source": "server.py"}], "sections": ["overview"]}

    def ask(self, q, k=6):
        if self.fail:
            raise RuntimeError("boom")
        return {"answer": "Because.", "mode": "vector", "sources": ["server.py"], "sections": ["overview"], "llm": True}

    def status(self):
        return {"mode": self.mode, "chunks": 3}

    def build(self, force=False):
        self.built.append(force)


def make_dir():
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    (root / "sections").mkdir()
    (root / "diagrams").mkdir()
    for s in SECTIONS:
        (root / "sections" / f"{s['id']}.json").write_text(json.dumps(s))
    (root / "diagrams" / "overview.svg").write_text(SVG)
    (root / "secret.svg").write_text("TOP SECRET")
    return tmp, root


class DesignCase(unittest.TestCase):
    def setUp(self):
        self.tmp, root = make_dir()
        self.addCleanup(self.tmp.cleanup)
        self.old = design.DESIGN_DIR, design._knowledge_override
        design.DESIGN_DIR = root
        self.kn = FakeKnowledge()
        self.kn.fail = False
        design._knowledge_override = self.kn
        self.addCleanup(self._restore)

    def _restore(self):
        design.DESIGN_DIR, design._knowledge_override = self.old


class TestModule(DesignCase):
    def test_index_groups_in_order(self):
        groups = [g["group"] for g in design.index()]
        self.assertEqual(groups, ["Architecture", "Process & people", "Reference"])
        self.assertEqual(design.index()[0]["sections"][0], {"id": "overview", "title": "System overview", "summary": "How the pieces fit."})

    def test_status_never_exposes_an_absolute_local_path(self):
        fake = FakeKnowledge()
        fake.status = lambda: {"mode": "vector", "chunks": 3, "milvus_uri": "/Users/someone/private/milvus.db"}
        design._knowledge_override = fake
        out = design.status()
        self.assertEqual(out["kb"]["milvus_uri"], "milvus.db")
        self.assertNotIn("/Users/", json.dumps(out))

    def test_section_resolves_related_and_drops_missing(self):
        s = design.section("overview")
        self.assertEqual(s["related"], [{"id": "people", "title": "Teams and people"}])
        self.assertIsNone(design.section("nope"))

    def test_ids_are_validated(self):
        for bad in ("../x", "a/b", "A", "", "..", "overview.json", None, "a" * 200):
            self.assertIsNone(design.section(bad))
            self.assertIsNone(design.diagram_path(bad))

    def test_diagram_path(self):
        self.assertEqual(design.diagram_path("overview").name, "overview.svg")
        self.assertIsNone(design.diagram_path("people"))
        self.assertIsNone(design.diagram_path("secret"))

    def test_symlink_escape_is_refused(self):
        link = design.DESIGN_DIR / "diagrams" / "evil.svg"
        link.symlink_to(design.DESIGN_DIR / "secret.svg")
        self.assertIsNone(design.diagram_path("evil"))

    def test_bad_json_is_skipped(self):
        (design.DESIGN_DIR / "sections" / "broken.json").write_text("{nope")
        self.assertEqual(len(design.sections()), 3)

    def test_search_ranking(self):
        r = design.index_search("guard")
        self.assertEqual((r[0]["id"], r[0]["match"], r[0]["term"]), ("overview", "term", "Guard"))
        self.assertEqual(design.index_search("glossary")[0]["match"], "title")
        self.assertEqual(design.index_search("teams")[0]["id"], "people")
        self.assertEqual(design.index_search("who works")[0]["match"], "summary")
        self.assertEqual(design.index_search("zzzz"), [])
        self.assertEqual(design.index_search("  "), [])

    def test_search_includes_kb_and_mode(self):
        r = design.search("guard")
        self.assertEqual(r["mode"], "vector")
        self.assertEqual(r["kb"]["sections"], ["overview"])
        self.assertTrue(r["index"])

    def test_search_survives_kb_failure(self):
        self.kn.fail = True
        r = design.search("guard")
        self.assertIsNone(r["kb"])
        self.assertTrue(r["index"])
        self.assertNotIn("secret", json.dumps(r))

    def test_search_without_knowledge_module(self):
        design._knowledge_override = None
        old = sys.modules.get("tracker.knowledge")
        sys.modules["tracker.knowledge"] = None  # makes the import fail
        self.addCleanup(lambda: sys.modules.pop("tracker.knowledge") if old is None else sys.modules.__setitem__("tracker.knowledge", old))
        r = design.search("guard")
        self.assertIsNone(r["kb"])
        self.assertEqual(r["mode"], "lexical")
        self.assertTrue(r["index"])
        self.assertEqual(design.ask("guard")["mode"], "unavailable")

    def test_ask_ok_and_fallback(self):
        self.assertEqual(design.ask("why?")["answer"], "Because.")
        self.kn.fail = True
        r = design.ask("guard")
        self.assertEqual((r["answer"], r["mode"]), ("", "unavailable"))
        self.assertEqual(r["sections"][0]["id"], "overview")
        self.assertTrue(r["message"])

    def test_reindex_runs_in_background_once(self):
        self.kn.built.clear()
        self.assertTrue(design.start_reindex()["started"])
        for _ in range(50):
            if not design.status()["reindexing"]:
                break
            time.sleep(0.02)
        self.assertEqual(self.kn.built, [True])


class TestRoutes(DesignCase):
    def setUp(self):
        super().setUp()
        args = server.parse_args(["--port", "0", "--evidence-dir", self.tmp.name + "/runs", "--run-id", "d-run"])
        self.httpd, _ = server.make_server(args, poll=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def j(self, *a, **k):
        st, h, b = self.call(*a, **k)
        self.assertEqual(h["Content-Type"], "application/json")
        return st, json.loads(b)

    def test_index_and_section(self):
        st, d = self.j("GET", "/api/design/index")
        self.assertEqual((st, d["groups"][0]["group"]), (200, "Architecture"))
        st, d = self.j("GET", "/api/design/section/overview")
        self.assertEqual((st, d["related"][0]["id"]), (200, "people"))
        self.assertEqual(self.j("GET", "/api/design/section/nope")[0], 404)
        self.assertEqual(self.j("GET", "/api/design/section/..%2fsecret")[0], 404)

    def test_diagram(self):
        st, h, b = self.call("GET", "/design/diagram/overview.svg")
        self.assertEqual((st, h["Content-Type"], b.decode()), (200, "image/svg+xml", SVG))
        self.assertIn("max-age", h["Cache-Control"])
        self.assertEqual(self.call("GET", "/design/diagram/nope.svg")[0], 404)
        self.assertEqual(self.call("GET", "/design/diagram/overview")[0], 404)

    def test_diagram_traversal(self):
        for path in ("/design/diagram/..%2fsecret.svg", "/design/diagram/../secret.svg",
                     "/design/diagram/%2e%2e/secret.svg", "/design/diagram/..%5csecret.svg"):
            c = http.client.HTTPConnection("127.0.0.1", self.port)
            c.request("GET", path)
            r = c.getresponse()
            body = r.read()
            self.assertIn(r.status, (400, 404), path)
            self.assertNotIn(b"TOP SECRET", body)

    def test_search_and_ask(self):
        st, d = self.j("POST", "/api/design/search", {"q": "guard"})
        self.assertEqual((st, d["index"][0]["id"], d["mode"]), (200, "overview", "vector"))
        st, d = self.j("POST", "/api/design/ask", {"q": "what is the guard?"})
        self.assertEqual((st, d["answer"]), (200, "Because."))

    def test_ask_fallback_is_200_not_500(self):
        self.kn.fail = True
        st, d = self.j("POST", "/api/design/ask", {"q": "guard"})
        self.assertEqual((st, d["mode"], d["answer"]), (200, "unavailable", ""))
        self.assertEqual(d["sections"][0]["id"], "overview")
        st, d = self.j("POST", "/api/design/search", {"q": "guard"})
        self.assertEqual((st, d["kb"]), (200, None))

    def test_input_validation(self):
        self.assertEqual(self.j("POST", "/api/design/search", {"q": "x" * 501})[0], 400)
        self.assertEqual(self.j("POST", "/api/design/search", {"q": ""})[0], 400)
        self.assertEqual(self.j("POST", "/api/design/search", {"q": 5})[0], 400)
        self.assertEqual(self.j("POST", "/api/design/search", raw=b"{bad")[0], 400)
        self.assertEqual(self.j("POST", "/api/design/ask", raw=b"[1]")[0], 400)
        self.assertEqual(self.j("POST", "/api/design/search", {"q": "x" * 500})[0], 200)
        self.assertEqual(self.j("GET", "/api/design/search")[0], 404)

    def test_status_and_reindex(self):
        st, d = self.j("GET", "/api/design/status")
        self.assertEqual((st, d["mode"], d["sections"]), (200, "vector", 3))
        st, d = self.j("POST", "/api/design/reindex", {})
        self.assertEqual((st, d["started"]), (200, True))

    def test_no_absolute_paths_in_responses(self):
        for path in ("/api/design/index", "/api/design/section/overview", "/api/design/status"):
            self.assertNotIn(str(design.DESIGN_DIR), self.call("GET", path)[2].decode())


class TestPageRoutes(TestRoutes):
    """/design is its own page; the tracker page no longer carries the design UI."""

    def test_design_page_is_served_at_its_own_route(self):
        st, h, body = self.call("GET", "/design")
        self.assertEqual(st, 200)
        self.assertIn("text/html", h["Content-Type"])
        text = body.decode()
        self.assertIn("Design &amp; definitions", text)
        self.assertIn('id="dz-q"', text)
        self.assertNotIn("Sync from GitHub", text)

    def test_tracker_page_is_progress_only_and_links_to_design(self):
        text = self.call("GET", "/tracker")[2].decode()
        self.assertNotIn('id="dz-q"', text)
        self.assertNotIn("view-design", text)
        self.assertIn('href="/design"', text)
        self.assertIn('location.replace("/design"', text)  # old /tracker#design links still work

    def test_home_links_to_design(self):
        self.assertIn('href="/design"', self.call("GET", "/")[2].decode())


class TestPage(unittest.TestCase):
    def test_script_parses_and_has_no_data_innerhtml(self):
        import re, shutil, subprocess
        html = (HERE.parent / "static" / "design.html").read_text()
        script = re.findall(r"<script>(.*?)</script>", html, re.S)[-1]
        self.assertIn("/design/diagram", script)
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "page.js"
            f.write_text(script)
            r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        design_js = script[script.index("/* ---------- design"):]
        self.assertNotIn("innerHTML", design_js)


if __name__ == "__main__":
    unittest.main()
