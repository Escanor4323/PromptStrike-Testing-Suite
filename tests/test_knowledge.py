"""Offline tests for tracker/knowledge.py (lexical backend, fakes, no network)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tracker"))
os.environ["PS_KNOWLEDGE_BACKEND"] = "lexical"
import knowledge as kb  # noqa: E402


class FakeEmbedder:
    """Deterministic bag-of-keywords embedder (8 dims)."""
    name = "fake"
    WORDS = ["garak", "heartbeat", "reaper", "ctd", "docker", "owner", "stale", "test"]

    def encode(self, texts):
        out = []
        for t in texts:
            low = t.lower()
            out.append([float(low.count(w)) + 0.01 for w in self.WORDS])
        return out


def make_project(root: Path):
    (root / "docs").mkdir(parents=True)
    (root / "README.md").write_text("# PromptStrike\nA red team suite for LLM targets.\n")
    (root / "docs" / "reaper.md").write_text(
        "# Reaper\n\nThe stale heartbeat reaper marks a job failed when its heartbeat "
        "is older than 60 seconds.\n\n" + ("Filler paragraph about nothing. " * 80))
    (root / ".env").write_text("SECRET=abc\n")
    (root / "docs" / "big.md").write_text("x" * 500_000)
    (root / "docs" / "bin.md").write_bytes(b"\x00\x01\x02binary")


def make_tracker(root: Path):
    root.mkdir(parents=True)
    (root / "config.json").write_text(json.dumps(
        {"events": [{"date": "2026-11-17", "lane": "Process", "text": "CTD-001 landed"}]}))
    (root / "state.json").write_text(json.dumps({"items": [
        {"number": 7, "id": "GARAK-04", "title": "Catalog review", "state": "open",
         "team": "T1", "assignees": ["alice"], "work": {"status": "doing", "prs": []}}]}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        make_project(t / "proj")
        make_tracker(t / "tracker")
        (t / "sections").mkdir()
        (t / "sections" / "s1.json").write_text(json.dumps({
            "id": "garak-run", "title": "How a Garak run works",
            "summary": "Garak probes are launched in a container.",
            "description": "The runner starts garak and parses JSONL.",
            "definitions": [{"term": "CTD-004", "meaning": "Cross team decision four about heartbeats."}]}))
        self.env = {"PROJECT_REPO": str(t / "proj"), "KB_TRACKER_DIR": str(t / "tracker"),
                    "KB_SECTIONS_DIR": str(t / "sections"), "KB_INDEX_DIR": str(t / "idx"),
                    "PS_KNOWLEDGE_BACKEND": "lexical", "OLLAMA_URL": "http://127.0.0.1:9"}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        kb.reset()

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        kb.reset()
        self.tmp.cleanup()


class ChunkTests(unittest.TestCase):
    def test_short_text_single_chunk(self):
        self.assertEqual(kb.chunk_text("hello world"), ["hello world"])

    def test_long_text_overlaps_and_bounded(self):
        text = " ".join(f"word{i}" for i in range(600))
        parts = kb.chunk_text(text, size=800, overlap=100)
        self.assertGreater(len(parts), 3)
        self.assertTrue(all(len(p) <= 900 for p in parts))
        self.assertIn(parts[0].split()[-1], parts[1])

    def test_empty(self):
        self.assertEqual(kb.chunk_text("  \n "), [])


class Bm25Tests(unittest.TestCase):
    def test_identifier_tokens_match(self):
        docs = ["CTD-004 defines the heartbeat", "unrelated text about pizza", "CTD-001 other"]
        bm = kb.BM25(docs)
        ranked = bm.rank("what is CTD-004", 3)
        self.assertEqual(ranked[0][0], 0)

    def test_no_match_returns_empty(self):
        self.assertEqual(kb.BM25(["alpha beta"]).rank("zzz", 3), [])


class CorpusTests(Base):
    def test_corpus_kinds_and_safety(self):
        chunks = kb.build_corpus()
        kinds = {c["kind"] for c in chunks}
        self.assertTrue({"design", "definition", "doc", "tracker"} <= kinds)
        sources = " ".join(c["source"] for c in chunks)
        self.assertNotIn(".env", sources)
        self.assertNotIn("big.md", sources)
        self.assertNotIn("bin.md", sources)
        self.assertNotIn("SECRET", " ".join(c["text"] for c in chunks))
        for c in chunks:
            self.assertEqual(set(c), {"id", "text", "source", "kind", "section_id", "title"})

    def test_definition_chunk_has_section(self):
        d = [c for c in kb.build_corpus() if c["kind"] == "definition"]
        self.assertEqual(d[0]["section_id"], "garak-run")
        self.assertTrue(d[0]["text"].startswith("CTD-004: "))

    def test_missing_sections_dir(self):
        os.environ["KB_SECTIONS_DIR"] = str(Path(self.tmp.name) / "nope")
        self.assertTrue(kb.build_corpus())

    def test_bad_section_json_skipped(self):
        (Path(self.tmp.name) / "sections" / "bad.json").write_text("{nope")
        self.assertTrue(kb.build_corpus())

    def test_git_ref_and_history(self):
        p = Path(self.tmp.name) / "proj"
        env = dict(os.environ, GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@b.c",
                   GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@b.c")
        for cmd in (["init", "-q"], ["add", "README.md", "docs/reaper.md", ".env"],
                    ["commit", "-q", "-m", "Add reaper docs for heartbeat"]):
            subprocess.run(["git", "-C", str(p)] + cmd, check=True, env=env)
        chunks = kb.build_corpus()
        hist = [c for c in chunks if c["kind"] == "history"]
        self.assertTrue(any("Add reaper docs" in c["text"] for c in hist))
        self.assertFalse(any(c["source"].endswith(".env") for c in chunks))


class SearchTests(Base):
    def test_lazy_build_and_search(self):
        r = kb.search("stale heartbeat reaper")
        self.assertEqual(r["mode"], "lexical")
        self.assertTrue(any("reaper" in c["text"].lower() for c in r["chunks"][:3]))
        self.assertEqual(set(r["chunks"][0]),
                         {"text", "source", "kind", "section_id", "title", "score"})

    def test_sections_ranked(self):
        r = kb.search("what is CTD-004")
        self.assertEqual(r["sections"][0], "garak-run")
        self.assertLessEqual(len(r["sections"]), 5)

    def test_tracker_item_found(self):
        r = kb.search("who owns GARAK-04")
        self.assertTrue(any("alice" in c["text"] for c in r["chunks"][:3]))

    def test_build_and_status(self):
        out = kb.build()
        self.assertEqual(out["mode"], "lexical")
        self.assertGreater(out["chunks"], 0)
        st = kb.status()
        self.assertEqual(st["mode"], "lexical")
        self.assertEqual(st["chunks"], out["chunks"])
        self.assertIsNotNone(st["built_at"])
        self.assertFalse(st["llm_available"])

    def test_empty_query(self):
        self.assertEqual(kb.search("  ")["chunks"], [])

    def test_reload_from_disk(self):
        kb.build()
        kb.reset(keep_disk=True)
        self.assertGreater(kb.status()["chunks"], 0)

    def test_hybrid_fusion_with_fake_vectors(self):
        # fake vector search backend: prefers chunk containing 'docker'
        chunks = kb.build_corpus()
        bm = kb.BM25([c["text"] for c in chunks])
        want = next(i for i, c in enumerate(chunks) if "heartbeat" in c["text"].lower())
        fused = kb.rrf([[(want, 1.0)], [(want, 0.5), (0, 0.4)]], 5)
        self.assertEqual(fused[0][0], want)
        self.assertIsNotNone(bm)


class MilvusTests(Base):
    def test_milvus_lite_roundtrip_with_fake_embedder(self):
        try:
            import pymilvus  # noqa: F401
            import milvus_lite  # noqa: F401
        except Exception:
            self.skipTest("milvus lite not installed")
        os.environ["PS_KNOWLEDGE_BACKEND"] = "auto"
        kb.set_embedder(FakeEmbedder())
        try:
            out = kb.build(force=True)
            self.assertEqual(out["mode"], "milvus+vector")
            r = kb.search("heartbeat reaper")
            self.assertEqual(r["mode"], "milvus+vector")
            self.assertIn("heartbeat", r["chunks"][0]["text"].lower())
        finally:
            kb.reset()


class AskTests(Base):
    def test_extractive_when_ollama_down(self):
        a = kb.ask("what is the stale heartbeat reaper")
        self.assertEqual(a["mode"], "extractive")
        self.assertIsNone(a["llm"])
        self.assertIn("heartbeat", a["answer"].lower())
        self.assertTrue(a["sources"])
        self.assertEqual(set(a["sources"][0]), {"source", "section_id", "title", "kind"})

    def test_llm_mode_with_stub(self):
        seen = {}

        def fake(prompt, model):
            seen["prompt"] = prompt
            return "It marks stale jobs failed [1]."
        old = kb._llm_generate, kb._pick_model
        kb._llm_generate, kb._pick_model = fake, lambda: "stub:1b"
        try:
            a = kb.ask("what is CTD-004")
        finally:
            kb._llm_generate, kb._pick_model = old
        self.assertEqual(a["mode"], "llm")
        self.assertEqual(a["llm"], "stub:1b")
        self.assertIn("[1]", seen["prompt"])
        self.assertIn("ONLY", seen["prompt"])
        self.assertIn("garak-run", a["sections"])

    def test_empty_llm_answer_falls_back(self):
        old = kb._llm_generate, kb._pick_model
        kb._llm_generate, kb._pick_model = (lambda p, m: "  "), (lambda: "stub:1b")
        try:
            a = kb.ask("what is CTD-004")
        finally:
            kb._llm_generate, kb._pick_model = old
        self.assertEqual(a["mode"], "extractive")

    def test_echoed_context_falls_back(self):
        old = kb._llm_generate, kb._pick_model
        kb._llm_generate = lambda p, m: "[1] (design/sections/s1.json) CTD-004: copy"
        kb._pick_model = lambda: "stub:1b"
        try:
            a = kb.ask("what is CTD-004")
        finally:
            kb._llm_generate, kb._pick_model = old
        self.assertEqual(a["mode"], "extractive")

    def test_pick_model_skips_embedding_models(self):
        tags = {"models": [{"name": "nomic-embed-text:latest"}, {"name": "smollm2:360m"}]}
        self.assertEqual(kb.choose_model(tags, "qwen2.5:0.5b"), "smollm2:360m")
        self.assertEqual(kb.choose_model(tags, "smollm2:360m"), "smollm2:360m")
        self.assertIsNone(kb.choose_model({"models": [{"name": "bge-m3"}]}, "x"))


if __name__ == "__main__":
    unittest.main()
