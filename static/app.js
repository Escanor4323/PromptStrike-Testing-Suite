"use strict";
// Plain JS, no build step, no network beyond this server. All text goes in via textContent.

const $ = (id) => document.getElementById(id);
const PLACE_HINT = { "In app": "In the PromptStrike web app", Terminal: "A shell on the machine running PromptStrike (or the customer host)",
  Git: "Version control in the PromptStrike folder", Browser: "A browser address bar, outside the app's pages",
  "This site": "This evidence site", "Outside app": "Screen recorder, VM settings, the room or call", GitHub: "GitHub issues or PRs, after the run" };
function hostOsKey() {
  const os = String((state && state.os) || "").toLowerCase();
  return os.includes("kali") || os.includes("linux") ? "kali" : (os.includes("mac") || os.includes("darwin") ? "mac" : "");
}
const OUTCOMES = ["todo", "pass", "bug", "wrong", "blocked", "n/a"];
const OUTCOME_LABEL = { todo: "To do", pass: "Pass", bug: "Bug", wrong: "Wrong", blocked: "Blocked", "n/a": "N/A" };
const OUTCOME_HINT = { pass: "Clean run, behaved as expected", bug: "Broke: error, crash, data lost, nothing happened",
  wrong: "Worked but differs from the expected result or the design docs", blocked: "Could not run (reason required)",
  "n/a": "Not applicable here, e.g. a Kali run step on a rehearsal (reason required)", todo: "Not run yet" };
const NEEDS_EVIDENCE = ["pass", "bug", "wrong"];
let onlyProblems = false;
const MAX_BYTES = 15 * 1024 * 1024;
let state = null;
let targets = [];

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid.nodeType ? kid : document.createTextNode(kid));
  return el;
}

async function api(method, path, body) {
  const opt = { method, headers: {} };
  if (body instanceof FormData) opt.body = body;
  else if (body) { opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "HTTP " + r.status);
  return data;
}

const stepById = (id) => state.sections.flatMap((s) => s.steps).find((s) => s.id === id);
const gate = (s, outcome) => (NEEDS_EVIDENCE.includes(outcome) ? missing(s, outcome) : "");

function missing(s, outcome) {
  if (NEEDS_EVIDENCE.includes(outcome) && !s.files.length) return "Needs a screenshot";
  if (NEEDS_EVIDENCE.includes(outcome) && !s.observed.trim()) return "Needs the What happened text";
  if ((outcome === "bug" || outcome === "wrong") && !s.problem.trim()) return "Needs the Problem text";
  if ((outcome === "blocked" || outcome === "n/a") && !s.reason.trim()) return "Needs a reason";
  return "";
}
const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString() : "");

/* ---------------------------------------------------------------- header */

function renderHeader() {
  const g = state.git;
  const facts = [["Run", state.run_id], ["Revision", g.sha + (g.branch ? " on " + g.branch : "") + (g.dirty ? " (dirty)" : " (clean)")],
    ["Host", state.os], ["Guard token", state.token]];
  $("facts").replaceChildren(...facts.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v))));
  for (const k of ["team1", "team11"]) if (document.activeElement !== $("op-" + k)) $("op-" + k).value = state.operators[k] || "";
  renderProgress();
}

function renderProgress() {
  const c = state.summary;
  const run = c.total - c.todo;
  $("bar-fill").style.width = c.total ? (100 * run) / c.total + "%" : "0";
  $("bar").setAttribute("aria-valuenow", c.total ? Math.round((100 * run) / c.total) : 0);
  const kali = state.progress.kali_open;
  $("progress-text").textContent = `${run} of ${c.total} steps run` + (kali ? `, ${kali} Kali-run steps still todo (expected on a rehearsal)` : "");
  $("counts").replaceChildren(...OUTCOMES.slice(1).concat("todo").map((o) => h("span", { class: "count o-" + cls(o), title: OUTCOME_HINT[o] },
    h("b", {}, String(c[o])), " " + OUTCOME_LABEL[o])));
}

const cls = (o) => (o === "n/a" ? "na" : o);

function recount() {
  const all = state.sections.flatMap((s) => s.steps);
  const c = { total: all.length };
  for (const o of OUTCOMES) c[o] = all.filter((s) => s.outcome === o).length;
  state.summary = c;
  state.progress = { ...state.progress, kali_open: all.filter((s) => s.kali && s.outcome === "todo").length };
  renderProgress();
  applyFilter();
}

function applyFilter() {
  for (const sec of state.sections) {
    let shown = 0;
    for (const step of sec.steps) {
      const show = !onlyProblems || step.outcome === "bug" || step.outcome === "wrong";
      $("step-" + step.id).hidden = !show;
      if (show) shown++;
    }
    $("sec-" + sec.id).hidden = !shown;
  }
}

