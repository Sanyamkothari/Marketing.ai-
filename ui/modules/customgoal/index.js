// Custom goals (v1 prototype): `#/goals/new`, the page a goal typed on New campaign opens.
//
//   1 The words      - drafted on the server (POST /goal-drafts); a ready-made goal that already fits is offered first.
//   2 The data       - one of the client's files, or a new one.
//   3 The review card - the draft on that file (POST /goal-drafts/ground): one sentence whose window and "who" are
//                      editable in place, the real numbers, the checks with one-click fixes, the actions per group.
//   4 Approve        - POST /custom-goals saves the goal and its table; the usual campaign run then trains it, and
//                      the browser goes to that run's progress page, as the wizard does.
//
// Nothing is trained or saved before the person presses "Looks right, start training", and the server works every
// number out again from the file before it saves anything.

import { esc } from "../../dom.js";
import { postUpload } from "../../api.js";
import { getUploads } from "../data/api.js";
import { postCampaignRun, request } from "../campaigns/wizard_api.js";
import { runHref } from "../campaigns/run_rules.js";
import { announceRegistration, registerModule } from "../router.js";
import { EXAMPLES } from "./box.js";

export const ROUTES = ["goals"];
export const TEXT_KEY = "marketing-ai.custom-goal-text";
const STYLE_ID = "cg-styles";
/** Uploads are stored against a goal for their size limit only; the order log is read by the custom goal itself. */
const UPLOAD_GOAL = "retail-win-back";
const DERIVED = /\((prepared|custom goal table)\)\s*$/i;

const post = (path, body) =>
  request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

const state = {
  text: "",
  draft: null,
  matches: [],
  windows: [30, 60, 90, 120, 180],
  lookbacks: [30, 60, 90, 180, 365],
  uploads: null,
  uploadId: "",
  grounding: null,
  actions: null,
  stage: "Retain",
  busy: "",
  error: null,
};

const fmt = (n) => Number(n || 0).toLocaleString("en-IN");
const pct = (r) => `${Math.round((r || 0) * 100)}%`;

function errorHtml() {
  if (!state.error) return "";
  return `<div class="cg-error" role="alert"><b>That did not work.</b> ${esc(state.error.message || String(state.error))}</div>`;
}

function headHtml() {
  return `<div class="head"><div class="titles"><nav class="crumbs" aria-label="Breadcrumb"><a href="#/campaigns">Campaigns</a><span class="sep" aria-hidden="true">›</span><a href="#/campaigns/new">New campaign</a><span class="sep" aria-hidden="true">›</span><span class="cur" aria-current="page">Your own goal</span></nav><h1 class="h1">Your own goal</h1><p class="desc">Describe it in your words. It is drafted, checked against your data, and trained only after you approve it.</p></div></div><div class="rule"></div>`;
}

function wordsHtml() {
  const chips = EXAMPLES.map(
    (e) => `<button type="button" class="cg-chip" data-cg-example="${esc(e)}">${esc(e)}</button>`,
  ).join("");
  return `<section class="card cg-card"><form id="cg-draft-form" class="cg-form" novalidate>
    <label class="cg-label" for="cg-words">1 · What do you want to achieve?</label>
    <div class="cg-row"><input id="cg-words" class="cg-input" maxlength="400" autocomplete="off" value="${esc(state.text)}" placeholder="e.g. Customers who will buy in the next 30 days"><button class="btn primary" type="submit"${
      state.busy ? " disabled" : ""
    }>${state.busy === "draft" ? "Drafting…" : "Draft it"}</button></div>
    ${state.draft ? "" : `<div class="cg-chips">${chips}</div>`}
  </form></section>`;
}

