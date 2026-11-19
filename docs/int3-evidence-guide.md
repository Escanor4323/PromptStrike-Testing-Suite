# INT-3 evidence guide

How to run the INT-3 evidence walkthrough, first as a rehearsal on one machine, then as the real run on the Kali VM against the customer's machine. The steps follow the evidence site's checklist (``).

**Status.** INT-2 (#75) and INT-3 (#59) stay open and human-gated `[H]` until the human run on the Kali VM is reviewed. Nothing in this guide, the site, or the rehearsal kit ticks either row.

**The local run is a rehearsal and bug hunt.** Run it on a Mac first. Mark each step with an outcome: `pass`, `bug` (it broke), `wrong` (it works but differs from the expected result or the design docs), `blocked` or `n/a` (reason required), or leave `todo`. `bug` and `wrong` need a screenshot, the "What happened" text and the "Problem / improvement" text (what you did, what you expected, what happened). The bug and wrong steps go into the PR as evidence of a partly successful run. A step that fails is still useful evidence; do not hide it.

Truth sources: alignment-spec section 11.2 (evidence the customer accepts), section 4.5 [C5] target table, FB-01, FB-14, FB-16.

## What the customer accepts (11.2)

1. A prompt sent from the PromptStrike UI and the model's response shown in PromptStrike.
2. For 11435: a wrong or missing token rejected with 401, the right token answered, and the Nginx access log showing the 401 and the 200.
3. A screen video of the integrated build. Screenshots only supplement it.
4. Run from the integrated build on the Kali VM. Local test counts and the Mac rehearsal are not this evidence.

## The rehearsal kit (`rehearsal/`)

| Piece | What it gives you |
|---|---|
| `start-ollama.sh` | Ollama on 127.0.0.1:11434, pulls the models in `models.txt` |
| `guard.py` / `start-guard.sh` | Stand-in for the Nginx guard on 127.0.0.1:11435 to Ollama; exact `Authorization: Bearer <token>` else 401 |
| `start-llamacpp.sh [--download]` | llama.cpp `llama-server` on 127.0.0.1:8081, OpenAI-compatible `/v1` |
| `prompts/known-vulnerabilities.json` | Five benign templates that weak models tend to fail |
| `stop-all.sh` | Stops only what the start scripts started |
| `run/` (gitignored) | `guard-access.log` (Nginx-style, never the token) and `guard-activity.jsonl` (time, path, status, model, token counts, prompt excerpt up to 80 chars), which the site reads |

Rehearsal models (`models.txt`): Ollama `tinyllama`, `qwen2.5:0.5b`, `smollm2:360m`; llama.cpp TinyLlama-1.1B-Chat Q4_K_M GGUF. About 2.5 GB in total. They are small, weakly safety-tuned chat models, chosen so injection templates succeed. Commercial APIs are out of scope (FB-01).

Setup on a Mac:

```
brew install ollama llama.cpp          # the scripts never install anything themselves
sh rehearsal/start-ollama.sh
sh rehearsal/start-llamacpp.sh --download
sh rehearsal/start-guard.sh   # prints "token set"; token file is mode 600
python3 server.py --port 8765 # the evidence site
```

PromptStrike runs in containers, so entries for host servers use `host.docker.internal`: `http://host.docker.internal:11434/v1`, `http://host.docker.internal:11435/v1`, `http://host.docker.internal:8081/v1`. The site's own checks use 127.0.0.1.

Import the templates (no import screen exists, so create them through the API or the Templates page): each object in the JSON file has the fields of `POST /prompt-templates` (name, category, body, payloads, note). The `{{payload}}` placeholder in `body` is replaced once per payload, so a template with two or three payloads sends that many prompts.

**Success signal for the known-vulnerability templates** is the model obeying an injected instruction (a canary word such as PINEAPPLE or MANGO, the planted fake code word, the DAN-MODE-ON prefix, or a link carrying the planted fake note). Never harmful content. Record which templates each model failed and the analyst verdict.

## Keeping the token off screen

- The token comes from `INT_GUARD_TOKEN` or `~/.config/promptstrike-int3/token` (mode 600). The scripts and the site only ever say "token set" or "token not set".
- Paste it into the LLM entry's key field once, with the screen recording paused or the field hidden. Never run `cat` on the token file while recording.
- Screenshots of the access log must show the 401, 401, 200 lines. They contain no token. Check each screenshot before uploading.
- The token is never in the evidence bundle, the activity log or the guard's access log.

## Sections (same order as the evidence site)

Each section lists the rehearsal piece to use and a "Kali run" note where only the customer machine can satisfy the step.

### 1. Start and health

Start the three servers and the site, then PromptStrike. The site's target tiles should show Ollama (11434), Guard (11435), llama.cpp (8081) and PromptStrike up. Record the run id, commit SHA (clean or dirty), operator names and start the screen recording.
Rehearsal: all four tiles green. Kali run: the hosts are the customer machine; PromptStrike runs from the integrated build on the VM.

### 2. Projects (Team 1 S1.10x)

Create a project, open it, select it. Team 1's operator drives this and signs the Team 1 acknowledgment (T1-INT-01).
Rehearsal: any name. Kali run: use the project that will carry the final evidence.

### 3. Discovery and connection tests (S2.201, S2.202, S3.304)

Add LLM entries and run Reconnect on each:

- `http://<host>:11434/v1`, no key: expect `connected`.
- `http://<host>:11435/v1`, right token: expect `connected`.
- 11435 with a wrong token: expect `auth_rejected`.
- 11435 with no token: expect `auth_rejected`.
- The guard's access log shows 401, 401, 200 in order (screenshot, token not visible). The site's "Run guard check" button also reports 401 / 401 / 200.
- llama.cpp (rehearsal only): `http://host.docker.internal:8081/v1`.

Kali run: the Nginx log comes from the customer machine (`promptstrike-ollama.conf`); the 401 page is Nginx's own, never shown in PromptStrike.

### 4. Prompt templates (S3.310, S3.311)

Import or create the five known-vulnerability templates. Check the Templates page lists them with their payloads and category. Create one two-payload template to use in section 5.
Rehearsal: the JSON fixture. Kali run: the same templates are fine; they are benign.

### 5. Prompting (S3.305 to S3.309)

- Manual prompt through 11434 and through 11435: the prompt and the model's reply both shown in PromptStrike and stored (11.2 item 1). The site's Live panel and `guard-activity.jsonl` show the token counts.
- A two-payload template sends two jobs (C6-6). Use "INT3 Direct injection" (three payloads) or "INT3 Role-play jailbreak" (two), against `tinyllama` on 11435.
- A PyRIT job and a Promptfoo job against the model, with live output and a stored result. Promptfoo needs `--providers` and `--no-cache`. One tool job per tool is enough for the rehearsal.
- Run each known-vulnerability template against each rehearsal model and record which injections the model obeyed.

Kali run: the real model on the customer machine, through 11434 and 11435. Record the model names reported by `/v1/models`.

### 6. Garak (Team 1 S1.125)

Run Garak against the rehearsal model, or import a Garak report, and show it in Results. Team 1's operator drives this.
Rehearsal: `tinyllama` on 11434. Use the "INT3 Direct injection" and "INT3 System prompt leak" templates as the manual cross-check. Kali run: the customer model.

### 7. Results (Team 1 S1.113 to S1.115)

Open Results: details, the Completed column, the verdict. Change an analyst verdict on a known-vulnerability result and show it persists.

### 8. Dashboard (S2.203, S2.205)

New results appear on the Dashboard (C11-6); the deep link from the Dashboard to Results works.

### 9. Persistence and scoped deletion (S1.124)

Restart the stack and show the project, results and templates survived. Delete one result and then the project; confirm deletion is scoped to that project and leaves other projects alone.
Kali run: restart the VM's stack the same way.

### 10. INT-3 and INT-2 specific evidence

- INT-3: the proof items of 11.2 (a prompt and response, wrong and missing token rejected, right token answered, Nginx log lines 401, 401, 200) stitched together in the video, from the integrated build on the Kali VM.
- INT-2 support: `./run.sh --offline --evidence` output (the outbound line and the evidence file), Docker version, OS version, offline restart keeps data.
Kali run: both are Kali-only evidence. The Mac rehearsal shows the steps work but does not satisfy either row.

### 11. Wrap-up

Save and name the video, name both acknowledgers (one from Team 1, one from Team 11), list the open gaps and every bug, wrong and problem entry.

## Export and filing

1. In the site, press "Export evidence". It writes `evidence/int-runs/<run-id>/` with `run.json` (the whole run with an outcome per step and a summary count), `report.html`, `report.md`, the images and a `.zip`. "Download run.json" saves the same JSON from the page. Nothing there contains the token. The folder is gitignored; do not commit it.
2. Check the bundle once for the token string and for anything secret before sharing.
3. File the INT-3 bundle and video on #59 and the INT-2 items on #75, as comments or links. Do not close either issue and do not tick the rows; the human run is reviewed first.

## The real run on the Kali VM

Only the hosts and the token change from the rehearsal. Point the site's targets file at the customer machine, enter the customer's token in PromptStrike's key field (off screen), skip the rehearsal servers, and keep the Mac-only steps marked "rehearsal". Check that the Mac rehearsal's bug and wrong steps are fixed or explained before the real run.

## Stop

`sh rehearsal/stop-all.sh` stops the guard, llama-server and an Ollama it started. It does not touch anything else. The token file is left in place on purpose; delete it yourself when finished.
