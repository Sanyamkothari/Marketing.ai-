// The campaign progress page, `#/campaigns/run/<id>`: where "Start" leaves a person. It asks the server how far the
// campaign run is (`GET /campaign-runs/{id}`) every few seconds and shows its steps in plain names with the time left.
// The work runs on the server, so closing the page loses nothing. When it is done the page leads to the campaign,
// where "Approve and download" stays the person's own decision; a run the server restarted under shows Restart.
// A person who watched the run finish is taken on to the review by itself (one click fewer); a run opened once it
// was already done shows its page and its button as before.

import { canAccess } from "../router.js";
import { errorBox, safeDecode } from "../../dom.js";
import { getCampaignRun, getTreatListSummary, restartCampaignRun } from "./wizard_api.js";
import { needsCostYes, readyHref, runHref } from "./run_rules.js";
import { injectRunStyles, runPageHtml } from "./run_views.js";
import { contactSentence } from "./summary_rules.js";
import { injectWizardStyles } from "./wizard_styles.js";

export const RUN_POLL_MS = 3000;

const ui = { seq: 0, timer: null, app: null, id: null, view: null, busy: false, error: null, headline: "", headlineOf: null, watched: null };

const hashParts = () => window.location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
const onPage = (id) => {
  const p = hashParts();
  return p[0] === "campaigns" && p[1] === "run" && safeDecode(p[2]) === id;
};

function draw() {
  if (!ui.app || !ui.view || !onPage(ui.id)) return;
  ui.app.innerHTML = runPageHtml(ui.view, {
    canRestart: canAccess("POST", "/campaign-runs/{campaign_run_id}/restart"),
    busy: ui.busy,
    error: ui.error,
    headline: ui.headlineOf === ui.id ? ui.headline : "",
  });
  if (ui.scrolledFor !== window.location.hash) {
    ui.scrolledFor = window.location.hash;
    window.scrollTo(0, 0); // opened from the bottom of a long page: start at the top; polling redraws stay put
  }
}

/** "403 customers to contact of the 4,000 checked", once per finished run; a list that cannot be read adds nothing. */
async function loadHeadline(run, token) {
  if (ui.headlineOf === run.campaign_run_id || !run.score_run_id) return;
  try {
    const sentence = contactSentence(await getTreatListSummary(run.score_run_id));
    if (token !== ui.seq || !onPage(ui.id) || !sentence) return;
    Object.assign(ui, { headline: sentence, headlineOf: run.campaign_run_id });
    draw();
  } catch {
    // the page is complete without it
  }
}

async function poll(token) {
  clearTimeout(ui.timer);
  try {
    const view = await getCampaignRun(ui.id);
    if (token !== ui.seq || !onPage(ui.id)) return;
    ui.view = view;
    if (view.record.state === "running") ui.watched = ui.id;
    if (view.record.state === "done" && ui.watched === ui.id && view.record.campaign_id) {
      // watched to the end: on to the review, where "Approve and download" is still the person's own click
      ui.watched = null;
      window.location.hash = readyHref(view.record);
      return;
    }
    draw();
    if (view.record.state === "done") await loadHeadline(view.record, token);
    if (view.record.state === "running") ui.timer = setTimeout(() => poll(token), RUN_POLL_MS);
  } catch (error) {
    if (token !== ui.seq || !onPage(ui.id)) return;
    if (ui.view) ui.timer = setTimeout(() => poll(token), RUN_POLL_MS); // a blip: keep what is shown, ask again
    else ui.app.innerHTML = errorBox(error, { retry: true });
  }
}

/** Draw the progress page for campaign run `id` and keep it up to date while it is on screen. */
export async function renderRun(app, id) {
  injectWizardStyles();
  injectRunStyles();
  document.title = "Your campaign · Campaign Manager.ai";
  clearTimeout(ui.timer);
  ui.seq += 1;
  Object.assign(ui, { app, id, view: ui.id === id ? ui.view : null, busy: false, error: null });
  if (ui.view) draw();
  else app.innerHTML = `<main class="screen cw" data-module="campaign-run"><p class="loading" role="status">Opening your campaign…</p></main>`;
  await poll(ui.seq);
}

/** Start a run that stopped again as a new one and move to its page. */
async function restart() {
  if (ui.busy || !ui.view) return;
  const run = ui.view.record;
  ui.busy = true;
  ui.error = null;
  draw();
  try {
    const created = await restartCampaignRun(run.campaign_run_id, {
      confirmCost: needsCostYes(run),
    });
    ui.busy = false;
    window.location.hash = runHref(created.record.campaign_run_id);
  } catch (error) {
    ui.busy = false;
    ui.error = error;
    draw();
  }
}

if (typeof document !== "undefined") {
  document.addEventListener("click", (event) => {
    const target = event.target && event.target.closest ? event.target.closest("[data-run-restart]") : null;
    if (target && ui.view && onPage(ui.id)) restart();
  });
  window.addEventListener("hashchange", () => {
    if (!onPage(ui.id)) {
      clearTimeout(ui.timer);
      ui.seq += 1;
    }
  });
}
