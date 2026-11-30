"""Design & definitions: read the section JSON files and diagrams, and search them.

Standard library only. Content lives in tracker/design/sections/<id>.json and
tracker/design/diagrams/<id>.svg. The RAG module (tracker.knowledge) is optional:
every call that touches it is wrapped so a missing or broken module never breaks the page.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import threading
from pathlib import Path

DESIGN_DIR = Path(__file__).resolve().parent / "design"
GROUPS = ["Architecture", "Process & people", "History & status", "Reference"]
ID_RE = re.compile(r"^[a-z0-9-]{1,80}$")
MAX_QUERY = 500
_TOKEN = re.compile(r"[a-z0-9]+")
_knowledge_override = None  # tests inject a fake module here
_lock = threading.Lock()
_reindex = {"running": False, "error": ""}


def _knowledge():
    """The knowledge module, or None when it is missing or fails to import."""
    if _knowledge_override is not None:
        return _knowledge_override
    try:
        return importlib.import_module("tracker.knowledge")
    except Exception:  # missing file, syntax error, missing dependency: index search still works
        return None


def _safe_id(sid) -> bool:
    return isinstance(sid, str) and bool(ID_RE.match(sid))


def _load(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not isinstance(data.get("title"), str):
        return None
    return data


def _group_rank(group) -> int:
    return GROUPS.index(group) if group in GROUPS else len(GROUPS)


def sections() -> list[dict]:
    """Every readable section, sorted by group order, then `order`, then id."""
    out = []
    for p in sorted((DESIGN_DIR / "sections").glob("*.json")):
        d = _load(p)
        if d and _safe_id(d["id"]) and d["id"] == p.stem:
            out.append(d)
    num = lambda d: d["order"] if isinstance(d.get("order"), (int, float)) else 999
    return sorted(out, key=lambda d: (_group_rank(d.get("group")), str(d.get("group") or ""), num(d), d["id"]))


def _brief(d: dict) -> dict:
    return {"id": d["id"], "title": d["title"], "summary": d.get("summary") or ""}


def index() -> list[dict]:
    groups: dict[str, list] = {}
    for d in sections():
        groups.setdefault(d.get("group") or "Reference", []).append(_brief(d))
    order = sorted(groups, key=lambda g: (_group_rank(g), g))
    return [{"group": g, "sections": groups[g]} for g in order]


def section(sid) -> dict | None:
    if not _safe_id(sid):
        return None
    d = _load(DESIGN_DIR / "sections" / f"{sid}.json")
    if not d or d["id"] != sid:
        return None
    titles = {s["id"]: s["title"] for s in sections()}
    related = [r for r in (d.get("related") or []) if isinstance(r, str)]
    d = dict(d)
    d["related"] = [{"id": r, "title": titles[r]} for r in related if r in titles and r != sid]
    d["definitions"] = [x for x in (d.get("definitions") or []) if isinstance(x, dict) and x.get("term")]
    return d


def diagram_path(sid) -> Path | None:
    if not _safe_id(sid):
        return None
    base = (DESIGN_DIR / "diagrams").resolve()
    p = (base / f"{sid}.svg").resolve()
    if p.parent != base or not p.is_file():
        return None
    return p


def _tokens(text) -> list[str]:
    return _TOKEN.findall(str(text).lower())


def _score(d: dict, q: str, toks: list[str]):
    """(score, match, term) for one section, or None when it does not match."""
    title = d["title"].lower()
    if title == q:
        return 100, "title", None
    if title.startswith(q):
        return 80, "title", None
    best = None
    for df in d.get("definitions") or []:
        term = str(df.get("term", "")).lower()
        s = 90 if term == q else 70 if term.startswith(q) else 50 if q in term else 0
        if s and (best is None or s > best[0]):
            best = (s, "term", df["term"])
    if q in title and (best is None or best[0] < 60):
        return 60, "title", None
    if best:
        return best
    return _fuzzy(d, toks)


def _fuzzy(d: dict, toks: list[str]):
    if not toks:
        return None
    hay = set(_tokens(d["title"])) | set(_tokens(d.get("summary", "")))
    for df in d.get("definitions") or []:
        hay |= set(_tokens(df.get("term", "")))
    body = set(_tokens(d.get("description", "")))
    hits = sum(1 for t in toks if any(h.startswith(t) for h in hay))
    deep = sum(1 for t in toks if t in body)
    if hits == len(toks):
        return 30 + 5 * hits, "summary", None
    if hits + deep == len(toks) and hits:
        return 15 + hits, "summary", None
    return None


def index_search(query: str) -> list[dict]:
    q = " ".join(str(query).lower().split())
    if not q:
        return []
    toks = _tokens(q)
    found = []
    for d in sections():
        r = _score(d, q, toks)
        if r:
            item = {"id": d["id"], "title": d["title"], "group": d.get("group") or "Reference",
                    "summary": d.get("summary") or "", "match": r[1]}
            if r[2]:
                item["term"] = r[2]
            found.append((-r[0], len(found), item))
    return [x[2] for x in sorted(found, key=lambda t: t[:2])][:20]


def search(query) -> dict:
    """Index matches plus the knowledge-base result (None when it is unavailable)."""
    q = str(query or "").strip()[:MAX_QUERY]
    hits = index_search(q)
    kb, message = None, ""
    mod = _knowledge()
    if q and mod is not None:
        try:
            kb = mod.search(q)
        except Exception:
            kb, message = None, "Knowledge search failed; showing index matches only."
    elif q:
        message = "Knowledge search is not installed; showing index matches only."
    mode = (kb or {}).get("mode") if isinstance(kb, dict) else None
    return {"index": hits, "kb": kb, "mode": mode or "lexical", "message": message}


def ask(query) -> dict:
    q = str(query or "").strip()[:MAX_QUERY]
    mod = _knowledge()
    why = "Knowledge search is not installed."
    if mod is not None:
        try:
            res = mod.ask(q)
            if isinstance(res, dict) and res.get("mode") != "unavailable":
                return res
            why = (res or {}).get("message") or "The language model is not available."
        except Exception:
            why = "Asking failed; showing related sections only."
    return {"answer": "", "mode": "unavailable", "message": why, "sources": [], "llm": False,
            "sections": index_search(q)[:8]}


def status() -> dict:
    out = {"sections": len(sections()), "mode": "lexical", "kb": None, "reindexing": _reindex["running"],
           "reindex_error": _reindex["error"]}
    mod = _knowledge()
    if mod is not None:
        try:
            kb = dict(mod.status() or {})
            uri = str(kb.get("milvus_uri") or "")
            if uri:  # never expose a local absolute path through the API
                kb["milvus_uri"] = uri if "://" in uri else os.path.basename(uri)
            out["kb"] = kb
            out["mode"] = (kb or {}).get("mode") or "lexical"
        except Exception:
            out["kb"] = None
    return out


def _run_reindex(mod) -> None:
    try:
        mod.build(force=True)
        _reindex["error"] = ""
    except Exception:
        _reindex["error"] = "Rebuild failed."
    finally:
        with _lock:
            _reindex["running"] = False


def start_reindex() -> dict:
    """Rebuild the knowledge index in a background thread. One rebuild at a time."""
    mod = _knowledge()
    if mod is None:
        return {"started": False, "message": "Knowledge search is not installed."}
    with _lock:
        if _reindex["running"]:
            return {"started": False, "message": "A rebuild is already running."}
        _reindex["running"] = True
    threading.Thread(target=_run_reindex, args=(mod,), daemon=True).start()
    return {"started": True, "message": "Rebuild started."}