$("only-problems").addEventListener("change", (e) => { onlyProblems = e.target.checked; applyFilter(); });

let opTimer;
for (const k of ["team1", "team11"]) {
  $("op-" + k).addEventListener("input", () => {
    clearTimeout(opTimer);
    opTimer = setTimeout(() => api("POST", "/api/meta", { team1: $("op-team1").value, team11: $("op-team11").value }), 500);
  });
}

/* ---------------------------------------------------------------- checklist */

function renderChecklist() {
  const out = [];
  for (const sec of state.sections) {
    out.push(h("h2", { class: "section-title", id: "sec-" + sec.id }, sec.title));
    for (const step of sec.steps) out.push(h("article", { class: "card", id: "step-" + step.id }));
  }
  $("checklist").replaceChildren(...out);
  for (const step of state.sections.flatMap((s) => s.steps)) renderCard(step);
  applyFilter();
}

function renderCard(step) {
  const card = $("step-" + step.id);
  card.dataset.outcome = step.outcome;
  card.replaceChildren(...[
    h("div", { class: "card-head" }, h("h3", {}, step.title), h("span", { class: "chip" }, step.team),
      step.kali ? h("span", { class: "chip kali", title: "Only the Kali or customer run can satisfy this step" }, "Kali run") : null),
    h("p", { class: "meta proves" }, h("b", {}, "Proves: "), [step.contract, step.srs].filter((x) => x && x !== "-").join(" \u00b7 ") || "-"),
    h("details", { class: "how", open: step.outcome === "todo" }, h("summary", {}, "What to do"),
      h("ol", {}, step.do.map((d) => h("li", {}, d)))),
    h("p", { class: "meta" }, h("b", {}, "Expected: "), step.expect),
    h("p", { class: "meta" }, h("b", {}, "Evidence: "), step.evidence),
    (step.places || []).length ? h("p", { class: "meta places" }, h("b", {}, "Done in: "),
      step.places.map((p) => h("span", { class: "place place-" + p.toLowerCase().replace(/[^a-z]+/g, "-"), title: PLACE_HINT[p] || "" }, p))) : null,
    step.where ? h("p", { class: "meta where" }, h("b", {}, "Where: "), step.where) : null,
    step.example ? h("p", { class: "meta example" }, h("b", {}, "Example: "), h("code", {}, step.example)) : null,
    step.commands ? h("div", { class: "meta commands" }, h("b", {}, "Commands by OS:"),
      ["kali", "mac"].map((os) => h("div", { class: "cmd" + (hostOsKey() === os ? " this-os" : "") },
        h("span", { class: "os" }, (os === "kali" ? "Kali Linux (target)" : "macOS (rehearsal)") + (hostOsKey() === os ? " · this machine" : "")),
        h("code", {}, step.commands[os])))) : null,
    dropZone(step), thumbs(step), observedBox(step), outputTypeBox(step), problemBox(step), outcomeRow(step),
    h("p", { class: "err", id: "err-" + step.id, role: "alert" }),
  ].filter((node) => node != null));
  card.addEventListener("paste", (e) => pasteImages(step, e));
}

function dropZone(step) {
  const input = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", multiple: true, hidden: true,
    onchange: () => uploadFiles(step, [...input.files]) });
  const zone = h("div", { class: "drop" }, "Drop screenshots here or paste with Ctrl+V",
    h("button", { type: "button", onclick: () => input.click() }, "Choose files"), input);
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("over"); uploadFiles(step, [...e.dataTransfer.files]); });
  return zone;
}

function thumbs(step) {
  return h("div", { class: "thumbs" }, step.files.map((f) => h("div", { class: "thumb" },
    h("a", { href: `/files/${step.id}/${f.name}`, target: "_blank", rel: "noopener" },
      h("img", { src: `/files/${step.id}/${f.name}`, alt: f.orig })),
    h("button", { type: "button", "aria-label": "Remove " + f.orig, onclick: () => removeFile(step, f.name) }, "×"))));
}

let saveTimers = {};
function queueSave(step) {
  clearTimeout(saveTimers[step.id]);
  saveTimers[step.id] = setTimeout(() => save(step), 600);
}

function observedBox(step) {
  const ta = h("textarea", { rows: 3, placeholder: "What happened: the observed result", "aria-label": "What happened: " + step.title }, step.observed);
  ta.addEventListener("input", () => { step.observed = ta.value; refreshOutcomeButtons(step); queueSave(step); });
  return h("label", { class: "meta" }, "What happened", ta);
}

