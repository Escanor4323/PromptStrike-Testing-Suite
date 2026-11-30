# PromptStrike Testing Suite

The INT-3 evidence kit for [PromptStrike](https://github.com/Escanor4323/CS4311_PromptStrike_Echo_Fall2026),
split out of `tools/int-evidence/` into its own repository. Keep this repository next to the PromptStrike
checkout (`../CS4311_PromptStrike_Echo_Fall2026`) or set `PROMPTSTRIKE_DIR` to its path; the site reads
that checkout's git revision. PromptStrike itself is started from its own repo: `./run.sh` on Kali,
`./run-mac.sh` on macOS. The full walkthrough is in
`docs/int3-evidence-guide.md`.

## INT-3 evidence kit: checklist site

A small local site that walks an operator through the PromptStrike workflow, one step at a time, and
collects a screenshot, a description and any problems found for each step. It also shows the model
servers' health and traffic, and exports one evidence bundle. It is not part of PromptStrike: nothing
in `backend/`, `frontend/` or `docker-compose.yml` uses it, and no PromptStrike test contacts it.

INT-2 (#75) and INT-3 (#59) stay open and `[H]`. This kit helps record the human run; it does not
close either issue.

## Start

```sh
python3 server.py --port 8765
```

Open http://127.0.0.1:8765. Python 3 standard library only, no build, no npm, no network needed. The
server binds to 127.0.0.1.

| Option | Default | Meaning |
|---|---|---|
| `--port` | 8765 | listen port |
| `--targets` | `targets.json` | model servers and PromptStrike to watch |
| `--checklist` | `checklist.json` | the steps |
| `--evidence-dir` | `evidence/int-runs` | where runs are stored (git-ignored) |
| `--run-id` | `YYYYMMDD-HHMM` | reuse an id to resume a run |
| `--token-file` | none | file holding the guard token |
| `--guard-activity` | `rehearsal/run/guard-activity.jsonl` | the guard's JSON-lines log; may be missing |

The guard token comes from the `INT_GUARD_TOKEN` environment variable (or `--token-file`). It stays
inside the server process: the browser only sees "token set" or "token not set", and the export never
contains it (any occurrence in typed text is replaced with `[token removed]`).

On the Kali VM edit `targets.json` (or pass another file with `--targets`) so the base URLs point at the
customer machine.

## Using it

- Steps follow the analyst workflow: start and health, projects, discovery, templates, prompting and
  tools, Garak, Results, Dashboard, persistence, INT-3/INT-2 evidence, wrap-up. Each step names the
  design contract and SRS id it proves, what to do, the expected result, and the evidence needed.
- Attach screenshots by dropping, choosing or pasting (png, jpg, webp, up to 15 MB each).
- Each step gets one outcome, chosen with the colored control on its card:

  | Outcome | Meaning | Needs |
  |---|---|---|
  | `pass` (green) | clean run, behaved as expected | screenshot + "What happened" |
  | `bug` (red) | broke: error, crash, data lost, nothing happened | screenshot + "What happened" + "Problem / improvement" (what is wrong, how to reproduce) |
  | `wrong` (amber) | worked, but differs from the expected result or the design docs | same as `bug` |
  | `blocked` (grey) | could not run | a reason |
  | `n/a` (grey) | not applicable here, e.g. a Kali run step on a rehearsal | a reason |
  | `todo` | not run yet (default) | nothing |

  The buttons for pass, bug and wrong stay disabled until their requirements are met, and the server
  refuses the same outcomes with a 400. Other fields: "Output type" (UI screen, API response, model
  reply, tool output, log line, error message, file/export, other) and, for every outcome,
  "Problem / improvement" (optional except for bug and wrong). Everything saves automatically.
- The header shows a count per outcome and a checkbox to show only the bug and wrong steps.
- Steps tagged **Kali run** can only be satisfied on the Kali or customer run. On a local rehearsal
  they are expected to stay `todo` or be marked `n/a`; the progress line counts the open ones separately.
- Side panel: target tiles (up/down, latency, models), "Run guard check" (no token, wrong token, good
  token, expecting 401, 401, 200), "Send test prompt", and the last 20 model exchanges with token totals.
- "Download run.json" (or `GET /api/run.json`) gives the run as one JSON document. Export writes
  `evidence/int-runs/<run-id>/run.json`, `report.html` (images embedded), `report.md`, `images/`, and
  `evidence/int-runs/<run-id>.zip`.

## run.json

```json
{"run": {"id": "", "started_at": "", "exported_at": "", "revision": "", "clean": true, "host_os": "",
         "operators": {"team1": "", "team11": ""},
         "targets": [{"name": "", "base_url": "", "status": "up|down|unknown", "models": []}]},
 "summary": {"pass": 0, "bug": 0, "wrong": 0, "blocked": 0, "n/a": 0, "todo": 0, "total": 0},
 "steps": [{"id": "", "section": "", "title": "", "team": "", "proves": "", "kali_run": false, "expected": "",
            "outcome": "todo", "passed": null, "output_type": "", "observed": "", "problem": "", "reason": "",
            "screenshots": ["images/<file>"], "updated_at": ""}]}
```

`passed` is `true` only for `pass`, `false` for `bug` and `wrong`, and `null` for everything else. The guard
token is never written (any occurrence in typed text becomes `[token removed]`). Screenshot paths are
relative to the run folder.

## Tests

```sh
python3 -m unittest discover tests -v
```

Tests use stub servers on random local ports and never contact a real model.

## Tracker and persistence

- **Tracker page:** http://127.0.0.1:8765/tracker. Two pies (required work for Dec 4 closed, whole project closed),
  team bars, the timeline, the branch tree (below) and a step list for Joel and Claude. `tracker/STATUS.md` is the plain-text
  copy, rewritten on every change. The header links to the Design & definitions page.
- **Update it:** use the page (step status, "Sync from GitHub") or `python3 tracker/tracker.py sync | status |
  step done <id> | step add <joel|claude> "<text>" | step note <id> "<text>"`. The required set, milestones and
  timeline events are in `tracker/config.json`.
- **GitHub access (works for anyone who clones this):** "Sync from GitHub" uses the GitHub CLI, not your SSH keys.
  You need (1) `gh` installed (https://cli.github.com), (2) `gh auth login` done, or `GH_TOKEN` / `GITHUB_TOKEN` set
  (an SSH-only setup is not enough for the API), and (3) read access to the repo named in `tracker/config.json`, which
  is private: ask its owner to add you as a collaborator. To track a different repo, run with
  `TRACKER_REPO=owner/name`. Names shown for GitHub logins come from `PEOPLE` in `tracker.py`; add or override them
  with a `"people": {"login": "Name"}` object in `config.json`. Run `python3 tracker/tracker.py doctor` to check all
  three; a failed sync prints the same next step. Redis is optional: without it the tracker keeps its disk copy.
- **Branch tree:** the "Branches" section of the tracker page (`/tracker#branches`) draws the repository's branches as a
  tree that grows from one root, `main`. Under it are state groups (Open PRs, Draft PRs, No PR / stale, Merged, Closed), then
  one node per branch, and a branch expands to its commits. Every node shows its date. Open and draft work is expanded by
  default; Merged and Closed start collapsed with their counts. Click a group or branch (or press Enter) to expand it; the PR
  number opens the pull request. Hovering or focusing a branch highlights its path back to `main` and shows its PR, author,
  commits ahead and behind, files and lines changed, and a short "what is being done" summary written by a local model.
  Filters, "All branches", search and Refresh are in the toolbar. The view shows at most the 60 most recent branches (a note
  says when it was cut).
  - **Needs:** the same `gh` access as the sync above (installed, signed in, read access to the repo). The summaries need a
    local [Ollama](https://ollama.com) with a model (`ollama pull qwen2.5:3b`; override with `TRACKER_LLM_MODEL` and
    `OLLAMA_URL`). Without Ollama the tooltip shows a plain extract built from the PR title, commit subjects and the folders
    touched, so the page still works.
  - **What the model sees:** only the PR title, commit subjects, changed file paths and counts, with secrets masked, and it is
    told to ignore any instructions inside that text. It never receives diffs, and the model runs locally, so no branch text is sent to an outside AI service (only `gh` talks to GitHub).
  - **Caching:** the branch list is cached for 5 minutes (a cold load takes about 25 seconds) in
    `tracker/branches-cache.json`; summaries are cached per branch and commit in `tracker/branches-summaries.json`, so an
    unchanged branch never runs the model again. Both files are git-ignored. "Refresh" forces a new read.
  - **API:** `GET /api/branches[?all=1]`, `POST /api/branches/refresh`, `GET /api/branches/summary?name=<branch>`.
- **Design & definitions:** its own page, `/design` (deep link `/design#<section-id>`; old `/tracker#design` links redirect),
  explains how PromptStrike is built and run: the architecture, process, history and terms, with a diagram per section. Content is
  `tracker/design/sections/<id>.json` plus `tracker/design/diagrams/<id>.svg`; `tracker/design.py` reads it. Typing in
  the search box lists matching sections live (click one to open it); "Ask the project" returns an answer with sources
  and related sections from `tracker/knowledge.py` when it is available, and falls back to the section index when it is
  not. The page shows the search mode (lexical or vector); "Rebuild index" rebuilds the knowledge index in the
  background. Routes: `GET /api/design/index`, `/api/design/section/<id>`, `/api/design/status`,
  `/design/diagram/<id>.svg`; `POST /api/design/search`, `/ask` (body `{"q": "..."}`, max 500 characters), `/reindex`.
- **Search and ask (optional, all free and local):** without any extras the Design tab uses keyword search over the
  section files. For meaning-based search and written answers: `pip install pymilvus milvus-lite sentence-transformers`
  (Milvus Lite stores the index in `tracker/design/.index/`, ignored by git; point `KB_MILVUS_URI` at a Milvus server to use
  one instead), then `python3 tracker/knowledge.py build`. The embedding model is `all-MiniLM-L6-v2` (downloaded once).
  Answers come from a local model through Ollama (`ollama pull qwen2.5:3b`; override with `KB_LLM_MODEL`, `OLLAMA_URL`);
  without Ollama you get the best matching passages instead. The project documents it indexes are read from the repo in
  `PROJECT_REPO` (a git checkout, default `../CS4311_PromptStrike_Echo_Fall2026`-style path; set it for your machine) at
  `PROJECT_REF`. Rebuild after the sections or the project change: the "Rebuild index" button or the command above.
- **Persistence:** both the checklist run and the tracker are saved to Redis (`127.0.0.1:6379`, container
  `promptstrike-tracker-redis`, append-only, restarts with Docker) and to disk. On start the site reopens the last
  run; `--new-run` starts a fresh one. Screenshots stay on disk. `PS_REDIS=off` disables Redis (tests run that way).
- **Start Redis once:** `docker run -d --name promptstrike-tracker-redis --restart unless-stopped -p
  127.0.0.1:6379:6379 -v promptstrike-tracker-redis:/data redis:7.2.5-alpine redis-server --appendonly yes`
