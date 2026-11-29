"""GitHub access for the tracker: a fake `gh` on PATH, no network, no real account."""
import os
os.environ.setdefault("PS_REDIS", "off")
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import tracker.tracker as tracker  # noqa: E402


def fake_gh(directory: Path, body: str) -> None:
    path = directory / "gh"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.old = {k: os.environ.get(k) for k in ("PATH", "TRACKER_REPO")}
        os.environ["PATH"] = str(self.dir)  # only the fake gh is visible
        os.environ.pop("TRACKER_REPO", None)

    def tearDown(self):
        for k, v in self.old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def test_missing_gh_says_how_to_install_it(self):
        checks = tracker.doctor()
        self.assertEqual([c[:2] for c in checks], [("gh installed", False)])
        self.assertIn("cli.github.com", checks[0][2])
        with self.assertRaises(RuntimeError) as ctx:
            tracker._gh(["issue", "list"], "issue list")
        self.assertIn("not installed", str(ctx.exception))

    def test_signed_out_says_to_log_in(self):
        fake_gh(self.dir, 'case "$1" in --version) echo "gh version 9.9.9";; *) echo "To get started with GitHub CLI, please run:  gh auth login" >&2; exit 4;; esac')
        checks = tracker.doctor()
        self.assertEqual(checks[-1][:2], ("gh signed in", False))
        self.assertIn("gh auth login", checks[-1][2])

    def test_no_repo_access_names_the_repo_and_the_fix(self):
        fake_gh(self.dir, 'case "$1 $2" in "--version "*) echo "gh version 9.9.9";; "api user") echo someone;; *) echo "gh: Not Found (HTTP 404)" >&2; exit 1;; esac')
        checks = tracker.doctor()
        name, ok, detail = checks[-1]
        self.assertFalse(ok)
        self.assertIn(tracker.config()["repo"], name)
        self.assertIn("collaborator", detail)
        self.assertIn("TRACKER_REPO", detail)

    def test_everything_works_for_any_account(self):
        fake_gh(self.dir, 'case "$1 $2" in "--version "*) echo "gh version 9.9.9";; "api user") echo newperson;; *) echo owner/name;; esac')
        checks = tracker.doctor()
        self.assertEqual(len(checks), 3)
        self.assertTrue(all(ok for _, ok, _ in checks))
        self.assertIn("newperson", checks[1][2])

    def test_repo_can_be_overridden_and_is_validated(self):
        os.environ["TRACKER_REPO"] = "someone/else"
        self.assertEqual(tracker.config()["repo"], "someone/else")
        os.environ["TRACKER_REPO"] = "not a repo"
        with self.assertRaises(RuntimeError):
            tracker.config()

    def test_people_come_from_config_and_unknown_logins_pass_through(self):
        self.assertEqual(tracker.PEOPLE.get("not-in-the-map", "not-in-the-map"), "not-in-the-map")


if __name__ == "__main__":
    unittest.main()