function matchesHtml() {
  if (!state.matches.length) return "";
  const items = state.matches
    .map(
      (m) =>
        `<li><span><b>${esc(m.name)}</b> <span class="cg-quiet">(matched: ${esc(m.why)})</span></span><a class="btn secondary sm" href="#/campaigns/new/customers/${encodeURIComponent(
          m.id,
        )}">Use this goal</a></li>`,
    )
    .join("");
  return `<section class="card cg-card cg-matches" data-cg-matches><h2 class="cg-h">This sounds like a ready-made goal</h2><p class="cg-quiet">Ready-made goals are tested and tuned, so they are the better choice when one fits.</p><ul>${items}</ul><p class="cg-quiet">Not quite? Carry on below with your own goal.</p></section>`;
}

function draftHtml() {
  if (!state.draft) return "";
  const notes = (state.draft.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
  const options = (state.uploads || [])
    .map(
      (u) =>
        `<option value="${esc(u.upload_id)}"${u.upload_id === state.uploadId ? " selected" : ""}>${esc(u.file_name)} · ${fmt(
          u.row_count,
        )} rows${u.created_at ? ` · added ${esc(String(u.created_at).slice(0, 10))}` : ""}</option>`,
    )
    .join("");
  return `<section class="card cg-card" data-cg-draft>
    <h2 class="cg-h">2 · The draft, and your data</h2>
    <p class="cg-sentence">${esc(state.draft.sentence)}</p>
    ${notes ? `<ul class="cg-notes">${notes}</ul>` : ""}
    <p class="cg-quiet">To check it, choose a file of orders or visits with a <b>customer ID</b> and a <b>date</b> on each row (an amount helps).</p>
    <div class="cg-data">
      <label class="cg-field"><span>Your file</span><select id="cg-upload"><option value="">Choose a file…</option>${options}</select></label>
      <label class="cg-field cg-file"><span>or add a new one</span><input id="cg-new-file" type="file" accept=".csv,.xlsx,.parquet"></label>
      <button class="btn primary" id="cg-ground" type="button"${!state.uploadId || state.busy ? " disabled" : ""}>${
        state.busy === "ground" ? "Checking…" : "Check against my data"
      }</button>
    </div>
  </section>`;
}

function select(id, values, current, label) {
  const opts = values
    .map((v) => `<option value="${v === null ? "all" : v}"${v === current ? " selected" : ""}>${esc(label(v))}</option>`)
    .join("");
  return `<select class="cg-inline" id="${id}">${opts}</select>`;
}

function reviewHtml() {
  const g = state.grounding;
  if (!g) return "";
  const d = g.draft;
  const did = d.action === "come back" ? "buy again" : d.action;
  const whoSel = select(
    "cg-who",
    d.outcome === "happens" ? [null, ...state.lookbacks] : state.lookbacks,
    d.lookback_days,
    (v) => (v === null ? "at least once" : `in the last ${v} days`),
  );
  const winSel = select("cg-window", state.windows, d.window_days, (v) => `${v} days`);
  const sentence = `Predict customers who ${d.action === "be active" ? "were active" : "bought"} ${whoSel} and <b>${
    d.outcome === "happens" ? "will" : "won't"
  } ${esc(did)}</b> in the next ${winSel}.`;
  const checks = g.checks
    .map((c) => `<li class="${c.ok ? "ok" : "bad"}"><span aria-hidden="true">${c.ok ? "✓" : "✕"}</span> ${esc(c.message)}</li>`)
    .join("");
  const fixes = (g.fixes || [])
    .map(
      (f) =>
        `<button type="button" class="btn secondary sm" data-cg-fix="${f.window_days}|${f.lookback_days ?? "all"}">${esc(f.label)} → ${fmt(
          f.matches,
        )} customers, ${fmt(f.positives)} did it</button>`,
    )
    .join("");
  const cols = g.columns;
  const value = cols.amount ? cols.amount : cols.quantity && cols.unit_price ? `${cols.quantity} × ${cols.unit_price}` : "none";
  const a = state.actions || { high: "", medium: "", low: "" };
  const stages = ["Acquisition", "Growth", "Retain"]
    .map((s) => `<option${s === state.stage ? " selected" : ""}>${s}</option>`)
    .join("");
  return `<section class="card cg-card cg-review" data-cg-review>
    <h2 class="cg-h">3 · Review and approve</h2>
    <p class="cg-sentence cg-editable">${sentence}</p>
    <div class="cg-stats">
      <div><b>${fmt(g.matches)}</b><span>customers match</span></div>
      <div><b>${pct(g.rate)}</b><span>did this (${fmt(g.positives)})</span></div>
      <div><b>${fmt(g.history_days)} days</b><span>of history, to ${esc(g.history_end)}</span></div>
      <div><b>${esc(g.snapshot_date)}</b><span>learned as of</span></div>
    </div>
    <ul class="cg-checks">${checks}</ul>
    ${fixes ? `<div class="cg-fixes"><p class="cg-quiet">One click fixes it:</p>${fixes}</div>` : ""}
    <p class="cg-quiet">Columns used: customer <b>${esc(cols.entity)}</b> · date <b>${esc(cols.date)}</b>${
      cols.order ? ` · order <b>${esc(cols.order)}</b>` : ""
    } · value <b>${esc(value)}</b></p>
    <div class="cg-actions">
      <p class="cg-label">Then, for each group</p>
      <label class="cg-field"><span>High</span><input id="cg-a-high" maxlength="80" value="${esc(a.high)}"></label>
      <label class="cg-field"><span>Medium</span><input id="cg-a-medium" maxlength="80" value="${esc(a.medium)}"></label>
      <label class="cg-field"><span>Low</span><input id="cg-a-low" maxlength="80" value="${esc(a.low)}"></label>
      <label class="cg-field"><span>Show it under</span><select id="cg-stage">${stages}</select></label>
    </div>
    <div class="cg-approve"><button class="btn primary" id="cg-approve" type="button"${g.ready && !state.busy ? "" : " disabled"}>${
      state.busy === "approve" ? "Starting…" : "Looks right, start training"
    }</button>${g.ready ? "" : `<span class="cg-quiet">Fix the checks above first.</span>`}</div>
  </section>`;
}

function pageHtml() {
  return `<main class="screen cg" data-module="custom-goal">${headHtml()}<div class="cg-stack">${errorHtml()}${wordsHtml()}${matchesHtml()}${draftHtml()}${reviewHtml()}</div></main>`;
}

let app = null;
function paint() {
  if (!app) return;
  app.innerHTML = pageHtml();
}

function fail(error) {
  state.busy = "";
  state.error = error;
  paint();
}

async function drawDraft(text) {
  state.text = text.trim();
  if (state.text.length < 3) return;
  state.busy = "draft";
  state.error = null;
  state.grounding = null;
  paint();
  try {
    const answer = await post("/goal-drafts", { text: state.text });
    state.draft = answer.draft;
    state.matches = answer.matches || [];
    state.windows = answer.windows || state.windows;
    state.lookbacks = answer.lookbacks || state.lookbacks;
    state.stage = answer.draft.outcome === "happens" ? "Growth" : "Retain";
    state.actions = {
      high: answer.draft.outcome === "happens" ? "Encourage it: best offer" : "Win them back now: retention offer",
      medium: "Reminder e-mail",
      low: "No action",
    };
    if (state.uploads === null) {
      try {
        // files the app built from another file (a prepared table, a custom goal's own table) are one row per
        // customer, never an order history: they are left out of the choice
        state.uploads = (((await getUploads(50)) || {}).uploads || []).filter((u) => !DERIVED.test(u.file_name || ""));
      } catch {
        state.uploads = [];
      }
    }
    state.busy = "";
    paint();
  } catch (error) {
    fail(error);
  }
}

async function drawGrounding(changes = {}) {
  if (!state.uploadId || !state.draft) return;
  state.busy = "ground";
  state.error = null;
  paint();
  try {
    const body = { draft: state.grounding ? state.grounding.draft : state.draft, upload_id: state.uploadId, ...changes };
    state.grounding = await post("/goal-drafts/ground", body);
    state.draft = state.grounding.draft;
    state.busy = "";
    paint();
  } catch (error) {
    state.grounding = null; // never leave the last file's numbers beside a refusal
    fail(error);
  }
}

async function addFile(file) {
  state.busy = "ground";
  state.error = null;
  paint();
  try {
    const upload = await postUpload(file, UPLOAD_GOAL, "train");
    state.uploads = [upload, ...(state.uploads || [])];
    state.uploadId = upload.upload_id;
    state.busy = "";
    await drawGrounding();
  } catch (error) {
    fail(error);
  }
}

async function approve() {
  const g = state.grounding;
  if (!g || !g.ready) return;
  const read = (id) => (app.querySelector(id) || {}).value || "";
  state.actions = { high: read("#cg-a-high"), medium: read("#cg-a-medium"), low: read("#cg-a-low") };
  state.stage = read("#cg-stage") || state.stage;
  state.busy = "approve";
  state.error = null;
  paint();
  try {
    const saved = await post("/custom-goals", {
      draft: g.draft,
      upload_id: state.uploadId,
      sentence: g.draft.sentence,
      actions: state.actions,
      stage: state.stage,
    });
    const created = await postCampaignRun({
      use_case: saved.goal.id,
      upload_id: saved.upload.upload_id,
      primary_key: "customer_id",
      target: "outcome",
    });
    state.busy = "";
    window.location.hash = runHref(created.record.campaign_run_id);
  } catch (error) {
    fail(error);
  }
}

function wire(root) {
  root.addEventListener("submit", (event) => {
    if (event.target.id !== "cg-draft-form") return;
    event.preventDefault();
    drawDraft(root.querySelector("#cg-words").value);
  });
  root.addEventListener("change", (event) => {
    const t = event.target;
    if (t.id === "cg-upload") {
      state.uploadId = t.value;
      state.grounding = null;
      drawGrounding();
    } else if (t.id === "cg-new-file" && t.files && t.files[0]) {
      addFile(t.files[0]);
    } else if (t.id === "cg-window") {
      drawGrounding({ window_days: Number(t.value) });
    } else if (t.id === "cg-who") {
      drawGrounding({ lookback_days: t.value === "all" ? null : Number(t.value) });
    } else if (t.id === "cg-stage") {
      state.stage = t.value;
    } else if (t.id && t.id.startsWith("cg-a-") && state.actions) {
      state.actions[t.id.slice(5)] = t.value;
    }
  });
  root.addEventListener("click", (event) => {
    const t = event.target.closest("button");
    if (!t || !root.contains(t)) return;
    if (t.dataset.cgExample) {
      drawDraft(t.dataset.cgExample);
    } else if (t.dataset.cgFix) {
      const [w, lb] = t.dataset.cgFix.split("|");
      drawGrounding({ window_days: Number(w), lookback_days: lb === "all" ? null : Number(lb) });
    } else if (t.id === "cg-ground") {
      drawGrounding();
    } else if (t.id === "cg-approve") {
      approve();
    }
  });
}

// --- the box on New campaign: its submit and its example chips open this page with the words --------------------------

function openWith(text) {
  try {
    window.sessionStorage.setItem(TEXT_KEY, text);
  } catch {
    // blocked storage: the page opens with an empty box
  }
  window.location.hash = "#/goals/new";
}

document.addEventListener("submit", (event) => {
  if (!event.target || event.target.id !== "cg-start") return;
  event.preventDefault();
  const input = event.target.querySelector("#cg-text");
  const text = input ? input.value.trim() : "";
  if (text.length >= 3) openWith(text);
  else if (input) input.focus();
});
document.addEventListener("click", (event) => {
  const chip = event.target && event.target.closest && event.target.closest("[data-cg-box] [data-cg-example]");
  if (chip) openWith(chip.dataset.cgExample);
});

const CSS = `
.cg-box{padding:24px 28px;margin-bottom:28px}
.cg-form{display:flex;flex-direction:column;gap:10px}
.cg-label{font-weight:700;font-size:16px;color:var(--ink)}
.cg-hint,.cg-quiet{margin:0;color:var(--muted);font-size:14px;line-height:22px}
.cg-row{display:flex;gap:12px;align-items:center}
.cg-input{flex:1 1 auto;min-width:0;height:48px;padding:0 16px;font-size:16px}
.cg-chips{display:flex;flex-wrap:wrap;gap:8px}
.cg-chip{border:1px solid var(--line2);background:var(--surface);border-radius:999px;padding:6px 14px;font:inherit;font-size:13px;color:var(--ink2);cursor:pointer}
.cg-chip:hover{border-color:var(--brand-blue);color:var(--brand-blue)}
.cg-or{margin:0 0 12px;font-size:13px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.cg-stack{display:flex;flex-direction:column;gap:20px}
.cg-card{padding:24px 28px}
.cg-h{margin:0 0 10px;font-size:20px}
.cg-sentence{margin:4px 0 12px;font-size:20px;line-height:32px;color:var(--ink)}
.cg-inline{display:inline-block;width:auto;height:36px;padding:0 8px;margin:0 2px;font:inherit;font-size:17px;font-weight:700;color:var(--brand-blue);border:1px solid var(--brand-200);border-radius:8px;background:var(--brand-50)}
.cg-notes{margin:0 0 12px;padding-left:18px;color:var(--ink2);font-size:14px}
.cg-data{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-end;margin-top:12px}
.cg-field{display:flex;flex-direction:column;gap:6px;font-size:13px;font-weight:700;color:var(--ink)}
.cg-field select,.cg-field input:not([type=file]){height:42px;padding:0 12px;min-width:220px}
.cg-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:8px 0 16px}
.cg-stats>div{display:flex;flex-direction:column;gap:2px;padding:14px 16px;border-radius:14px;background:var(--brand-50)}
.cg-stats b{font-size:22px;line-height:28px;color:var(--ink)}
.cg-stats span{font-size:13px;color:var(--muted)}
.cg-checks{list-style:none;margin:0 0 12px;padding:0;display:flex;flex-direction:column;gap:6px;font-size:14px}
.cg-checks .ok span{color:var(--good)} .cg-checks .bad span{color:var(--critical)}
.cg-fixes{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px}
.cg-actions{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:16px 0}
.cg-actions .cg-label{grid-column:1/-1;margin:0}
.cg-approve{display:flex;gap:16px;align-items:center;flex-wrap:wrap}
.cg-matches ul{list-style:none;margin:8px 0;padding:0;display:flex;flex-direction:column;gap:8px}
.cg-matches li{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
.cg-error{padding:14px 18px;border-radius:12px;background:var(--critical-t);color:var(--critical)}
@media (max-width:700px){.cg-row{flex-direction:column;align-items:stretch}.cg-card,.cg-box{padding:20px}.cg-sentence{font-size:18px}}
`;

function injectStyles(doc = document) {
  if (!doc.head || doc.getElementById(STYLE_ID)) return;
  const style = doc.createElement("style");
  style.id = STYLE_ID;
  style.textContent = CSS;
  doc.head.appendChild(style);
}
injectStyles();

registerModule({
  name: "custom-goal",
  routes: ROUTES,
  render: (root) => {
    injectStyles();
    if (app !== root) {
      app = root;
      wire(root);
    }
    let text = "";
    try {
      text = window.sessionStorage.getItem(TEXT_KEY) || "";
      window.sessionStorage.removeItem(TEXT_KEY);
    } catch {
      text = "";
    }
    document.title = "Your own goal · Campaign Manager.ai";
    if (text && text !== state.text) {
      Object.assign(state, { draft: null, matches: [], grounding: null, uploadId: "", error: null });
      paint();
      drawDraft(text);
    } else {
      paint();
    }
  },
});

if (ROUTES.includes(window.location.hash.replace(/^#\/?/, "").split("/")[0])) announceRegistration();