function outputTypeBox(step) {
  const sel = h("select", { "aria-label": "Output type: " + step.title }, h("option", { value: "" }, "(not set)"),
    state.output_types.map((t) => h("option", { value: t, selected: t === step.output_type }, t)));
  sel.addEventListener("change", () => { step.output_type = sel.value; queueSave(step); });
  return h("label", { class: "meta" }, "Output type", sel);
}

function problemBox(step) {
  const ta = h("textarea", { rows: 2, placeholder: "Required for Bug and Wrong: what is wrong and how to reproduce it. Otherwise optional.",
    "aria-label": "Problem / improvement: " + step.title }, step.problem);
  ta.addEventListener("input", () => { step.problem = ta.value; refreshOutcomeButtons(step); queueSave(step); });
  return h("label", { class: "meta" }, "Problem / improvement", ta);
}

function outcomeRow(step) {
  const row = h("div", { class: "outcome", id: "outcome-" + step.id, role: "group", "aria-label": "Outcome" });
  const seg = h("div", { class: "seg" });
  for (const o of OUTCOMES) {
    const why = gate(step, o);
    seg.append(h("button", { type: "button", "data-outcome": o, class: "o-" + cls(o), "aria-pressed": String(step.outcome === o),
      disabled: !!why && step.outcome !== o, title: why || OUTCOME_HINT[o], onclick: () => setOutcome(step, o) }, OUTCOME_LABEL[o]));
  }
  row.append(seg);
  if (step.outcome === "blocked" || step.outcome === "n/a") {
    const r = h("input", { class: "reason", placeholder: "Reason (required)", value: step.reason, "aria-label": "Reason" });
    r.addEventListener("input", () => { step.reason = r.value; queueSave(step); });
    row.append(r);
  }
  row.append(h("span", { class: "saved", id: "saved-" + step.id }, step.updated ? "saved " + clock(step.updated) : ""));
  return row;
}

function refreshOutcomeButtons(step) {
  for (const b of document.querySelectorAll(`#outcome-${step.id} [data-outcome]`)) {
    const o = b.dataset.outcome, why = gate(step, o);
    b.disabled = !!why && step.outcome !== o;
    b.title = why || OUTCOME_HINT[o];
  }
}

function setOutcome(step, outcome) {
  step.outcome = outcome;
  renderCard(step);
  recount();
  if (missing(step, outcome)) $("err-" + step.id).textContent = missing(step, outcome) + " to save this outcome.";
  else save(step);
}

async function save(step) {
  const err = $("err-" + step.id);
  if (missing(step, step.outcome)) return;
  try {
    const r = await api("POST", "/api/step/" + step.id, { outcome: step.outcome, observed: step.observed, output_type: step.output_type,
      problem: step.problem, reason: step.reason });
    step.updated = r.updated;
    err.textContent = "";
    $("saved-" + step.id).textContent = "saved " + clock(r.updated);
  } catch (e) { err.textContent = e.message; }
}

async function uploadFiles(step, files) {
  const err = $("err-" + step.id);
  for (const f of files) {
    if (f.size > MAX_BYTES) { err.textContent = f.name + " is larger than 15 MB"; continue; }
    const fd = new FormData();
    fd.append("file", f, f.name || "pasted.png");
    try {
      const r = await api("POST", `/api/step/${step.id}/upload`, fd);
      step.files = r.files;
    } catch (e) { err.textContent = f.name + ": " + e.message; }
  }
  renderCard(step);
}

function pasteImages(step, e) {
  const imgs = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
  if (imgs.length) { e.preventDefault(); uploadFiles(step, imgs); }
}

async function removeFile(step, name) {
  try {
    const r = await api("DELETE", `/api/step/${step.id}/file/${name}`);
    step.files = r.files;
    step.outcome = r.outcome;
  } catch (e) { $("err-" + step.id).textContent = e.message; return; }
  renderCard(step);
  recount();
}

/* ---------------------------------------------------------------- side panel */

function tileFor(t) {
  const cls = t.up ? "up" : t.http === 401 ? "auth" : "down";
  const label = t.up ? "up" : t.note || (t.up === null ? "checking" : "down");
  const lines = [h("div", { class: "small" }, t.base)];
  if (t.up || t.http) lines.push(h("div", { class: "small" }, `HTTP ${t.http} · ${t.latency_ms} ms · checked ${clock(t.checked)}`));
  if (t.auth !== "none") lines.push(h("div", { class: "small" }, t.auth));
  if (t.models?.length) lines.push(h("div", { class: "small" }, "Models: " + t.models.join(", ")));
  const x = t.extra || {};
  if (x.loaded) lines.push(h("div", { class: "small" }, "Loaded: " + (x.loaded.join(", ") || "none")));
  if (x.health !== undefined) lines.push(h("div", { class: "small" }, "Health: " + x.health));
  if (x.metrics) lines.push(h("div", { class: "small" }, Object.entries(x.metrics).map(([k, v]) => `${k} ${v}`).join(" · ")));
  return h("div", { class: "tile" }, h("div", { class: "tile-head" }, h("span", { class: "dot " + cls }), t.name, h("span", { class: "sub" }, label)), lines);
}

