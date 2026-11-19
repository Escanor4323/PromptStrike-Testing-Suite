# PromptStrike Testing Suite

The INT-3 evidence kit for [PromptStrike](https://github.com/Escanor4323/CS4311_PromptStrike_Echo_Fall2026),
split out of `tools/int-evidence/` into its own repository. Keep this repository next to the PromptStrike
checkout (`../CS4311_PromptStrike_Echo_Fall2026`) or set `PROMPTSTRIKE_DIR` to its path; the site reads
that checkout's git revision and `rehearsal/run-mac.sh` builds and starts it. The full walkthrough is in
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
