"""Run state survives a restart: reopened from Redis when it is up, from disk when it is not."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("PS_REDIS", "off")
import kv  # noqa: E402
import server  # noqa: E402


def make_store(evidence, *extra):
    args = server.parse_args(["--evidence-dir", evidence, "--token-file", "", *extra])
    return server.Store(server.Config(args))


class Persistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.evidence = str(Path(self.tmp.name) / "runs")
        self.first_sid = sorted(server.Config(server.parse_args(["--evidence-dir", self.evidence, "--token-file", ""])).step_ids)[0]

    def tearDown(self):
        self.tmp.cleanup()

    def _restart_keeps_state(self):
        store = make_store(self.evidence, "--run-id", "persist-a")
        store.update(self.first_sid, {"outcome": "blocked", "reason": "no VM today"})
        again = make_store(self.evidence)  # no --run-id: reopens the last run
        self.assertEqual(again.cfg.run_id, "persist-a")
        self.assertEqual(again.state["steps"][self.first_sid]["reason"], "no VM today")
        fresh = make_store(self.evidence, "--new-run")
        self.assertNotEqual(fresh.cfg.run_id, "persist-a")

    def test_restart_from_disk_when_redis_is_off(self):
        old = os.environ.get("PS_REDIS")
        os.environ["PS_REDIS"] = "off"
        try:
            self._restart_keeps_state()
        finally:
            os.environ.pop("PS_REDIS") if old is None else os.environ.__setitem__("PS_REDIS", old)

    def test_restart_from_redis_even_without_the_disk_copy(self):
        old = os.environ.get("PS_REDIS")
        os.environ["PS_REDIS"] = "127.0.0.1:6379"
        try:
            if not kv.available():
                self.skipTest("Redis not running")
            self._redis_case()
        finally:
            os.environ.pop("PS_REDIS") if old is None else os.environ.__setitem__("PS_REDIS", old)

    def _redis_case(self):
        store = make_store(self.evidence, "--run-id", "persist-b")
        store.update(self.first_sid, {"outcome": "n/a", "reason": "rehearsal only"})
        (store.cfg.run_dir / "state.json").unlink()
        again = make_store(self.evidence)
        self.assertEqual(again.cfg.run_id, "persist-b")
        self.assertEqual(again.state["steps"][self.first_sid]["outcome"], "n/a")
        kv.command("DEL", store.key, store.cfg.kv_ns + ":last_run")


if __name__ == "__main__":
    unittest.main()
