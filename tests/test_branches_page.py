"""Static checks for the Branches section of static/tracker.html (no browser, no network)."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "static" / "tracker.html"
NODE = shutil.which("node")


def scripts():
    html = PAGE.read_text()
    return html, re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S)


def branch_js():
    return "\n".join(body for attrs, body in scripts()[1] if re.search(r'id="branch-(layout|ui)"', attrs))


class BranchesPageTests(unittest.TestCase):
    def test_section_and_header_link(self):
        html, _ = scripts()
        self.assertIn('id="branches"', html)
        self.assertIn('href="#branches"', html)
        self.assertIn('href="/design"', html)
        self.assertIn('id="btip"', html)
        self.assertIn('<div class="tip" id="tip" hidden>', html)

    def test_branch_js_is_present_and_safe(self):
        js = branch_js()
        self.assertIn("function treeLayout", js)
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertNotIn("document.write", js)
        self.assertIn('rel: "noopener noreferrer"', js)
        self.assertIn("pointer-events: all", PAGE.read_text())  # full-row hit target
        self.assertIn('open: new Set(["open-pr", "draft-pr", "nopr"])', js)  # merged/closed groups start collapsed
        self.assertNotIn("br-axis", PAGE.read_text())  # no time axis

    @unittest.skipUnless(NODE, "node not installed")
    def test_scripts_parse(self):
        for i, (_, body) in enumerate(scripts()[1]):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(body)
            r = subprocess.run([NODE, "--check", f.name], capture_output=True, text=True)
            Path(f.name).unlink()
            self.assertEqual(r.returncode, 0, f"script block {i}: {r.stderr}")

    @unittest.skipUnless(NODE, "node not installed")
    def test_tree_layout(self):
        layout = next(b for a, b in scripts()[1] if 'id="branch-layout"' in a)
        now = 1_800_000_000_000
        iso = lambda d: datetime.fromtimestamp((now - d * 864e5) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mk = lambda name, st, last, n=2, **k: {"name": name, "state": st, "last_commit_date": iso(last) if last is not None else None,
            "first_commit_date": iso(last + 1) if last is not None else None, "ahead_by": n, "pr": k.get("pr"),
            "commits": [{"sha": "abcdef%d" % i, "date": iso(last + i), "subject": "c%d" % i} for i in range(n)] if last is not None else []}
        branches = [mk("old-open", "open-pr", 9), mk("new-open", "open-pr", 1), mk("d", "draft-pr", 2), mk("s", "stale", 30),
                    mk("m1", "merged", 5, pr={"merged_at": iso(2)}), mk("m2", "merged", 5, pr={"merged_at": iso(4)}), mk("nodate", "no-pr", None)]
        data = {"main": {"sha": "deadbeefcafe", "date": iso(0)}, "base": "main", "branches": branches}
        script = layout + f"""
const D = {json.dumps(data)}, now = {now};
const q = (o) => treeLayout(D, Object.assign({{ width: 300, now }}, o));
const names = (l, k) => l.nodes.filter(n => n.kind === k).map(n => n.id);
const def = q({{ groupOpen: (k) => k === 'open-pr' || k === 'draft-pr' || k === 'nopr' }});
const allOpen = q({{ branchOpen: (n) => n === 'new-open' }});
const empty = treeLayout({{ branches: [] }}, {{ width: 900, now }});
const col = q({{ groupOpen: (k) => k !== 'merged' }});
const hide = q({{ groupShown: (k) => k !== 'draft-pr' }});
console.log(JSON.stringify({{
  rootOnly: empty.nodes.length === 1 && empty.nodes[0].kind === 'root',
  rootX: def.nodes[0].x, groupX: def.nodes[1].x, W: def.W,
  groups: names(def, 'group'), defBranches: names(def, 'branch'), defCommits: names(def, 'commit').length,
  allGroups: names(allOpen, 'group'), merged: names(allOpen, 'branch').filter(x => x.startsWith('b:m')),
  commits: names(allOpen, 'commit'), hideGroups: names(hide, 'group'), collapsedMerged: names(col, 'branch').filter(x => x.startsWith('b:m')), mergedGroupKept: names(col, 'group').includes('g:merged'),
  dates: [def, allOpen].every(l => l.nodes.every(n => typeof n.dateText === 'string' && n.dateText.length > 0)),
  finite: [def, allOpen, empty].every(l => Number.isFinite(l.H) && l.nodes.every(n => Number.isFinite(n.x) && Number.isFinite(n.y)) && l.links.every(k => !/NaN/.test(k.d))),
  links: allOpen.links.length === allOpen.nodes.length - 1, rootDate: def.nodes[0].dateText, mergedSub: allOpen.nodes.find(n => n.id === 'b:m2').dateText,
  yInc: allOpen.nodes.every((n, i, a) => i === 0 || n.y > a[i - 1].y),
  compact: treeLayout({{ branches: Array.from({{ length: 40 }}, (_, i) => ({{ name: 'b' + i, state: 'merged', last_commit_date: D.main.date }})) }}, {{ width: 900, now }}).compact,
  trunc: bgMidTrunc('abcdefghijklmnopqrstuvwxyz', 10), oldYear: btDate(Date.parse('2020-03-04T12:00:00Z'), now).endsWith('2020'),
}}));
"""
        r = subprocess.run([NODE, "-e", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        o = json.loads(r.stdout)
        self.assertTrue(o["rootOnly"])
        self.assertLess(o["rootX"], o["groupX"])
        self.assertEqual(o["W"], 560)  # minimum width: phones scroll the tree locally
        self.assertEqual(o["groups"], ["g:open-pr", "g:draft-pr", "g:nopr", "g:merged"])  # only non-empty groups, in order; merged is collapsed here
        self.assertEqual(o["defBranches"], ["b:new-open", "b:old-open", "b:d", "b:s", "b:nodate"])  # newest first within a group
        self.assertEqual(o["defCommits"], 0)  # commits only when expanded
        self.assertEqual(o["allGroups"][3:], ["g:merged"])
        self.assertEqual(o["defBranches"].count("b:m1"), 0)
        self.assertEqual(o["merged"], ["b:m1", "b:m2"])  # merged_at drives the order: m1 merged 2 days ago, m2 4 days ago
        self.assertEqual(o["collapsedMerged"], [])  # a collapsed group keeps its node but omits its branches
        self.assertTrue(o["mergedGroupKept"])
        self.assertNotIn("g:draft-pr", o["hideGroups"])
        self.assertEqual(o["commits"], ["c:new-open:0", "c:new-open:1"])
        self.assertTrue(o["dates"] and o["finite"] and o["links"] and o["yInc"] and o["compact"] and o["oldYear"])
        self.assertEqual(len(o["trunc"]), 10)


if __name__ == "__main__":
    unittest.main()
