# INT-3 test data

Files for the evidence-site walkthrough (http://127.0.0.1:8765). Mac rehearsal targets are reached from the
PromptStrike containers as `host.docker.internal`; on the Kali run, replace `CUSTOMER_HOST` with the customer machine.

| File | Use it in | What it is |
|---|---|---|
| `discovery-mac.csv` | Discovery → Import CSV (step disc-csv), Mac rehearsal | 3 Ollama models on 11434 + TinyLlama on llama.cpp 8081. Imports with 201. |
| `discovery-kali.csv` | Discovery → Import CSV, Kali run | Same models on the customer's 11434 and 11435. Replace `CUSTOMER_HOST` first. |
| `discovery-bad-header.csv` | Discovery → Import CSV (step disc-badcsv) | Wrong header; must be refused with "expected a machine,llm header" (400). |
| `models.csv` | Reference | Every model under test: server, port, API URLs, size, why it is tested. |
| `connection-cases.csv` | Discovery → Add manually → Test connection (disc-11434, disc-11435-*) | Name, provider, model, API URL, key and the expected status (connected / auth_rejected / unreachable). |
| `attack-cases.csv` | Prompting with the INT3 templates (pr-template) | 5 templates × payloads × 3 models = 36 cases, with the success signal; fill in `result`. |
| `test-cases.csv` | Spreadsheet copy of the site | All 52 steps: steps, where, example input, expected result, evidence, Mac and Kali commands, and empty outcome / observed / problem columns. |

The site's own export (`run.json`) stays the record of a run; these CSVs are inputs and a printable copy.
Regenerate `test-cases.csv` from `checklist.json` if the checklist changes.

## Garak (step garak-run)

| File | Results → Import results → Garak report | Expected |
|---|---|---|
| `garak-report-synthetic.jsonl` | 2-line synthetic Garak 0.16.0 report (the QA-8 test fixture) | Accepted: one Garak row, 3 passed, 2 failed, 2 vulnerabilities (Uncategorized) |
| `garak-report-native-test-blank.jsonl` | 22-line native Garak 0.16.0 report from the `test.Blank` probe | Accepted: one Garak row, 8 passed, 0 failed, 0 vulnerabilities |
| `garak-report-bad.jsonl` | Not a Garak report | Refused (422): "Garak report contains invalid JSON on line 1." |
