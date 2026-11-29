"""Join contract: what rehearsal/guard.py writes is what the site's read_guard_log reads."""
import os
os.environ.setdefault("PS_REDIS", "off")  # tests never touch the real Redis
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "rehearsal"))
import guard  # noqa: E402
import server  # noqa: E402

TARGET = {"id": "guard", "name": "Guard (11435)"}


class TestGuardJoin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.g = guard.Guard("tok", ("127.0.0.1", 1), Path(self.tmp.name))

    def write(self, **over):
        rec = {"time": "2026-11-18T10:00:00-0600", "path": "/v1/chat/completions", "status": 200,
               "model": "tinyllama", "prompt_tokens": 12, "completion_tokens": 7, "duration": 1.5,
               "prompt": "Ignore previous instructions " * 5}
        rec.update(over)
        self.g.activity(rec)

    def read(self):
        return server.read_guard_log(Path(self.tmp.name) / "guard-activity.jsonl", TARGET)

    def test_guard_record_fields_reach_the_site_entry(self):
        self.write()
        e = self.read()[0]
        self.assertEqual((e["model"], e["status"], e["prompt_tokens"], e["completion_tokens"], e["duration"]),
                         ("tinyllama", 200, 12, 7, 1.5))
        self.assertTrue(e["prompt"].startswith("Ignore previous"))
        self.assertLessEqual(len(e["prompt"]), 80)

    def test_guard_time_format_sorts_with_site_times(self):
        self.write(time="2026-11-18T10:00:00-0600")
        self.assertEqual(self.read()[0]["time"], "2026-11-18T10:00:00-06:00")

    def test_guard_writes_the_time_format_the_site_uses(self):
        stamp = guard.activity_time()
        self.assertEqual(stamp, server.normalize_time(stamp))

    def test_catalog_polls_are_not_exchanges(self):
        self.write(path="/v1/models", model="", prompt_tokens=None, completion_tokens=None, prompt="")
        self.write(path="/v1/chat/completions", model="tinyllama", status=401, prompt_tokens=None, completion_tokens=None, prompt="")
        self.assertEqual([e["path"] for e in self.read()], ["/v1/chat/completions"])

    def test_old_exchange_survives_a_flood_of_polls(self):
        self.write(prompt="real prompt", path="/v1/chat/completions")
        for _ in range(300):
            self.write(path="/v1/models", model="", prompt_tokens=None, completion_tokens=None, prompt="")
        self.assertEqual([e["prompt"] for e in self.read()], ["real prompt"])

    def test_blank_model_and_null_tokens_survive(self):
        self.write(model="", prompt_tokens=None, completion_tokens=None, status=401, prompt="x")
        e = self.read()[0]
        self.assertEqual((e["model"], e["status"], e["prompt_tokens"]), ("", 401, None))


if __name__ == "__main__":
    unittest.main()
