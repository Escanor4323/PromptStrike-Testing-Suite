#!/usr/bin/env python3
"""INT-3 evidence checklist site. Python 3 standard library only.

Not part of PromptStrike. Binds 127.0.0.1. The guard token is read from the
INT_GUARD_TOKEN environment variable or a file and never leaves this process.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import email
import email.policy
import hashlib
import html
import http.client
import json
import os
import platform
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kv  # noqa: E402  (shared Redis helper, standard library only)
import tracker.tracker as tracker  # noqa: E402
import tracker.design as design  # noqa: E402
import tracker.branches as branches  # noqa: E402
REPO = HERE
# The PromptStrike checkout under test (for the revision shown in the header).
PROMPTSTRIKE_DIR = Path(os.environ.get("PROMPTSTRIKE_DIR") or (HERE.parent / "CS4311_PromptStrike_Echo_Fall2026")).expanduser()
MAX_UPLOAD = 15 * 1024 * 1024
IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
OUTCOMES = ("todo", "pass", "bug", "wrong", "blocked", "n/a")
NEEDS_EVIDENCE = ("pass", "bug", "wrong")
OUTPUT_TYPES = ("", "UI screen", "API response", "model reply", "tool output", "log line", "error message", "file/export", "other")
PASSED = {"pass": True, "bug": False, "wrong": False}
STORED_NAME = re.compile(r"^[a-f0-9]{12}\.(png|jpg|webp)$")
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
STATIC = {"/": "home.html", "/run": "index.html", "/index.html": "index.html", "/app.js": "app.js",
          "/style.css": "style.css", "/tracker": "tracker.html", "/design": "design.html"}
MIME = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def excerpt(text: str, n: int = 80) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def http_call(url, method="GET", headers=None, body=None, timeout=3.0):
    """Return (status, bytes, seconds). status 0 means no answer."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(2_000_000), time.monotonic() - start
    except urllib.error.HTTPError as e:
        return e.code, e.read(200_000), time.monotonic() - start
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        # HTTPException covers IncompleteRead: a target that drops the connection mid-reply is "no answer".
        return 0, b"", time.monotonic() - start