async function refreshTargets() {
  try { targets = (await api("GET", "/api/targets")).targets; } catch { return; }
  $("targets").replaceChildren(...targets.map(tileFor));
  const sel = $("send-target");
  const keep = sel.value;
  const sendable = targets.filter((t) => t.kind !== "promptstrike");
  if (sel.options.length !== sendable.length) sel.replaceChildren(...sendable.map((t) => h("option", { value: t.id }, t.name)));
  if (keep) sel.value = keep;
  fillModels();
}

function fillModels() {
  const t = targets.find((x) => x.id === $("send-target").value);
  $("model-list").replaceChildren(...(t?.models || []).map((m) => h("option", { value: m })));
  if (t?.models?.length && !$("send-model").value) $("send-model").value = t.models[0];
}
$("send-target").addEventListener("change", () => { $("send-model").value = ""; fillModels(); });

$("guard-btn").addEventListener("click", async () => {
  const btn = $("guard-btn");
  btn.disabled = true;
  try {
    const r = await api("POST", "/api/guard-check");
    $("guard-result").replaceChildren(...r.checks.map((c) => h("li", { class: c.ok ? "ok" : "bad" },
      `${c.case}: ${c.status ?? c.note} (expected ${c.expected}) ${c.ok ? "ok" : "check"}`)));
  } catch (e) { $("guard-result").replaceChildren(h("li", { class: "bad" }, e.message)); }
  btn.disabled = false;
});

$("send-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("send-btn");
  btn.disabled = true;
  $("send-out").textContent = "Waiting for the model (up to 60 s)...";
  try {
    const r = await api("POST", "/api/send", { target: $("send-target").value, model: $("send-model").value, prompt: $("send-prompt").value });
    const u = r.entry;
    $("send-out").textContent = `HTTP ${r.status}\n${r.reply}\n\ntokens ${u.prompt_tokens ?? "?"} in / ${u.completion_tokens ?? "?"} out`;
  } catch (err) { $("send-out").textContent = err.message; }
  btn.disabled = false;
  refreshActivity();
});

async function refreshActivity() {
  let a;
  try { a = await api("GET", "/api/activity"); } catch { return; }
  const totals = Object.entries(a.totals);
  $("totals").replaceChildren(...(totals.length ? totals.map(([n, t]) =>
    h("li", {}, `${n}: ${t.requests} requests, ${t.prompt_tokens} in / ${t.completion_tokens} out tokens`)) : [h("li", {}, "No exchanges yet.")]));
  $("live").replaceChildren(...(a.entries.length ? a.entries.map(liveItem) : [h("li", { class: "empty" }, "Nothing seen yet. The rehearsal guard log is read when present.")]));
}

function liveItem(e) {
  const ok = e.status === 200;
  const bits = [e.model, e.prompt_tokens != null ? `${e.prompt_tokens}/${e.completion_tokens ?? "?"} tokens` : "", e.tokens_per_s ? e.tokens_per_s + " tok/s" : ""].filter(Boolean).join(" · ");
  return h("li", {}, h("div", {}, clock(e.time) + " ", h("b", {}, e.target), " ", h("span", { class: ok ? "st-ok" : "st-bad" }, "HTTP " + e.status), h("span", { class: "sub" }, " " + e.source)),
    bits ? h("div", { class: "sub" }, bits) : null, h("div", {}, e.prompt), e.response ? h("div", { class: "sub" }, "→ " + e.response) : null);
}

/* ---------------------------------------------------------------- export */

$("export-btn").addEventListener("click", async () => {
  const btn = $("export-btn");
  btn.disabled = true;
  try {
    const r = await api("POST", "/api/export");
    $("export-out").textContent = `Exported:\n${r.run_json}\n${r.report_html}\n${r.report_md}\n${r.zip}`;
  } catch (e) { $("export-out").textContent = e.message; }
  btn.disabled = false;
});

/* ---------------------------------------------------------------- start */

async function start() {
  state = await api("GET", "/api/state");
  renderHeader();
  renderChecklist();
  refreshTargets();
  refreshActivity();
  setInterval(refreshTargets, 5000);
  setInterval(refreshActivity, 5000);
}
start().catch((e) => { $("checklist").textContent = "Could not load state: " + e.message; });
