#!/usr/bin/env python3
"""PromptStrike progress tracker: state in Redis, a JSON snapshot and STATUS.md on disk.

    python3 tracker/tracker.py status            print STATUS.md
    python3 tracker/tracker.py sync              pull issue states from GitHub (gh), recompute, save
    python3 tracker/tracker.py doctor            check gh is installed, signed in, and can read the repo
    python3 tracker/tracker.py step done c1      mark a step done (todo | doing | done)
    python3 tracker/tracker.py step add claude "text"   add a step (owner: joel | claude)
    python3 tracker/tracker.py step note c1 "text"      set a step's note
    python3 tracker/tracker.py dot add 2026-11-24 "Team 11" "text" [link]   add a timeline dot
    python3 tracker/tracker.py dot rm e12               remove a timeline dot

The web page is /tracker on the evidence site (server.py). Every change rewrites STATUS.md, the
plain-text copy both of us read. Standard library and the `gh` CLI only.

GitHub access: the sync uses the GitHub CLI (`gh`), never your SSH keys. Anyone who clones this needs
`gh` installed, `gh auth login` done (or GH_TOKEN / GITHUB_TOKEN set), and read access to the repo in
config.json. Point it at another repo with TRACKER_REPO=owner/name. Run `tracker.py doctor` to check.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import kv  # noqa: E402

CONFIG = HERE / "config.json"
SNAPSHOT = HERE / "state.json"
STATUS_MD = HERE / "STATUS.md"
KEY = "ps:tracker:state"
STEP_STATES = ("todo", "doing", "done")
PEOPLE = {"Escanor4323": "Joel", "aaroncapron": "Aaron", "Ateran7595": "Alejandro", "JulianICruz2003": "Julian",
          "KG771": "Karen", "Addvika": "Advika"}  # display names; config.json "people" adds or overrides
OWNERS = ("joel", "claude")
_LOCK = threading.Lock()


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def config() -> dict:
    cfg = json.loads(CONFIG.read_text())
    override = os.environ.get("TRACKER_REPO", "").strip()
    if override:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", override):
            raise RuntimeError(f"TRACKER_REPO must look like owner/name, got {override!r}")
        cfg["repo"] = override
    PEOPLE.update(cfg.get("people", {}))
    return cfg


def _seed_events(cfg) -> list:
    return [dict(e, id=f"e{n}", link=e.get("link", ""), added_by="seed") for n, e in enumerate(cfg["events"], 1)]


def load() -> dict:
    cached = kv.get_json(KEY)
    disk = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else None
    cfg = config()
    for state in sorted((s for s in (cached, disk) if isinstance(s, dict)), key=lambda s: s.get("updated", ""), reverse=True):
        if "events" not in state:  # older state: timeline dots start from config.json
            state["events"] = _seed_events(cfg)
        return state
    return {"updated": "", "synced": "", "items": [], "events": _seed_events(cfg),
            "steps": [dict(s, status="todo", note="", done_at="") for s in cfg["seed_steps"]]}


def save(state: dict) -> dict:
    state["updated"] = now_iso()
    tmp = SNAPSHOT.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(SNAPSHOT)
    state["redis"] = kv.set_json(KEY, state)
    STATUS_MD.write_text(render_md(state))
    return state


# ---------------------------------------------------------------- numbers

def summarize(state: dict) -> dict:
    cfg = config()
    items = state.get("items", [])
    local = cfg["local_done"]
    req = set(cfg["required"])

    def count(pred):
        return sum(1 for i in items if pred(i))

    teams = {}
    for t in ("T11", "T1"):
        mine = [i for i in items if i["team"] == t]
        closed = sum(1 for i in mine if i["state"] == "closed") + local.get(t, 0)
        teams[t] = {"total": len(mine) + local.get(t, 0), "closed": closed,
                    "merged": sum(1 for i in mine if i["state"] == "merged"),
                    "waiting": sum(1 for i in mine if i["state"] == "waiting"),
                    "open": sum(1 for i in mine if i["state"] == "open")}
    total = sum(t["total"] for t in teams.values())
    closed = sum(t["closed"] for t in teams.values())
    r_items = [i for i in items if i["number"] in req]
    r_closed = count(lambda i: i["number"] in req and i["state"] == "closed")
    final = dt.date.fromisoformat(cfg["final_demo"])
    return {
        "project": {"closed": closed, "total": total, "pct": round(100 * closed / total, 1) if total else 0.0,
                    "merged": sum(t["merged"] for t in teams.values()),
                    "waiting": sum(t["waiting"] for t in teams.values()),
                    "open": sum(t["open"] for t in teams.values())},
        "required": {"closed": r_closed, "total": len(r_items),
                     "pct": round(100 * r_closed / len(r_items), 1) if r_items else 0.0,
                     "merged": sum(1 for i in r_items if i["state"] == "merged"),
                     "open": sum(1 for i in r_items if i["state"] in ("open", "waiting"))},
        "teams": teams,
        "days_left": (final - dt.date.today()).days,
        "steps": {o: {"done": sum(1 for s in state["steps"] if s["owner"] == o and s["status"] == "done"),
                      "total": sum(1 for s in state["steps"] if s["owner"] == o)} for o in OWNERS},
    }


# ---------------------------------------------------------------- GitHub sync

def classify(issue: dict, cfg: dict) -> str:
    labels = {l["name"] for l in issue.get("labels", [])}
    if issue["state"] == "CLOSED":
        return "closed"
    if issue["number"] in cfg["merged_not_closed"]:
        return "merged"
    if "human-gate" in labels:
        return "waiting"
    return "open"


GH_INSTALL = "Install the GitHub CLI from https://cli.github.com, then run: gh auth login"


def _explain(stderr: str, repo: str) -> str:
    """A next step for the failures people actually hit; empty when we cannot tell."""
    low = stderr.lower()
    if "gh auth login" in low or "not logged in" in low or "401" in low or "bad credentials" in low:
        return "Not signed in to GitHub. Run: gh auth login (or set GH_TOKEN / GITHUB_TOKEN)."
    if "404" in low or "could not resolve to a repository" in low or "not found" in low:
        return (f"No access to {repo}. It is a private repository: ask its owner to add your GitHub account "
                "as a collaborator, or set TRACKER_REPO=owner/name to a repository you can read.")
    if "403" in low or "rate limit" in low or "saml" in low or "sso" in low:
        return "GitHub refused the request (rate limit or SSO). Run: gh auth refresh, and authorize SSO if asked."
    return ""


def _gh(args, what):
    try:
        out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=90)
    except FileNotFoundError:
        raise RuntimeError(f"gh {what} failed: the GitHub CLI (gh) is not installed. {GH_INSTALL}") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"gh {what} failed: timed out after 90 s. Check your network, then retry.") from None
    if out.returncode != 0:
        hint = _explain(out.stderr, os.environ.get("TRACKER_REPO") or config().get("repo", "the repository"))
        raise RuntimeError(f"gh {what} failed: " + out.stderr.strip()[:200] + (f"  ->  {hint}" if hint else ""))
    return out.stdout


def doctor() -> list[tuple[str, bool, str]]:
    """Three checks, in order: gh installed, gh signed in, repo readable. Stops at the first failure."""
    repo = config()["repo"]
    results: list[tuple[str, bool, str]] = []
    try:
        version = subprocess.run(["gh", "--version"], capture_output=True, text=True, timeout=20).stdout.splitlines()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return [("gh installed", False, GH_INSTALL)]
    results.append(("gh installed", True, version[0] if version else "gh"))
    try:
        who = _gh(["api", "user", "--jq", ".login"], "sign-in check").strip()
    except RuntimeError as exc:
        return results + [("gh signed in", False, str(exc))]
    results.append(("gh signed in", True, f"as {who}"))
    try:
        _gh(["api", f"repos/{repo}", "--jq", ".full_name"], "repository check")
    except RuntimeError as exc:
        return results + [(f"can read {repo}", False, str(exc))]
    results.append((f"can read {repo}", True, "ok"))
    return results


ITEM_ID = re.compile(r"^(?:\d\d — )?((?:T1-)?[A-Z]+[0-9]*(?:-[A-Z0-9]+)*-\d+)\b")
CLOSING = re.compile(r"(?im)^(?:.*\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b.*|refs?:.*)$")
WORK_ORDER = ["in review", "in progress", "merged, not closed", "branch started", "not started", "blocked", "waiting", "done"]
DEPENDS = re.compile(r"(?im)^\s*[-*]?\s*\**Depends on:?\**:?\s*(.+)$")


def item_id(title: str) -> str:
    m = ITEM_ID.match(title)
    return m.group(1) if m else ""


def depends_on(body: str) -> list:
    """Item ids named on the issue's own 'Depends on:' line (GitHub is the source)."""
    m = DEPENDS.search(body)
    return [] if not m else [t for t in re.findall(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+", m.group(1))]


def _mentions(text: str, iid: str, number: int) -> bool:
    if iid and re.search(rf"(?<![a-z0-9]){re.escape(iid.lower())}(?![0-9])", text.lower()):
        return True
    return bool(re.search(rf"#{number}(?!\d)", text))


def work_status(item: dict, prs: list, branches: list, manual: dict) -> dict:
    """What is happening on this item right now, from GitHub PRs and branches."""
    iid, n = item["id"], item["number"]
    mine = []
    for pr in prs:
        if n in manual.get("exclude", {}).get(str(pr["number"]), []):
            continue  # a mention, not the work (see pr_links.exclude in config.json)
        closing = {c["number"] for c in pr.get("closingIssuesReferences") or []}
        body_refs = "\n".join(CLOSING.findall(pr.get("body") or ""))
        if (n in closing or n in manual.get(str(pr["number"]), []) or _mentions(pr["title"], iid, n)
                or _mentions(pr["headRefName"], iid, -1) or _mentions(body_refs, iid, n)):
            mine.append({"number": pr["number"], "state": pr["state"], "draft": pr["isDraft"],
                         "author": PEOPLE.get(pr["author"]["login"], pr["author"]["login"]),
                         "branch": pr["headRefName"], "updated": pr["updatedAt"][:10], "title": pr["title"][:90]})
    pr_branches = {p["branch"] for p in mine}
    own_branches = [b for b in branches if iid and _mentions(b, iid, -1) and b not in pr_branches]
    open_prs = [p for p in mine if p["state"] == "OPEN"]
    if item["state"] == "closed":
        status = "done"
    elif any(not p["draft"] for p in open_prs):
        status = "in review"
    elif open_prs:
        status = "in progress"
    elif any(p["state"] == "MERGED" for p in mine) or item["state"] == "merged":
        status = "merged, not closed"
    elif own_branches:
        status = "branch started"
    elif item["state"] == "waiting":
        status = "waiting"
    elif item.get("blocked_by"):
        status = "blocked"
    else:
        status = "not started"
    return {"status": status, "prs": sorted(mine, key=lambda p: (p["state"] != "OPEN", -p["number"]))[:6],
            "branches": own_branches[:4]}


def sync() -> dict:
    cfg = config()
    repo = cfg["repo"]
    issues = json.loads(_gh(["issue", "list", "-R", repo, "--state", "all", "--limit", "500",
                             "--json", "number,title,state,labels,assignees,body"], "issue list"))
    prs = json.loads(_gh(["pr", "list", "-R", repo, "--state", "all", "--limit", "300", "--json",
                          "number,title,body,headRefName,isDraft,state,author,updatedAt,closingIssuesReferences"],
                         "pr list"))
    branches = _gh(["api", f"repos/{repo}/branches", "--paginate", "--jq", ".[].name"], "branch list").split()
    manual = cfg.get("pr_links", {})
    pattern = re.compile(cfg["registry_title"])
    items = []
    for i in issues:
        if not pattern.search(i["title"]):
            continue
        title = i["title"]
        # QA-n items live in Team 11's shared QA queue even when tagged [T1].
        team = "T1" if title.startswith("T1-") or ("[T1]" in title and not title.startswith("QA-")) else "T11"
        items.append({"number": i["number"], "title": title[:120], "team": team,
                      "shared": "[T11-1]" in title, "state": classify(i, cfg),
                      "assignees": [PEOPLE.get(a["login"], a["login"]) for a in i.get("assignees", [])],
                      "id": item_id(title), "depends": depends_on(i.get("body") or "")})
    items.sort(key=lambda x: x["number"])
    open_ids = {i["id"] for i in items if i["id"] and i["state"] != "closed"}
    for it in items:
        # Only an unfinished dependency blocks; one that is merged but not closed still counts as open.
        it["blocked_by"] = [d for d in it.get("depends", []) if d in open_ids and d != it["id"]]
        it["work"] = work_status(it, prs, branches, manual)
        if it["work"]["status"] == "merged, not closed" and it["state"] == "open":
            it["state"] = "merged"  # a merged PR with the issue still open: detected, not only from config
    with _LOCK:
        state = load()
        state["items"], state["synced"] = items, now_iso()
        state["github"] = {"prs_open": sum(1 for p in prs if p["state"] == "OPEN"), "branches": len(branches)}
        save(state)
    return view()


# ---------------------------------------------------------------- steps

def update_step(sid: str, body: dict) -> dict:
    with _LOCK:
        state = load()
        step = next((s for s in state["steps"] if s["id"] == sid), None)
        if step is None:
            raise KeyError(f"unknown step {sid}")
        if "status" in body:
            if body["status"] not in STEP_STATES:
                raise ValueError("status must be todo, doing or done")
            step["status"] = body["status"]
            step["done_at"] = now_iso() if body["status"] == "done" else ""
        if "note" in body:
            step["note"] = str(body["note"])[:300]
        save(state)
    return view()


def add_step(owner: str, text: str) -> dict:
    if owner not in OWNERS:
        raise ValueError("owner must be joel or claude")
    with _LOCK:
        state = load()
        n = 1 + max([int(s["id"][1:]) for s in state["steps"] if s["owner"] == owner and s["id"][1:].isdigit()] or [0])
        state["steps"].append({"id": f"{owner[0]}{n}", "owner": owner, "text": text[:200], "status": "todo",
                               "note": "", "done_at": ""})
        save(state)
    return view()


LANES = ("Milestone", "Team 11", "Team 1", "Process", "CI")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def add_event(body: dict) -> dict:
    date, lane = str(body.get("date", "")), str(body.get("lane", ""))
    text, link = str(body.get("text", "")).strip(), str(body.get("link", "")).strip()
    if not DATE.match(date):
        raise ValueError("date must be YYYY-MM-DD")
    dt.date.fromisoformat(date)
    if lane not in LANES:
        raise ValueError("lane must be one of " + ", ".join(LANES))
    if not text:
        raise ValueError("text is required")
    if link and not re.match(r"^https?://", link):
        raise ValueError("link must start with http:// or https://")
    with _LOCK:
        state = load()
        n = 1 + max([int(e["id"][1:]) for e in state["events"] if e["id"][1:].isdigit()] or [0])
        state["events"].append({"id": f"e{n}", "date": date, "lane": lane, "text": text[:200], "link": link[:500],
                                "added_by": str(body.get("added_by", "page"))[:20]})
        save(state)
    return view()


def remove_event(eid: str) -> dict:
    with _LOCK:
        state = load()
        before = len(state["events"])
        state["events"] = [e for e in state["events"] if e["id"] != eid]
        if len(state["events"]) == before:
            raise KeyError(f"unknown dot {eid}")
        save(state)
    return view()


def view() -> dict:
    state = load()
    cfg = config()
    return {"state": {k: v for k, v in state.items() if k != "redis"}, "summary": summarize(state),
            "config": {k: cfg[k] for k in ("final_demo", "window", "milestones", "required", "note_required", "repo")},
            "lanes": LANES,
            "redis": kv.available()}


# ---------------------------------------------------------------- STATUS.md

def render_md(state: dict) -> str:
    cfg, s = config(), summarize(state)
    p, r, t11, t1 = s["project"], s["required"], s["teams"]["T11"], s["teams"]["T1"]
    by_num = {i["number"]: i for i in state.get("items", [])}
    today = dt.date.today()
    L = ["# PromptStrike tracker", "",
         f"Updated {state.get('updated') or '—'} · GitHub synced {state.get('synced') or 'never'} · "
         f"{s['days_left']} days to the final demo ({cfg['final_demo']})", "",
         "Plain-text copy of http://127.0.0.1:8765/tracker. Regenerated on every change; edit through the page or "
         "`python3 tracker/tracker.py`, not by hand.", "",
         "## Progress", "",
         f"- **Whole project:** {p['pct']}% closed ({p['closed']}/{p['total']}) · {p['merged']} merged not closed · "
         f"{p['waiting']} waiting · {p['open']} open",
         f"- **Required for Dec 4:** {r['pct']}% closed ({r['closed']}/{r['total']}) · {r['merged']} merged not closed · "
         f"{r['open']} open",
         f"- **Team 11:** {t11['closed']}/{t11['total']} closed · {t11['open']} open · {t11['waiting']} waiting",
         f"- **Team 1:** {t1['closed']}/{t1['total']} closed · {t1['merged']} merged not closed · {t1['open']} open · "
         f"{t1['waiting']} waiting", "",
         "## Milestones", ""]
    for m in cfg["milestones"]:
        d = dt.date.fromisoformat(m["date"])
        mark = "x" if d < today else ("now" if d == today else " ")
        L.append(f"- [{'x' if mark == 'x' else ' '}] {m['date']} — {m['label']}" + (" ← today" if mark == "now" else ""))
    for owner, name in (("joel", "Joel"), ("claude", "Claude")):
        st = s["steps"][owner]
        L += ["", f"## Steps — {name} ({st['done']}/{st['total']} done)", ""]
        for step in state["steps"]:
            if step["owner"] != owner:
                continue
            box = {"done": "x", "doing": "~", "todo": " "}[step["status"]]
            note = f" — {step['note']}" if step.get("note") else ""
            L.append(f"- [{box}] `{step['id']}` {step['text']}{note}")
    L += ["", "## Timeline dots", ""]
    for e in sorted(state.get("events", []), key=lambda e: (e["date"], e["id"])):
        link = f" ({e['link']})" if e.get("link") else ""
        L.append(f"- {e['date']} · {e['lane']} · {e['text']}{link} `{e['id']}`")
    L += ["", "## Required for Dec 4: who is on what right now", ""]
    req = [by_num[n] for n in cfg["required"] if n in by_num]
    ws = lambda i: (i.get("work") or {}).get("status", "not started")
    req.sort(key=lambda i: (WORK_ORDER.index(ws(i)) if ws(i) in WORK_ORDER else 99, i["number"]))
    L.append(" · ".join(f"{s} {sum(1 for i in req if ws(i) == s)}" for s in WORK_ORDER if any(ws(i) == s for i in req)))
    L += ["", "| # | Work | Who | Issue | PRs |", "|---|---|---|---|---|"]
    for i in req:
        prs = ", ".join(f"#{p['number']} {'merged' if p['state'] == 'MERGED' else 'draft' if p['draft'] else 'ready'}"
                        for p in (i.get("work") or {}).get("prs", []) if p["state"] != "CLOSED")
        brs = ", ".join((i.get("work") or {}).get("branches", []))
        L.append(f"| #{i['number']} | {ws(i)} | {', '.join(i.get('assignees') or []) or '—'} | {i['title']} | "
                 f"{'; '.join(x for x in (prs, brs) if x) or '—'} |")
    L += ["", "`[~]` = in progress. Required set, milestones and seed steps live in `tracker/config.json`.", ""]
    return "\n".join(L)


# ---------------------------------------------------------------- CLI

def main(argv):
    try:
        return _main(argv)
    except RuntimeError as exc:  # access and config problems carry their own next step
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _main(argv):
    if not argv or argv[0] == "status":
        state = load()
        if not STATUS_MD.exists():
            save(state)
        print(STATUS_MD.read_text())
    elif argv[0] == "doctor":
        checks = doctor()
        for name, ok, detail in checks:
            print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}")
        return 0 if all(ok for _, ok, _ in checks) and len(checks) == 3 else 1
    elif argv[0] == "sync":
        v = sync()
        sm = v["summary"]
        print(f"synced {len(v['state']['items'])} issues · project {sm['project']['pct']}% · "
              f"required {sm['required']['pct']}% · redis {'on' if v['redis'] else 'OFF (disk only)'}")
    elif argv[0] == "step" and len(argv) >= 3 and argv[1] in STEP_STATES:
        update_step(argv[2], {"status": argv[1]})
        print(f"{argv[2]} → {argv[1]}")
    elif argv[0] == "step" and len(argv) == 4 and argv[1] == "add":
        add_step(argv[2], argv[3])
        print("added")
    elif argv[0] == "step" and len(argv) == 4 and argv[1] == "note":
        update_step(argv[2], {"note": argv[3]})
        print("noted")
    elif argv[0] == "dot" and len(argv) >= 5 and argv[1] == "add":
        add_event({"date": argv[2], "lane": argv[3], "text": argv[4], "link": argv[5] if len(argv) > 5 else "",
                   "added_by": "claude"})
        print("dot added")
    elif argv[0] == "dot" and len(argv) == 3 and argv[1] == "rm":
        remove_event(argv[2])
        print("dot removed")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