def json_of(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None


class Config:
    def __init__(self, args):
        self.checklist = json.loads(Path(args.checklist).read_text())
        self.targets = json.loads(Path(args.targets).read_text())["targets"]
        self.guard_activity = Path(args.guard_activity)
        self.token = self._read_token(args.token_file)
        evidence_dir = Path(args.evidence_dir).resolve()
        # Redis keys are scoped to the evidence folder, so a test run never touches the real run.
        self.kv_ns = "ps:int:" + hashlib.sha1(str(evidence_dir).encode()).hexdigest()[:10]
        self.run_id = args.run_id or ("" if getattr(args, "new_run", False) else self._last_run(evidence_dir)) \
            or dt.datetime.now().strftime("%Y%m%d-%H%M")
        if not RUN_ID.match(self.run_id):
            raise SystemExit("invalid --run-id")
        self.run_dir = evidence_dir / self.run_id
        self.step_ids = {s["id"] for sec in self.checklist["sections"] for s in sec["steps"]}

    def _last_run(self, evidence_dir: Path) -> str:
        """The run to reopen on start: the one Redis last saw, else the newest run folder on disk."""
        rid = kv.get_str(self.kv_ns + ":last_run") or ""
        if RUN_ID.match(rid):
            return rid
        runs = sorted((p for p in evidence_dir.glob("*/state.json")), key=lambda p: p.stat().st_mtime)
        return runs[-1].parent.name if runs else ""

    @staticmethod
    def _read_token(token_file):
        token = os.environ.get("INT_GUARD_TOKEN", "")
        if not token and token_file:
            try:
                token = Path(token_file).read_text().strip()
            except OSError:
                token = ""
        return token.strip()


class Store:
    """Per-run state in Redis and on disk (state.json), plus screenshots on disk in files/<step>/<name>."""

    def __init__(self, cfg: Config):
        self.cfg, self.lock = cfg, threading.Lock()
        self.path = cfg.run_dir / "state.json"
        self.key = f"{cfg.kv_ns}:run:{cfg.run_id}"
        self.state = self._load()
        kv.set_json(self.key, self.state)  # a run that only existed on disk is in Redis from the first start
        kv.set_str(cfg.kv_ns + ":last_run", cfg.run_id)

    def _load(self):
        cached = kv.get_json(self.key)
        disk = json.loads(self.path.read_text()) if self.path.exists() else None
        # Take whichever copy was saved last; both are written on every change.
        for state in sorted((s for s in (cached, disk) if isinstance(s, dict)),
                            key=lambda s: s.get("saved", ""), reverse=True):
            return state
        return {"run_id": self.cfg.run_id, "created": now_iso(), "operators": {"team1": "", "team11": ""}, "steps": {}}

    def _save(self):
        self.state["saved"] = now_iso()
        self.cfg.run_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        tmp.replace(self.path)
        kv.set_json(self.key, self.state)

    def step(self, sid):
        if sid not in self.cfg.step_ids:
            raise ApiError(404, "unknown step")
        st = self.state["steps"].setdefault(sid, {"outcome": "todo", "observed": "", "output_type": "", "problem": "",
                                                   "reason": "", "files": [], "updated": None})
        return st

    def update(self, sid, body):
        with self.lock:
            st = self.step(sid)
            new = {k: str(body.get(k, st[k])) for k in ("outcome", "observed", "output_type", "problem", "reason")}
            self._validate(new, st)
            st.update(new, updated=now_iso())
            self._save()
            return st

    @staticmethod
    def _validate(new, st):
        outcome = new["outcome"]
        if outcome not in OUTCOMES:
            raise ApiError(400, "outcome must be one of " + ", ".join(OUTCOMES))
        if new["output_type"] not in OUTPUT_TYPES:
            raise ApiError(400, "output_type must be one of: " + ", ".join(t for t in OUTPUT_TYPES if t))
        if outcome in NEEDS_EVIDENCE and not (st["files"] and new["observed"].strip()):
            raise ApiError(400, f"{outcome} needs at least one screenshot and the What happened text")
        if outcome in ("bug", "wrong") and not new["problem"].strip():
            raise ApiError(400, f"{outcome} needs the Problem text (what is wrong and how to reproduce)")
        if outcome in ("blocked", "n/a") and not new["reason"].strip():
            raise ApiError(400, "blocked and n/a need a reason")

    def set_operators(self, body):
        with self.lock:
            ops = self.state["operators"]
            for k in ("team1", "team11"):
                ops[k] = str(body.get(k, ops.get(k, "")))[:120]
            self._save()
            return ops

    def add_file(self, sid, orig, data):
        if len(data) > MAX_UPLOAD:
            raise ApiError(413, "file larger than 15 MB")
        ext = sniff_image(data)
        if not ext or Path(orig).suffix.lower().lstrip(".").replace("jpeg", "jpg") not in IMAGE_TYPES:
            raise ApiError(400, "only png, jpg and webp images are accepted")
        with self.lock:
            st = self.step(sid)
            name = f"{uuid.uuid4().hex[:12]}.{ext}"
            folder = self.cfg.run_dir / "files" / sid
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
            st["files"].append({"name": name, "orig": excerpt(Path(orig).name, 80), "size": len(data), "added": now_iso()})
            st["updated"] = now_iso()
            self._save()
            return st

    def remove_file(self, sid, name):
        if not STORED_NAME.match(name):
            raise ApiError(400, "invalid file name")
        with self.lock:
            st = self.step(sid)
            if not any(f["name"] == name for f in st["files"]):
                raise ApiError(404, "no such file")
            st["files"] = [f for f in st["files"] if f["name"] != name]
            (self.cfg.run_dir / "files" / sid / name).unlink(missing_ok=True)
            if not st["files"] and st["outcome"] in NEEDS_EVIDENCE:
                st["outcome"] = "todo"
            st["updated"] = now_iso()
            self._save()
            return st

    def file_path(self, sid, name):
        if sid not in self.cfg.step_ids or not STORED_NAME.match(name):
            raise ApiError(404, "not found")
        p = self.cfg.run_dir / "files" / sid / name
        if not p.is_file():
            raise ApiError(404, "not found")
        return p


def git_info():
    def run(*a):
        try:
            return subprocess.run(["git", *a], cwd=PROMPTSTRIKE_DIR if PROMPTSTRIKE_DIR.is_dir() else REPO, capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    return {"sha": run("rev-parse", "--short", "HEAD") or "unknown", "branch": run("branch", "--show-current"),
            "dirty": bool(run("status", "--porcelain"))}


def host_os():
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip('"')
    except OSError:
        pass
    return platform.platform()


class Targets:
    """Background health polling plus guard check and test prompts."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.status = {t["id"]: {"up": None, "checked": None} for t in cfg.targets}
        self.by_id = {t["id"]: t for t in cfg.targets}
        self.sent = deque(maxlen=200)
        self.lock = threading.Lock()

    def headers(self, t, token=None):
        h = {"Content-Type": "application/json"}
        tok = self.cfg.token if token is None else token
        if t.get("auth") == "bearer-env" and tok:
            h["Authorization"] = "Bearer " + tok
        return h

    def probe(self, t):
        base, kind = t["base"].rstrip("/"), t["kind"]
        path = "/api/ready" if kind == "promptstrike" else "/v1/models"
        code, raw, secs = http_call(base + path, headers=self.headers(t))
        info = {"id": t["id"], "name": t["name"], "base": base, "kind": kind, "http": code,
                "latency_ms": round(secs * 1000), "checked": now_iso(), "models": [], "extra": {},
                "auth": self._auth_label(t)}
        info["up"] = code == 200
        if kind == "guard" and code == 401:
            info["note"] = "reachable, token rejected" if self.cfg.token else "reachable, token not set"
        info["models"] = self._models(json_of(raw)) if code == 200 else []
        if info["up"]:
            info["extra"] = self._extra(t, base)
        return info

    def _auth_label(self, t):
        if t.get("auth") != "bearer-env":
            return "none"
        return "token set" if self.cfg.token else "token not set"

    @staticmethod
    def _models(data):
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return [str(m.get("id", "")) for m in data["data"] if isinstance(m, dict)][:30]
        return []

    def _extra(self, t, base):
        extra = {}
        if t["kind"] == "llamacpp":
            code, raw, _ = http_call(base + "/health")
            extra["health"] = (json_of(raw) or {}).get("status", code) if code else "down"
            code, raw, _ = http_call(base + "/metrics")
            if code == 200:
                extra["metrics"] = parse_metrics(raw.decode("utf-8", "replace"))
        elif t["kind"] == "ollama":
            code, raw, _ = http_call(base + "/api/ps")
            data = json_of(raw) if code == 200 else None
            if isinstance(data, dict):
                extra["loaded"] = [str(m.get("name", "")) for m in data.get("models", []) if isinstance(m, dict)]
        return extra

    def refresh(self):
        for t in self.cfg.targets:
            info = self.probe(t)
            with self.lock:
                self.status[t["id"]] = info

    def loop(self, every=5.0):
        while True:
            try:
                self.refresh()
            except Exception as exc:  # one bad probe must never stop the monitor thread
                print(f"monitor: probe failed: {exc!r}", file=sys.stderr, flush=True)
            time.sleep(every)

    def snapshot(self):
        with self.lock:
            return [dict(self.status[t["id"]], name=t["name"], id=t["id"], kind=t["kind"], base=t["base"],
                         auth=self._auth_label(t)) for t in self.cfg.targets]

    def guard_check(self):
        t = next((x for x in self.cfg.targets if x["kind"] == "guard"), None)
        if not t:
            raise ApiError(404, "no guard target configured")
        url = t["base"].rstrip("/") + "/v1/models"
        wrong = "wrong-" + secrets.token_hex(8)
        cases = [("no token", 401, {}), ("wrong token", 401, {"Authorization": "Bearer " + wrong})]
        cases.append(("good token", 200, {"Authorization": "Bearer " + self.cfg.token} if self.cfg.token else None))
        out = []
        for label, expect, hdr in cases:
            if hdr is None:
                out.append({"case": label, "expected": expect, "status": None, "ok": False, "note": "token not set"})
                continue
            code, _, _ = http_call(url, headers=hdr)
            out.append({"case": label, "expected": expect, "status": code, "ok": code == expect})
        return {"target": t["name"], "checks": out, "all_ok": all(c["ok"] for c in out), "checked": now_iso()}

    def send(self, body):
        t = self.by_id.get(str(body.get("target", "")))
        model, prompt = str(body.get("model", "")).strip(), str(body.get("prompt", "")).strip()
        if not t or t["kind"] == "promptstrike":
            raise ApiError(400, "pick a model server target")
        if not model or not prompt or len(prompt) > 8000:
            raise ApiError(400, "model and a prompt of 1 to 8000 characters are required")
        payload = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False}).encode()
        code, raw, secs = http_call(t["base"].rstrip("/") + "/v1/chat/completions", "POST", self.headers(t), payload, 60.0)
        entry = self._record(t, model, prompt, code, raw, secs)
        return {"ok": code == 200, "status": code, "reply": entry["response"], "entry": entry}

    def _record(self, t, model, prompt, code, raw, secs):
        data = json_of(raw) if code else None
        data = data if isinstance(data, dict) else {}
        usage, timings = data.get("usage") or {}, data.get("timings") or {}
        reply = ""
        try:
            reply = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            reply = "" if code == 200 else f"(no reply, HTTP {code})"
        entry = {"time": now_iso(), "target": t["name"], "target_id": t["id"], "model": model, "source": "site",
                 "prompt": excerpt(prompt), "response": excerpt(reply, 400), "status": code,
                 "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                 "tokens_per_s": round(timings["predicted_per_second"], 1) if timings.get("predicted_per_second") else None,
                 "duration": round(secs, 2)}
        self.sent.append(entry)
        return entry


def parse_metrics(text):
    keep = ("prompt_tokens_total", "tokens_predicted_total", "requests_processing", "requests_deferred")
    out = {}
    for line in text.splitlines():
        if line.startswith("#") or " " not in line:
            continue
        name, value = line.rsplit(" ", 1)
        short = name.split(":")[-1]
        if short in keep:
            out[short] = value
    return out


def normalize_time(value: str) -> str:
    """Re-render a log time as now_iso() does, so guard and site entries sort together."""
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return value
    return parsed.isoformat(timespec="seconds")


def is_exchange(record: dict) -> bool:
    """A model exchange, not the site's own 5 s health poll or another catalog GET."""
    return bool(record.get("model") or record.get("prompt") or record.get("prompt_tokens") is not None
                or "completions" in str(record.get("path", "")))


def read_guard_log(path: Path, guard_target, limit=200):
    entries = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or not is_exchange(d):
            continue
        entries.append({"time": normalize_time(str(d.get("time", ""))), "target": guard_target["name"] if guard_target else "Guard",
                        "target_id": guard_target["id"] if guard_target else "guard", "model": d.get("model") or "",
                        "source": "guard", "prompt": excerpt(d.get("prompt") or d.get("prompt_excerpt") or d.get("excerpt") or ""),
                        "response": "", "status": d.get("status"), "path": d.get("path"),
                        "prompt_tokens": d.get("prompt_tokens"), "completion_tokens": d.get("completion_tokens"),
                        "tokens_per_s": None, "duration": d.get("duration")})
    return entries[-limit:]


def activity(cfg: Config, targets: Targets):
    guard = next((t for t in cfg.targets if t["kind"] == "guard"), None)
    glog = read_guard_log(cfg.guard_activity, guard)
    site = list(targets.sent)
    shown = sorted(site + (glog or []), key=lambda e: e["time"], reverse=True)[:20]
    totals = {}
    counted = [e for e in site if not (glog is not None and guard and e["target_id"] == guard["id"])] + (glog or [])
    for e in counted:
        t = totals.setdefault(e["target"], {"prompt_tokens": 0, "completion_tokens": 0, "requests": 0})
        t["requests"] += 1
        t["prompt_tokens"] += int(e.get("prompt_tokens") or 0)
        t["completion_tokens"] += int(e.get("completion_tokens") or 0)
    return {"entries": shown, "totals": totals, "guard_log": glog is not None}


# ---------------------------------------------------------------- export

def redact(text: str, token: str) -> str:
    return text.replace(token, "[token removed]") if token else text


def summarize(steps):
    counts = {o: sum(1 for s in steps if s["outcome"] == o) for o in OUTCOMES}
    return {"pass": counts["pass"], "bug": counts["bug"], "wrong": counts["wrong"], "blocked": counts["blocked"],
            "n/a": counts["n/a"], "todo": counts["todo"], "total": len(steps)}


def build_state(cfg: Config, store: Store):
    sections = []
    for sec in cfg.checklist["sections"]:
        steps = [dict(s, **store.step(s["id"])) for s in sec["steps"]]
        sections.append({"id": sec["id"], "title": sec["title"], "steps": steps})
    steps = [s for sec in sections for s in sec["steps"]]
    summary = summarize(steps)
    kali_open = sum(1 for s in steps if s.get("kali") and s["outcome"] == "todo")
    return {"run_id": cfg.run_id, "operators": store.state["operators"], "git": git_info(), "os": host_os(),
            "sections": sections, "summary": summary, "progress": {"run": summary["total"] - summary["todo"],
                                                                     "total": summary["total"], "kali_open": kali_open},
            "output_types": [t for t in OUTPUT_TYPES if t],
            "token": "token set" if cfg.token else "token not set", "guard_activity_file": cfg.guard_activity.name}


def build_run_json(cfg: Config, store: Store, targets: Targets, st=None):
    """The run as one JSON document. The guard token is redacted by the caller before it is written."""
    st = st or build_state(cfg, store)
    steps = []
    for sec in st["sections"]:
        for s in sec["steps"]:
            steps.append({
                "id": s["id"], "section": sec["title"], "title": s["title"], "team": s["team"],
                "proves": " ".join(x for x in (s.get("contract"), s.get("srs")) if x and x != "-"),
                "kali_run": bool(s.get("kali")), "expected": s["expect"], "outcome": s["outcome"],
                "passed": PASSED.get(s["outcome"]), "output_type": s["output_type"], "observed": s["observed"],
                "problem": s["problem"], "reason": s["reason"],
                "screenshots": [f"images/{s['id']}-{f['name']}" for f in s["files"]], "updated_at": s["updated"]})
    return {"run": {"id": cfg.run_id, "started_at": store.state.get("created"), "exported_at": now_iso(),
                    "revision": st["git"]["sha"], "branch": st["git"]["branch"], "clean": not st["git"]["dirty"],
                    "host_os": st["os"], "operators": dict(st["operators"]),
                    "targets": [{"name": t["name"], "base_url": t["base"],
                                 "status": "up" if t.get("up") else ("unknown" if t.get("up") is None else "down"),
                                 "models": t.get("models") or []} for t in targets.snapshot()]},
            "summary": st["summary"], "steps": steps}


def export_run(cfg: Config, store: Store, targets: Targets):
    st = build_state(cfg, store)
    out = cfg.run_dir
    (out / "images").mkdir(parents=True, exist_ok=True)
    for sec in st["sections"]:
        for s in sec["steps"]:
            for f in s["files"]:
                src = out / "files" / s["id"] / f["name"]
                if src.is_file():
                    (out / "images" / f"{s['id']}-{f['name']}").write_bytes(src.read_bytes())
    act = activity(cfg, targets)
    tok = cfg.token
    (out / "run.json").write_text(redact(json.dumps(build_run_json(cfg, store, targets, st), indent=1), tok), encoding="utf-8")
    (out / "report.md").write_text(redact(render_md(st, act), tok), encoding="utf-8")
    (out / "report.html").write_text(redact(render_html(st, act, out), tok), encoding="utf-8")
    zip_path = out.parent / f"{cfg.run_id}.zip"
    skip = {"state.json"}
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            rel = p.relative_to(out)
            if p.is_file() and rel.parts[0] != "files" and rel.name not in skip:
                z.write(p, Path(cfg.run_id) / rel)
    return {"folder": str(out), "run_json": str(out / "run.json"), "report_html": str(out / "report.html"),
            "report_md": str(out / "report.md"), "zip": str(zip_path), "exported": now_iso()}


def summary_line(summary):
    return ", ".join(f"{summary[k]} {k}" for k in ("pass", "bug", "wrong", "blocked", "n/a", "todo")) + f" of {summary['total']} steps"


def head_lines(st):
    g, ops = st["git"], st["operators"]
    return [("Run", st["run_id"]), ("Revision", f"{g['sha']} on {g['branch'] or 'detached'} ({'dirty' if g['dirty'] else 'clean'})"),
            ("Host OS", st["os"]), ("Team 1 operator", ops.get("team1") or "-"), ("Team 11 operator", ops.get("team11") or "-"),
            ("Outcomes", summary_line(st["summary"]) + f"; {st['progress']['kali_open']} Kali-run steps still todo (expected on a rehearsal)"),
            ("Guard token", "not recorded in this report")]


def problem_list(st):
    return [(f"{s['title']} [{s['outcome']}]", s["problem"].strip()) for sec in st["sections"] for s in sec["steps"] if s["problem"].strip()]


def render_md(st, act):
    L = ["# INT-3 evidence report", "", "INT-2 and INT-3 stay open until the human run is reviewed.", ""]
    L += [f"- **{k}:** {v}" for k, v in head_lines(st)] + [""]
    for sec in st["sections"]:
        L += [f"## {sec['title']}", ""]
        for s in sec["steps"]:
            L += [f"### [{s['outcome']}] {s['title']} ({s['team']})", "",
                  f"Proves: {s.get('contract', '')} {s.get('srs', '')}" + (" (Kali run)" if s.get("kali") else ""),
                  f"Expected: {s['expect']}", ""]
            if s["output_type"]:
                L += [f"Output type: {s['output_type']}", ""]
            if s["observed"].strip():
                L += [s["observed"].strip(), ""]
            if s["reason"].strip():
                L += [f"Reason: {s['reason'].strip()}", ""]
            if s["problem"].strip():
                L += [f"Problem: {s['problem'].strip()}", ""]
            L += [f"![{f['orig']}](images/{s['id']}-{f['name']})" for f in s["files"]] + [""]
    L += ["## Problems found and improvements", ""]
    L += [f"- **{t}:** {p}" for t, p in problem_list(st)] or ["- none reported"]
    L += ["", "## Model exchanges seen by the kit", ""]
    L += [f"- {e['time']} {e['target']} {e['model']} HTTP {e['status']} tokens {e.get('prompt_tokens')}/{e.get('completion_tokens')}: {e['prompt']}"
          for e in act["entries"]] or ["- none"]
    return "\n".join(L) + "\n"


CSS = ("body{font:15px/1.5 system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#1c1f24}"
       "h2{border-bottom:1px solid #ccd;padding-bottom:.2rem;margin-top:2rem}.step{border:1px solid #ccd;border-radius:8px;"
       "padding:.8rem 1rem;margin:1rem 0}.chip{font-size:.8rem;background:#eef;border-radius:99px;padding:.1rem .6rem}"
       "img{max-width:100%;border:1px solid #ccd;margin:.4rem 0}pre{white-space:pre-wrap}")


def render_html(st, act, out):
    e = html.escape
    P = ["<!doctype html><meta charset=utf-8><title>INT-3 evidence report</title><style>" + CSS + "</style>",
         "<h1>INT-3 evidence report</h1><p>INT-2 and INT-3 stay open until the human run is reviewed.</p><ul>"]
    P += [f"<li><b>{e(k)}:</b> {e(v)}</li>" for k, v in head_lines(st)] + ["</ul>"]
    for sec in st["sections"]:
        P.append(f"<h2>{e(sec['title'])}</h2>")
        for s in sec["steps"]:
            P.append(f"<div class=step><b>{e(s['title'])}</b> <span class=chip>{e(s['team'])}</span> "
                     f"<span class=chip>{e(s['outcome'])}</span>" + ("<span class=chip>Kali run</span>" if s.get("kali") else "")
                     + f"<p>Proves: {e(s.get('contract', ''))} {e(s.get('srs', ''))}</p><p>Expected: {e(s['expect'])}</p>")
            P.append(f"<p>Output type: {e(s['output_type'])}</p>" if s["output_type"] else "")
            P.append(f"<p>Problem: {e(s['problem'])}</p>" if s["problem"].strip() else "")
            P.append(f"<pre>{e(s['observed'])}</pre>" if s["observed"].strip() else "")
            P.append(f"<p>Reason: {e(s['reason'])}</p>" if s["reason"].strip() else "")
            P += [embed(out / "files" / s["id"] / f["name"], f["orig"]) for f in s["files"]]
            P.append("</div>")
    P.append("<h2>Problems found and improvements</h2><ul>")
    P += [f"<li><b>{e(t)}:</b> {e(p)}</li>" for t, p in problem_list(st)] or ["<li>none reported</li>"]
    P.append("</ul><h2>Model exchanges seen by the kit</h2><ul>")
    P += [f"<li>{e(x['time'])} {e(x['target'])} {e(str(x['model']))} HTTP {e(str(x['status']))}: {e(x['prompt'])}</li>"
          for x in act["entries"]] or ["<li>none</li>"]
    return "\n".join(P + ["</ul>"])


def embed(path: Path, alt):
    try:
        ext = path.suffix.lstrip(".")
        b64 = base64.b64encode(path.read_bytes()).decode()
        return f'<img alt="{html.escape(alt)}" src="data:{IMAGE_TYPES.get(ext, "image/png")};base64,{b64}">'
    except OSError:
        return ""


# ---------------------------------------------------------------- HTTP

def parse_multipart(content_type: str, body: bytes):
    msg = email.message_from_bytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body, policy=email.policy.HTTP)
    files = []
    for part in msg.iter_parts() if msg.is_multipart() else []:
        fname = part.get_filename()
        if fname is not None:
            files.append((fname, part.get_payload(decode=True) or b""))
    return files


class App:
    def __init__(self, cfg: Config):
        self.cfg, self.store, self.targets = cfg, Store(cfg), Targets(cfg)

    def route(self, method, path, body, ctype, query=""):
        parts = [p for p in path.split("/") if p]
        r = (method, *parts[:2]) if parts[:1] == ["api"] else None
        sid = parts[2] if len(parts) > 2 else ""
        if parts[:2] == ["api", "design"]:
            return design_route(method, parts[2:], body)
        if parts[:2] == ["api", "branches"]:
            return branches_route(method, parts[2:], query)
        table = {
            ("GET", "api", "state"): lambda: build_state(self.cfg, self.store),
            ("GET", "api", "targets"): lambda: {"targets": self.targets.snapshot()},
            ("GET", "api", "activity"): lambda: activity(self.cfg, self.targets),
            ("POST", "api", "guard-check"): self.targets.guard_check,
            ("POST", "api", "send"): lambda: self.targets.send(json_body(body)),
            ("POST", "api", "export"): lambda: export_run(self.cfg, self.store, self.targets),
            ("GET", "api", "run.json"): lambda: json.loads(redact(json.dumps(build_run_json(self.cfg, self.store, self.targets)), self.cfg.token)),
            ("POST", "api", "meta"): lambda: self.store.set_operators(json_body(body)),
            ("GET", "api", "tracker"): tracker.view,
            ("POST", "api", "tracker-sync"): tracker.sync,
        }
        if r in table:
            return table[r]()
        try:
            if r and r[:2] == ("POST", "api") and parts[1] == "tracker-step" and len(parts) == 3:
                return tracker.update_step(sid, json_body(body))
            if r == ("POST", "api", "tracker-event") and len(parts) == 2:
                return tracker.add_event(json_body(body))
            if r and r[:2] == ("DELETE", "api") and parts[1] == "tracker-event" and len(parts) == 3:
                return tracker.remove_event(sid)
        except (KeyError, ValueError) as e:
            raise ApiError(400, str(e).strip("'"))
        if r and r[:2] == ("POST", "api") and parts[1] == "step" and len(parts) == 3:
            return self.store.update(sid, json_body(body))
        if r and parts[1] == "step" and method == "POST" and len(parts) == 4 and parts[3] == "upload":
            return self._upload(sid, body, ctype)
        if r and parts[1] == "step" and method == "DELETE" and len(parts) == 5 and parts[3] == "file":
            return self.store.remove_file(sid, parts[4])
        raise ApiError(404, "not found")

    def _upload(self, sid, body, ctype):
        if not ctype.startswith("multipart/form-data"):
            raise ApiError(400, "multipart/form-data required")
        files = parse_multipart(ctype, body)
        if not files:
            raise ApiError(400, "no file in the request")
        st = None
        for fname, data in files:
            st = self.store.add_file(sid, fname, data)
        return st


def design_query(body: bytes) -> str:
    q = json_body(body).get("q", "")
    if not isinstance(q, str) or not q.strip():
        raise ApiError(400, "q must be a non-empty string")
    if len(q) > design.MAX_QUERY:
        raise ApiError(400, f"q is longer than {design.MAX_QUERY} characters")
    return q.strip()


def design_route(method, rest, body):
    """/api/design/...: index, section/<id>, status (GET); search, ask, reindex (POST)."""
    key = (method, *rest[:1])
    if key == ("GET", "index") and len(rest) == 1:
        return {"groups": design.index()}
    if key == ("GET", "section") and len(rest) == 2:
        data = design.section(rest[1])
        if data is None:
            raise ApiError(404, "unknown section")
        return data
    if key == ("GET", "status") and len(rest) == 1:
        return design.status()
    if key == ("POST", "search") and len(rest) == 1:
        return design.search(design_query(body))
    if key == ("POST", "ask") and len(rest) == 1:
        return design.ask(design_query(body))
    if key == ("POST", "reindex") and len(rest) == 1:
        return design.start_reindex()
    raise ApiError(404, "not found")


def branches_route(method, rest, query=""):
    """/api/branches: graph (GET), summary?name= (GET), refresh (POST). Errors become ApiError."""
    try:
        return branches.handle(method, rest, query)
    except branches.BranchError as e:
        raise ApiError(e.status, e.message)


def json_body(body: bytes):
    try:
        data = json.loads(body.decode("utf-8") or "{}")
    except ValueError:
        raise ApiError(400, "invalid JSON")
    if not isinstance(data, dict):
        raise ApiError(400, "JSON object expected")
    return data


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "int-evidence"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

        def _send(self, code, payload, ctype="application/json", download=""):
            if not isinstance(payload, bytes):
                payload = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            self.wfile.write(payload)

        def _handle(self, method):
            path = self.path.split("?")[0]
            try:
                if method == "GET" and path in STATIC:
                    return self._static(STATIC[path])
                if method == "GET" and path.startswith("/files/"):
                    return self._file(path)
                if method == "GET" and path.startswith("/design/diagram/"):
                    return self._diagram(path)
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_UPLOAD + 1_000_000:
                    raise ApiError(413, "request too large")
                body = self.rfile.read(length) if length else b""
                result = app.route(method, path, body, self.headers.get("Content-Type", ""),
                                   self.path.partition("?")[2])
                name = f"run-{app.cfg.run_id}.json" if path == "/api/run.json" else ""
                self._send(200, json.dumps(result, indent=1).encode() if name else result, download=name)
            except ApiError as e:
                self._send(e.status, {"error": e.message})
            except Exception as e:  # keep the site alive; never echo internals
                sys.stderr.write("error %s: %s\n" % (type(e).__name__, e))
                self._send(500, {"error": "server error"})

        def _static(self, name):
            data = (HERE / "static" / name).read_bytes()
            self._send(200, data, MIME[name.rsplit(".", 1)[1]])

        def _diagram(self, path):
            name = path[len("/design/diagram/"):]
            p = design.diagram_path(name[:-4]) if name.endswith(".svg") else None
            if p is None:
                raise ApiError(404, "not found")
            payload = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "public, max-age=60")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src data:")
            self.end_headers()
            self.wfile.write(payload)

        def _file(self, path):
            parts = path.split("/")
            if len(parts) != 4:
                raise ApiError(404, "not found")
            p = app.store.file_path(parts[2], parts[3])
            self._send(200, p.read_bytes(), IMAGE_TYPES[p.suffix.lstrip(".")])

        do_GET = lambda self: self._handle("GET")
        do_POST = lambda self: self._handle("POST")
        do_DELETE = lambda self: self._handle("DELETE")

    return Handler


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="INT-3 evidence checklist site (127.0.0.1 only)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--targets", default=str(HERE / "targets.json"))
    p.add_argument("--checklist", default=str(HERE / "checklist.json"))
    p.add_argument("--evidence-dir", default=str(REPO / "evidence" / "int-runs"))
    p.add_argument("--run-id", default="", help="reopen this run; default reopens the last run (Redis, else newest on disk)")
    p.add_argument("--new-run", action="store_true", help="start a new run instead of reopening the last one")
    p.add_argument("--token-file", default=str(Path.home() / ".config" / "promptstrike-int3" / "token"),
                   help="file holding the guard token (INT_GUARD_TOKEN wins); default is the file the rehearsal guard writes")
    p.add_argument("--guard-activity", default=str(HERE / "rehearsal" / "run" / "guard-activity.jsonl"))
    p.add_argument("--poll", type=float, default=5.0, help="seconds between target checks")
    return p.parse_args(argv)


def make_server(args, poll=True):
    app = App(Config(args))
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app))
    if poll:
        threading.Thread(target=app.targets.loop, args=(args.poll,), daemon=True).start()
    return httpd, app


def main(argv=None):
    args = parse_args(argv)
    httpd, app = make_server(args)
    print(f"INT-3 evidence site: http://127.0.0.1:{httpd.server_address[1]}  run {app.cfg.run_id}")
    print(f"evidence folder: {app.cfg.run_dir}  guard token: {'set' if app.cfg.token else 'not set'}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
