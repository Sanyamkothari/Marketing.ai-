// The report and data-kit screens (Plan E; v1 navigation). One company since Plan H: no client or
// industry column.
//
//   #/pilot                            Reports: every model results report and every campaign's value
//   #/pilot/kit                        Build data: the data request kit, a dataset from raw tables, and
//                                      the data readiness reports
//   #/pilot/view/readiness/<dataset>   a data readiness report, shown in place, with its PDF
//   #/pilot/view/results/<use case>    the results report of that use case's approved model
//   #/pilot/value/<run>                a campaign's value in rupees: the verdict, the report, the estimates
//   #/pilot/proof/<campaign>           a campaign's Value Proof Pack (Plan J M104): the server's page, its
//                                      suggestions to approve, and its value inputs when it has none
//
// Every list is built from what the API returns - datasets, approved models, scoring runs - and each
// card fills as its own request settles, after a skeleton painted at once. Every report is the
// server's own page, fetched through the wrapped `fetch` (so a sign-in is carried) and shown in a
// sandboxed frame: `allow-same-origin` so the frame can be sized to its content, and no
// `allow-scripts`, so nothing in it runs. PDFs are plain links; the production module's download
// handler adds the sign-in to them when one is held.

import { getIndustries } from "../../api.js";
import { campaignNameHtml, campaignNames, figureHtml, shortCampaignName } from "../../format.js"; // Plan M M172 (DEC-1602)
import { goalName, goalShortName, plainText, userText } from "../../labels.js";
import {
  RESULTS_CRUMB,
  SETTINGS_CRUMB,
  announceStatus,
  crumbs,
  dataTable,
  emptyState,
  errorBox,
  esc,
  fmtDate,
  fmtInt,
  fmtMoney,
  fmtPeople,
  headActions,
  noticeCard,
  pageHead,
  present,
  safeDecode,
  sortNote,
  techDetails,
} from "../../dom.js";
import {
  approveSuppression,
  dataRequestUrl,
  demoRawUrl,
  feedbackExportUrl,
  getCampaign,
  getDataRequest,
  getProof,
  getReportDoc,
  getReportHtml,
  getRoi,
  listCampaigns,
  listDatasets,
  listModels,
  listProofs,
  listScoringRuns,
  mayCall,
  proofUrl,
  putProofValue,
  putRoi,
  readinessUrl,
  resultsUrl,
  roiUrl,
  templateUrl,
} from "./api.js";

// --- painting: one screen at a time, never a late answer over a newer one --------------------------

let paintSeq = 0;
let mounted = null;

async function settle(promise) {
  try {
    return { value: await promise, error: null };
  } catch (error) {
    return { value: null, error };
  }
}

/**
 * Put a screen's shell in place. A new route shows it at once (its cards hold skeleton rows); a
 * repaint of the route already on screen (the client changed, a module registered) builds it off
 * screen and swaps it in when `commit()` is called, so nothing flashes. `live()` is false once a newer
 * paint has started.
 */
function mount(app, html) {
  const seq = ++paintSeq;
  const hash = window.location.hash;
  const holder = document.createElement("div");
  holder.innerHTML = html;
  const main = holder.firstElementChild;
  const same = mounted && mounted.hash === hash && app.firstElementChild === mounted.main;
  const live = () => seq === paintSeq;
  if (!same) {
    app.replaceChildren(main);
    mounted = { hash, main };
  }
  return {
    main,
    live,
    commit() {
      if (same && live()) {
        app.replaceChildren(main);
        mounted = { hash, main };
      }
    },
  };
}

const loadingRows = `<div class="skel-screen pe-body" aria-busy="true"><div class="skel-list"><span class="skel skel-row"></span><span class="skel skel-row"></span><span class="skel skel-row"></span></div><span class="sr">Loading…</span></div>`;

// Plan M M180 (DEC-1610): `attrs` lets a card be marked `data-technical` (the model results list).
const card = (name, title, extra = "", attrs = "") =>
  `<section class="card" data-pe-card="${name}"${attrs}><h3>${title}</h3>${extra}<div data-pe-slot>${loadingRows}</div></section>`;

function fill(main, name, html) {
  const slot = main.querySelector(`[data-pe-card="${name}"] [data-pe-slot]`);
  if (slot) slot.innerHTML = html;
}

const unavailable = `<div class="pe-body"><p>This list could not be loaded.</p></div>`;

/** One calm error for the whole screen, however many of its requests failed. */
function showError(main, error) {
  const slot = main.querySelector("[data-pe-error]");
  if (slot && !slot.firstElementChild) slot.innerHTML = errorBox(error, { retry: true });
}

function head(items, title, sub, extra = "") {
  return pageHead(
    `${crumbs(items)}<h1 class="h1">${esc(title)}</h1>${sub ? `<p class="sub">${esc(sub)}</p>` : ""}${extra}`,
  );
}

// --- names instead of ids ------------------------------------------------------------------------------

/** Use cases by id (`name`, `industry`, `ai_type`, `status`) and ids by name, from `GET /industries`. */
function useCaseIndex(industries) {
  const byId = new Map();
  const byName = new Map();
  const payload = industries.value;
  if (!payload) return { byId, byName, list: [] };
  const list = [];
  for (const industry of payload.industries) {
    for (const stage of industry.stages) {
      for (const u of stage.use_cases) {
        const entry = {
          id: u.id,
          name: u.name,
          industry: industry.name,
          industryId: industry.id,
          ai_type: u.ai_type,
          status: u.status,
        };
        if (!byId.has(u.id)) list.push(entry);
        byId.set(u.id, entry);
        byName.set(u.name, u.id);
      }
    }
  }
  const first = payload.default_industry;
  list.sort((a, b) => (a.industryId === first ? 0 : 1) - (b.industryId === first ? 0 : 1));
  return { byId, byName, list };
}

const ucName = (index, id) => (index.byId.get(id) || {}).name || id;

const cell = (text) => (present(text) ? esc(text) : "—");

function reportActions(openHref, openLabel, pdfHref) {
  return `<span class="pe-acts"><a class="btn secondary sm" href="${esc(openHref)}">${esc(
    openLabel,
  )}</a><a class="btn quiet sm" href="${esc(pdfHref)}" download>PDF</a></span>`;
}

/** Demo mode with nothing seeded: one calm notice; the command stays under Details for IT. */
function demoNotice(demo) {
  if (!demo || !demo.demo_mode || demo.seeded) return "";
  return `<div class="stack">${noticeCard({
    title: "Sample data is not loaded yet",
    text: "Demo mode is on, but the sample client has not been set up. Your IT team can load it with one command.",
  })}${techDetails([["Command", demo.how_to_seed]])}</div>`;
}

// --- Reports (#/pilot) -------------------------------------------------------------------------------

async function renderReports(app, demo) {
  const screen = mount(
    app,
    `<main class="screen">${head(
      [RESULTS_CRUMB, { label: "Reports" }],
      "Reports",
      "What the models found and what each campaign was worth, ready to share as a page or a PDF.",
      `<div data-pe-head-actions></div>`,
    )}${demoNotice(demo)}<div data-pe-error></div>
    <div class="stack" data-pe-reports>
      ${
        // Plan M M180 (DEC-1610): each approved model's results report, with its algorithm's name, is technical:
        // hidden with "Show technical details" off. The campaign value and Proof Pack lists are not.
        card("results", `Model results${sortNote("newest first")}`, "", " data-technical")
      }
      ${card("value", `Campaign value${sortNote("newest first")}`)}
      ${card("proof", `Value Proof Packs${sortNote("newest first")}`)}
    </div><p class="pe-foot" data-pe-export></p></main>`,
  );
  document.title = "Reports · Campaign Manager.ai";
  const { main, live } = screen;
  const industriesP = settle(getIndustries());
  // "Open the latest report" is offered only once a report exists: an approved model's results
  // report, or the value of a campaign that has been measured. A scored campaign is listed at once,
  // but its value page is only "appears once the results are measured" until then.
  let latest = null;
  const consider = (when, href) => {
    if (present(when) && (!latest || String(when) > latest.when)) latest = { when: String(when), href };
  };
  let scoredRuns = [];

  const results = (async () => {
    const [models, industries] = await Promise.all([settle(listModels()), industriesP]);
    if (!live()) return;
    const index = useCaseIndex(industries);
    if (models.error) {
      showError(main, models.error);
      fill(main, "results", unavailable);
      return;
    }
    const champions = models.value.versions
      .filter((v) => v.is_champion)
      .sort((a, b) =>
        String(b.version.approved_at || b.version.created_at).localeCompare(String(a.version.approved_at || a.version.created_at)),
      );
    if (!champions.length) {
      fill(
        main,
        "results",
        emptyState({
          title: "No approved model yet",
          text: "A model's results report appears here once a model is approved.",
          action: { label: "Choose a goal", href: "#/", kind: "secondary" },
        }),
      );
      return;
    }
    const rows = champions.map((c) => {
      const id = c.version.use_case_id;
      const href = `#/pilot/view/results/${encodeURIComponent(id)}`;
      consider(c.version.approved_at || c.version.created_at, href);
      return [
        `<span class="pe-name">${esc(ucName(index, id))}</span>`,
        `Version ${esc(c.version.version)}`,
        esc(fmtDate(c.version.approved_at || c.version.created_at)),
        // Which algorithm won is technical (Plan M §4.1): the cell sits in the folded "Show more columns" column.
        `<span data-technical>${cell(c.version.model_display_name)}</span>`,
        reportActions(href, "Open", resultsUrl(id, "pdf")),
      ];
    });
    fill(
      main,
      "results",
      dataTable(
        [{ label: "Goal" }, { label: "Model" }, { label: "In use since" }, { label: "Method", more: true }, { label: "Report", num: true }],
        rows,
      ),
    );
  })();

  const value = (async () => {
    const [runs, industries] = await Promise.all([settle(listScoringRuns()), industriesP]);
    if (!live()) return;
    const index = useCaseIndex(industries);
    if (runs.error) {
      showError(main, runs.error);
      fill(main, "value", unavailable);
      return;
    }
    const scored = runs.value.runs
      .filter((r) => r.state === "done")
      .sort((a, b) => String(b.finished_at || b.created_at).localeCompare(String(a.finished_at || a.created_at)));
    if (!scored.length) {
      fill(
        main,
        "value",
        emptyState({
          title: "No contact list has been made yet",
          text: "Make a contact list with an approved model; once the campaign's results are in, its value in rupees appears here.",
          action: { label: "Make a contact list", href: "#/", kind: "secondary" },
        }),
      );
      return;
    }
    scoredRuns = scored;
    const rows = scored.map((r) => {
      const href = `#/pilot/value/${encodeURIComponent(r.run_id)}`;
      // Plan M M172: the campaign's short name (goal and month), its recorded title under it.
      const names = {
        short: shortCampaignName(goalShortName(r.use_case_id, r.use_case_name || ucName(index, r.use_case_id)), r.finished_at || r.created_at),
        long: campaignTitle(demo, r.run_id) || "",
      };
      return [
        `<span class="pe-name">${campaignNameHtml(names)}</span>`,
        esc(fmtDate(r.finished_at || r.created_at)),
        reportActions(href, "Value in rupees", roiUrl(r.run_id, "pdf")),
      ];
    });
    fill(
      main,
      "value",
      dataTable([{ label: "Campaign" }, { label: "List made on" }, { label: "Report", num: true }], rows),
    );
  })();

  // Plan J M104: each measured campaign's Value Proof Pack, or the server's reason there is none yet.
  const proofs = Promise.all([settle(listProofs()), settle(listCampaigns())]).then(([answer, campaigns]) => {
    if (!live()) return;
    fill(main, "proof", answer.error ? unavailable : proofsBody(answer.value, campaigns.value));
  });

  await Promise.all([results, value, proofs]);
  if (!live()) return;
  await considerMeasured(scoredRuns, latest, consider);
  if (!live()) return;
  const actions = main.querySelector("[data-pe-head-actions]");
  if (actions && latest) {
    const html = headActions({ primary: { label: "Open the latest report", href: latest.href } });
    // Plan M M180 (DEC-1610): when the newest report is a model results report, its button is technical too.
    actions.outerHTML = latest.href.startsWith("#/pilot/view/results/")
      ? html.replace('<div class="head-actions">', '<div class="head-actions" data-technical>')
      : html;
  }
  screen.commit();
  // Exporting everyone's feedback is an Admin action: offered only to whom the API allows it.
  if (await mayCall("GET", "/pilot/feedback/export")) {
    const foot = main.querySelector("[data-pe-export]");
    if (foot && live()) {
      foot.innerHTML = `Feedback: <a class="btn quiet sm" href="${esc(
        feedbackExportUrl(),
      )}" data-pe-feedback-export>Export all feedback</a>`;
    }
  }
}

/** `GET /pilot/proof`'s list as the hub's card: ready packs open, refused ones say why (server words only). */
function proofsBody(list, campaigns = null) {
  const proofs = (list && list.proofs) || [];
  // Plan M M172: each campaign by its short name (goal and month), the label recorded with it underneath.
  const named = new Map(((campaigns && campaigns.campaigns) || []).map((c) => [c.campaign_id, campaignNames(c, goalShortName)]));
  if (!proofs.length) {
    return emptyState({
      title: "No campaign has been recorded yet",
      text: "Once a campaign's results are measured, its Value Proof Pack appears here: what it changed, what it cost and what finance can rely on.",
    });
  }
  const rows = proofs.map((entry) => {
    const href = `#/pilot/proof/${encodeURIComponent(entry.campaign_id)}`;
    const ready = entry.status === "ready";
    return [
      `<span class="pe-name">${named.has(entry.campaign_id) ? campaignNameHtml(named.get(entry.campaign_id)) : userText(entry.name)}</span>`,
      ready ? cell(plainText(entry.headline)) : cell(plainText(entry.message)),
      ready ? reportActions(href, "Open", proofUrl(entry.campaign_id, "pdf")) : "—",
    ];
  });
  return dataTable([{ label: "Campaign" }, { label: "What it shows" }, { label: "Pack", num: true }], rows);
}

/** How many of the newest scored campaigns the hub asks `GET /pilot/roi` about. */
const MEASURED_LOOKUPS = 3;

/**
 * Offer the newest measured campaign's value page as the latest report when it is newer than
 * `latest`. Only campaigns newer than `latest` are asked about, at most `MEASURED_LOOKUPS` of them.
 */
async function considerMeasured(scored, latest, consider) {
  const when = (r) => String(r.finished_at || r.created_at || "");
  const newer = scored.filter((r) => present(r.finished_at || r.created_at) && (!latest || when(r) > latest.when));
  const asked = newer.slice(0, MEASURED_LOOKUPS);
  const views = await Promise.all(asked.map((r) => settle(getRoi(r.run_id))));
  const found = asked.find((r, i) => {
    const v = views[i].value;
    return Boolean(v && v.status === "measured");
  });
  if (found) consider(when(found), `#/pilot/value/${encodeURIComponent(found.run_id)}`);
}

function campaignTitle(demo, runId) {
  const m = demo && demo.manifest;
  const campaign = m && Array.isArray(m.campaigns) ? m.campaigns.find((c) => c.score_run_id === runId) : null;
  return campaign ? campaign.title : null;
}

// --- Build data (#/pilot/kit) ------------------------------------------------------------------------

const PREFLIGHT = "python -m scripts.preflight <folder> --use-case <use case>";

function kitBody(request, demo) {
  const tables = request.value ? request.value.tables : [];
  const list = tables.length
    ? `<ul class="pe-tables">${tables
        .map((t) => `<li><span class="chip neutral">${esc(t.title)} · ${esc(t.need)}</span></li>`)
        .join("")}</ul>`
    : "";
  const templates = tables.length
    ? `<p>A template for each table, with the columns in order:</p><div class="pe-links">${tables
        .map((t) => `<a class="btn quiet sm" href="${esc(templateUrl(t.role))}" download>${esc(t.title)} template</a>`)
        .join("")}</div>`
    : "";
  const raw =
    demo && demo.seeded
      ? `<p>Sample raw tables to practise the check on:</p><div class="pe-links">
          <a class="btn quiet sm" href="${esc(demoRawUrl("clean"))}" download>Clean sample tables</a>
          <a class="btn quiet sm" href="${esc(demoRawUrl("broken"))}" download>Sample tables with a planted problem</a></div>`
      : "";
  // Plan M M172/M180: the whole "For your IT team" disclosure is technical (not only its body), so with "Show
  // technical details" off no empty disclosure is left on screen.
  return `<div class="pe-body">
    <p>What to ask your data team for, in plain words: the tables and columns we need, how much history, how to hide customer identities, and what never to send.</p>
    ${list}
    <details class="adv" data-technical><summary>For your IT team</summary><div>
      ${templates}
      <p>Before sending anything, they can run the pre-flight check on their own computer. Nothing is uploaded:</p>
      <div class="pe-code"><code>${esc(PREFLIGHT)}</code><button type="button" class="btn quiet sm" data-copy="${esc(
        PREFLIGHT,
      )}" aria-label="Copy the pre-flight command">Copy</button></div>
      ${raw}
    </div></details></div>`;
}

function buildBody(index) {
  const predictive = index.list.filter((u) => u.ai_type === "predictive" && u.status === "available");
  if (!predictive.length) {
    return emptyState({
      title: "No goal can build a dataset yet",
      text: "Goals that learn from your data appear here.",
      action: { label: "Go to Home", href: "#/", kind: "secondary" },
    });
  }
  return dataTable(
    [{ label: "Goal" }, { label: "Set up", num: true }],
    predictive.map((u) => [
      `<span class="pe-name">${esc(u.name)}</span>`,
      `<span class="pe-acts"><a class="btn secondary sm" href="#/uc/${encodeURIComponent(u.id)}">Set up</a></span>`,
    ]),
  );
}

function readinessBody(datasets, index, demo) {
  const rows = [];
  const m = demo && demo.manifest;
  if (m && m.broken_dataset_id) {
    rows.push({ id: m.broken_dataset_id, uc: m.use_case_id, practice: true, train: true, n: null, when: null });
  }
  for (const d of datasets.value.datasets) {
    rows.push({ id: d.dataset_id, uc: d.use_case, practice: false, train: present(d.target), n: d.n_rows, when: d.built_at });
  }
  rows.sort((a, b) => String(b.when || "").localeCompare(String(a.when || "")));
  if (!rows.length) {
    return emptyState({
      title: "No dataset has been built yet",
      text: "Once your tables are built into a dataset, its readiness report appears here: what arrived, how it links up, and exactly what to fix.",
      action: { label: "Download the data request", href: dataRequestUrl(), kind: "secondary" },
    });
  }
  return dataTable(
    [{ label: "Dataset" }, { label: "Rows", num: true }, { label: "Built" }, { label: "Report", num: true }],
    rows.map((r) => [
      `<span class="pe-name">${esc(ucName(index, r.uc))}</span><span class="chip neutral">${r.train ? "For building a model" : "For a contact list"}</span>${
        r.practice ? `<span class="chip neutral">Practice data with problems</span>` : ""
      }`,
      present(r.n) ? esc(fmtInt(r.n)) : "—",
      present(r.when) ? esc(fmtDate(r.when)) : "—",
      reportActions(`#/pilot/view/readiness/${encodeURIComponent(r.id)}`, "Open", readinessUrl(r.id, "pdf")),
    ]),
  );
}

async function renderKit(app, demo) {
  const screen = mount(
    app,
    `<main class="screen">${head(
      [SETTINGS_CRUMB, { label: "Build data" }],
      "Build data",
      "Ask your data team for the right tables, turn them into a dataset, and check it is ready before a model learns from it.",
      headActions({ primary: { label: "Download the data request", href: dataRequestUrl(), attrs: "download" } }),
    )}${demoNotice(demo)}<div data-pe-error></div>
    <div class="stack">
      ${card("kit", "Data request kit")}
      ${card("build", "Build a dataset from raw tables", `<div class="pe-body"><p>Choose the goal the data is for. Its Setup screen maps your tables, builds the dataset and checks it.</p></div>`)}
      ${card("readiness", `Data readiness${sortNote("newest first")}`)}
    </div></main>`,
  );
  document.title = "Build data · Campaign Manager.ai";
  const { main, live } = screen;
  const industriesP = settle(getIndustries());

  const kit = settle(getDataRequest()).then((request) => {
    if (!live()) return;
    if (request.error) showError(main, request.error);
    fill(main, "kit", request.error ? unavailable : kitBody(request, demo));
  });
  const build = industriesP.then((industries) => {
    if (!live()) return;
    if (industries.error) showError(main, industries.error);
    fill(main, "build", industries.error ? unavailable : buildBody(useCaseIndex(industries)));
  });
  const readiness = Promise.all([settle(listDatasets()), industriesP]).then(([datasets, industries]) => {
    if (!live()) return;
    if (datasets.error) {
      showError(main, datasets.error);
      fill(main, "readiness", unavailable);
      return;
    }
    fill(main, "readiness", readinessBody(datasets, useCaseIndex(industries), demo));
  });
  await Promise.all([kit, build, readiness]);
  screen.commit();
}

// --- the report viewers ------------------------------------------------------------------------------

const VERDICT_PILL = {
  ready: ["ok", "Ready"],
  warnings: ["warn", "Ready with warnings"],
  not_ready: ["bad", "Not ready"],
};

function fact(doc, name) {
  const found = doc && Array.isArray(doc.facts) ? doc.facts.find((f) => f[0] === name) : null;
  return found ? found[1] : null;
}

/** The report, in a frame sized to its content, on a paper surround (white in dark mode too). */
function frame(html, title) {
  return `<div class="pe-paper"><iframe class="pe-frame" sandbox="allow-same-origin" title="${esc(
    title,
  )}" srcdoc="${esc(html)}"></iframe></div>`;
}

function sizeFrame(iframe) {
  let doc = null;
  try {
    doc = iframe.contentDocument;
  } catch {
    doc = null; // not same-origin after all: the frame keeps its minimum height
  }
  if (!doc || !doc.documentElement) return;
  const height = Math.max(doc.documentElement.scrollHeight, doc.body ? doc.body.scrollHeight : 0);
  if (height > 0) iframe.style.height = `${height}px`;
}

function wireFrames(main) {
  for (const iframe of main.querySelectorAll("iframe.pe-frame")) {
    const size = () => sizeFrame(iframe);
    iframe.addEventListener("load", () => {
      size();
      setTimeout(size, 300); // after the report's fonts settle
    });
    size();
  }
}

let resizeTimer = null;
if (typeof window !== "undefined") {
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => document.querySelectorAll("iframe.pe-frame").forEach(sizeFrame), 150);
  });
}

async function renderReport(app, kind, id) {
  const readiness = kind === "readiness";
  const noun = readiness ? "Data readiness" : "Model results";
  // Build data is under Configurations, the Reports hub under Results (`navFor`): the crumbs start there.
  const place = readiness ? SETTINGS_CRUMB : RESULTS_CRUMB;
  const parent = readiness ? { label: "Build data", href: "#/pilot/kit" } : { label: "Reports", href: "#/pilot" };
  const screen = mount(
    app,
    `<main class="screen">${head([place, parent, { label: noun }], noun, null)}<div data-pe-body>${loadingRows}</div></main>`,
  );
  document.title = `${noun} · Campaign Manager.ai`;
  const { main, live } = screen;
  const industriesAsked = settle(getIndustries());
  if (readiness) {
    // A readiness report belongs to one dataset build. A link by goal (a use case id, which is what a
    // person types or an older link carries) is followed to that goal's newest build; a goal nothing has
    // been built for gets its own sentence, not "no longer exists" and a pair of failed requests.
    const [builds, known] = await Promise.all([settle(listDatasets()), industriesAsked]);
    if (!live()) return;
    const built = builds.value ? builds.value.datasets || [] : null;
    const other = built && !built.some((d) => d.dataset_id === id);
    const newest = other
      ? built
          .filter((d) => d.use_case === id)
          .sort((a, b) => String(b.built_at || "").localeCompare(String(a.built_at || "")))[0]
      : null;
    if (newest) {
      window.location.replace(`#/pilot/view/readiness/${encodeURIComponent(newest.dataset_id)}`);
      return;
    }
    const goal = other ? useCaseIndex(known).byId.get(id) : null;
    if (goal) {
      main.innerHTML = `${head([place, parent, { label: noun }], noun, null)}${noticeCard({
        title: `No data check for ${goal.name} yet`,
        text: "A data check is made when your tables are built into a dataset, and nothing has been built for this goal yet.",
        action: { label: "Back to Build data", href: "#/pilot/kit" },
      })}`;
      screen.commit();
      return;
    }
  }
  const [doc, page, industries, models] = await Promise.all([
    settle(getReportDoc(readiness ? readinessUrl(id, "json") : resultsUrl(id, "json"))),
    settle(getReportHtml(readiness ? readinessUrl(id, "html") : resultsUrl(id, "html"))),
    industriesAsked,
    readiness ? Promise.resolve({ value: null, error: null }) : settle(listModels()),
  ]);
  if (!live()) return;
  const index = useCaseIndex(industries);
  const error = doc.error || page.error;
  let body;
  let headHtml;
  if ((error && error.status === 404) || (!error && !page.value)) {
    const missing = error || {};
    body = `${noticeCard(
      readiness
        ? {
            title: "This data check no longer exists",
            text: "The dataset it describes may have been deleted, or the link is incomplete.",
            action: { label: "Back to Build data", href: "#/pilot/kit" },
          }
        : missing.code === "RESULTS_NOT_FOUND"
          ? {
              title: "This goal has no approved model yet",
              text: "Its results report appears here once a model is approved.",
              action: { label: "Back to Reports", href: "#/pilot" },
            }
          : {
              title: "This report could not be found",
              text: "The goal may have been removed, or the link is incomplete.",
              action: { label: "Back to Reports", href: "#/pilot" },
            },
    )}${techDetails(
      [
        ["Code", missing.code],
        ["Message", missing.message],
      ],
      "Details",
    )}`;
    headHtml = head([place, parent, { label: noun }], noun, null);
  } else if (error) {
    body = errorBox(error, { retry: true });
    headHtml = head([place, parent, { label: noun }], noun, null);
  } else {
    const report = doc.value;
    const name = goalName(id, fact(report, "Use case") || ucName(index, id));
    const title = `${noun} · ${name}`;
    let pill = "";
    let sub;
    const actions = { primary: { label: "Download PDF", href: readiness ? readinessUrl(id, "pdf") : resultsUrl(id, "pdf"), attrs: "download" } };
    if (readiness) {
      const verdict = (report.blocks || []).find((b) => b.kind === "verdict");
      const state = verdict ? VERDICT_PILL[verdict.state] : null;
      if (state) pill = ` <span class="pill ${state[0]}">${esc(state[1])}</span>`;
      const built = fact(report, "Built");
      sub = [report.client_name, built ? `built ${built}` : null].filter(Boolean).join(" · ");
      const ucId = index.byName.get(name);
      if (verdict && verdict.state === "not_ready" && ucId) {
        actions.secondary = [{ label: "Open the mapping screen", href: `#/uc/${encodeURIComponent(ucId)}` }];
      }
    } else {
      const champion = models.value ? models.value.versions.find((v) => v.is_champion && v.version.use_case_id === id) : null;
      sub = champion
        ? `${champion.version.approved_at ? "Approved model" : "Model in use"}, version ${champion.version.version}, trained ${fmtDate(
            champion.version.created_at,
          )}`
        : report.client_name;
    }
    headHtml = pageHead(
      `${crumbs([place, parent, { label: title }])}<div class="pe-headline"><h1 class="h1">${esc(title)}</h1>${pill}</div>${
        sub ? `<p class="sub">${esc(sub)}</p>` : ""
      }${headActions(actions)}`,
    );
    body = frame(page.value, title);
    document.title = `${title} · Campaign Manager.ai`;
  }
  main.innerHTML = `${headHtml}${body}`;
  wireFrames(main);
  screen.commit();
}

// --- a campaign's value in rupees (#/pilot/value/<run>) ----------------------------------------------

// [name, label, type, group, helper]. The three money inputs carry the rupee sign in their label:
// RoiInputs.currency is fixed to INR, so the sign names the unit a figure is typed in, never a figure.
const INPUTS = [
  ["value_per_outcome", "Value of one extra customer (₹)", "number", "value", "For example, what a kept customer brings in over 12 months."],
  ["value_basis", "What that value is based on", "text", "value", "For example: 12 months of revenue."],
  ["offer_cost", "Cost of the offer, each time a customer takes it (₹)", "number", "costs", ""],
  ["contact_cost", "Cost of each contact (₹)", "number", "costs", "An SMS, a call or an e-mail."],
  ["outcome_is_good", "What the campaign aims for", "direction", "outcome", ""],
  ["note", "Note", "text", "about", "Printed on the report."],
];

const GROUPS = [
  ["value", "Value"],
  ["costs", "Costs"],
  ["outcome", "The outcome"],
  ["about", "About these figures"],
];

const TEXT_LIMITS = { value_basis: 300, note: 500 };

const openEstimates = new Set();
let dirtyRun = null;

function valueField([name, label, type, , helper], inputs, view) {
  const help = helper ? `<p class="pe-help" id="pe-h-${name}">${esc(helper)}</p>` : "";
  const err = `<p class="pe-err" id="pe-e-${name}" data-pe-err="${name}"></p>`;
  const described = `${helper ? `pe-h-${name} ` : ""}pe-e-${name}`;
  if (type === "direction") {
    const saved = inputs[name];
    const good = saved === undefined || saved === null ? !(view.value && view.value.outcome_is_good === false) : Boolean(saved);
    return `<div class="pe-field wide" role="radiogroup" aria-labelledby="pe-l-${name}"><span class="pe-lbl" id="pe-l-${name}">${esc(
      label,
    )}</span><div class="pe-radios">
      <label><input type="radio" name="${name}" value="good"${good ? " checked" : ""}> We want more of this outcome (for example, customers coming back)</label>
      <label><input type="radio" name="${name}" value="bad"${good ? "" : " checked"}> We want less of this outcome (for example, customers leaving)</label>
    </div>${err}</div>`;
  }
  const value = present(inputs[name]) ? esc(inputs[name]) : "";
  const extra = type === "number" ? `min="0" step="any" inputmode="decimal"` : `maxlength="${TEXT_LIMITS[name] || 300}"`;
  const wide = type === "text" ? " wide" : "";
  return `<div class="pe-field${wide}"><label for="pe-f-${name}">${esc(label)}</label><div class="control"><input id="pe-f-${name}" name="${name}" type="${
    type === "number" ? "number" : "text"
  }" ${extra} value="${value}" aria-describedby="${described}"></div>${help}${err}</div>`;
}

/** `view` is the settled `GET /pilot/roi/{run}`: the saved inputs, and the direction in use. */
function estimatesForm(view) {
  const inputs = (view.value && view.value.inputs) || {};
  const groups = GROUPS.map(([group, legend]) => {
    const fields = INPUTS.filter((f) => f[3] === group);
    return `<fieldset><legend>${esc(legend)}</legend>${fields.map((f) => valueField(f, inputs, view)).join("")}</fieldset>`;
  }).join("");
  return `<form class="pe-form" data-pe-roi novalidate>
    <p class="pe-help">Stored with this campaign and printed on its report. The number of extra customers is measured and does not change with them; the rupee amounts do.</p>
    ${groups}
    <div class="pe-row"><span class="pe-status" data-pe-roi-status role="status"></span><button type="submit" class="btn secondary">Save and recalculate</button></div></form>`;
}

/** One labelled tile: the most likely figure, and its range on a quieter line under it. */
function tile(label, money, fmt) {
  const spread =
    money && present(money.low) && present(money.high)
      ? `<p class="pe-range">between ${esc(fmt(money.low))} and ${esc(fmt(money.high))}</p>`
      : "";
  return `<div class="kpi"><div class="l">${esc(label)}</div><div class="v">${
    money ? `about ${esc(fmt(money.value))}` : "—"
  }</div>${spread}</div>`;
}

/**
 * One verdict line: the engine's own sentence (`summary`, the same words the PDF prints), or - only
 * when it has none - one read off the range here. Never both: they said the same thing twice.
 */
function verdictCard(view) {
  const b = view.benefit;
  const sentence = present(view.summary)
    ? view.summary
    : !b || !present(b.low) || !present(b.high)
      ? "The campaign's effect was measured."
      : b.low > 0
        ? "The campaign worked."
        : b.high < 0
          ? "The campaign made things worse."
          : "We cannot yet tell whether the campaign made a difference.";
  const tiles = tile(view.benefit_label, b, fmtPeople) + (view.net_value ? tile("Net value, after costs", view.net_value, fmtMoney) : "");
  return `<section class="card pe-verdict-card" data-verdict><div class="pe-body"><p class="pe-verdict">${esc(
    sentence,
  )}</p><div class="kpis pe-tiles">${tiles}</div></div></section>`;
}

/** Client-side checks first (a blank or negative amount), each next to its own field. */
function checkForm(form) {
  const problems = {};
  for (const [name, , type] of INPUTS) {
    if (type !== "number") continue;
    const raw = String(new FormData(form).get(name) || "").trim();
    if (raw === "") {
      if (name === "value_per_outcome") problems[name] = "Enter what one extra customer is worth.";
    } else if (!Number.isFinite(Number(raw)) || Number(raw) < 0) {
      problems[name] = "Enter an amount of zero or more.";
    }
  }
  return problems;
}

function showFieldErrors(form, problems) {
  for (const slot of form.querySelectorAll("[data-pe-err]")) {
    const name = slot.dataset.peErr;
    const text = problems[name] || "";
    slot.textContent = text;
    const field = slot.closest(".pe-field");
    if (field) field.classList.toggle("bad", Boolean(text));
    const input = form.querySelector(`[name="${name}"]`);
    if (input) {
      if (text) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
  }
  const first = Object.keys(problems)[0];
  if (first) {
    const input = form.querySelector(`[name="${first}"]`);
    if (input) input.focus();
  }
}

/** A 422 from the API names the field it refuses: put its words next to that field. */
function serverFieldErrors(error) {
  const detail = error && error.status === 422 && error.body ? error.body.detail : null;
  if (!Array.isArray(detail)) return null;
  const out = {};
  for (const item of detail) {
    const loc = Array.isArray(item.loc) ? item.loc : [];
    const name = loc[loc.length - 1];
    if (INPUTS.some(([n]) => n === name)) out[name] = item.msg || "This value is not accepted.";
  }
  return Object.keys(out).length ? out : null;
}

async function renderValue(app, runId, rerender, demo) {
  // A repaint of this screen (another module registered, the client changed) must not throw away
  // figures someone is typing.
  if (dirtyRun === runId && mounted && mounted.hash === window.location.hash && app.firstElementChild === mounted.main) return;
  dirtyRun = null;
  // Results › <campaign> › Value in rupees, as the campaign page reads (the bar marks Results).
  const crumbsFor = (name, href) => [
    RESULTS_CRUMB,
    name ? { label: name, href } : null,
    { label: "Value in rupees" },
  ];
  const screen = mount(
    app,
    `<main class="screen">${head(crumbsFor(null), "Value in rupees", null)}<div data-pe-body>${loadingRows}</div></main>`,
  );
  document.title = "Value in rupees · Campaign Manager.ai";
  const { main, live } = screen;
  const [view, page, runs] = await Promise.all([
    settle(getRoi(runId)),
    settle(getReportHtml(roiUrl(runId, "html"))),
    settle(listScoringRuns()),
  ]);
  if (!live()) return;

  if (view.error || !view.value) {
    main.innerHTML = `${head(crumbsFor(null), "Value in rupees", null)}${
      view.error
        ? errorBox(view.error, { retry: true })
        : noticeCard({
            title: "We could not find this campaign",
            text: "It may have been deleted, or the link is incomplete.",
            action: { label: "See all campaigns", href: "#/monitoring/runs" },
          })
    }`;
    screen.commit();
    return;
  }

  const v = view.value;
  const uc = v.use_case_id;
  const run = runs.value ? runs.value.runs.find((r) => r.run_id === runId) : null;
  const when = run ? run.finished_at || run.created_at : null;
  // Plan M M172 (§4.2): the campaign by its short name (goal and month), as every other list names it; the date is
  // when the list was made, as Reports' "List made on" column says.
  const name = campaignTitle(demo, runId) || shortCampaignName(goalShortName(uc, run && run.use_case_name), when);
  const campaignHref = `#/campaign/${encodeURIComponent(uc)}/${encodeURIComponent(runId)}`;
  const measured = v.status === "measured";
  const sub = [name, present(when) ? `list made ${fmtDate(when)}` : null].filter(Boolean).join(" · ");
  const actions = headActions({
    primary: measured ? { label: "Download PDF", href: roiUrl(runId, "pdf"), attrs: "download" } : null,
    secondary: [{ label: "See campaign results", href: campaignHref }],
  });
  const answer = measured
    ? `${verdictCard(v)}${page.value ? frame(page.value, `Value in rupees · ${name}`) : page.error ? errorBox(page.error, { retry: true }) : ""}`
    : `<section class="card">${emptyState({
        title: "Rupee value appears once the campaign's results are measured",
        text: present(v.results_available_on)
          ? `The campaign's results can be measured from ${fmtDate(v.results_available_on)}. Upload the outcomes then.`
          : "Upload the campaign's outcomes to measure it; the value follows from the result.",
        action: { label: "Upload outcomes", href: campaignHref },
      })}</section>`;
  const estimates = `<section class="card"><div class="pe-body"><details class="adv" data-pe-estimates${
    openEstimates.has(runId) ? " open" : ""
  }><summary>Your estimates</summary>${estimatesForm(view)}</details></div></section>`;

  main.innerHTML = `${pageHead(
    `${crumbs(crumbsFor(name, campaignHref))}<h1 class="h1">Value in rupees</h1>${sub ? `<p class="sub">${esc(sub)}</p>` : ""}${actions}`,
  )}<div class="stack">${answer}${estimates}</div>`;
  document.title = `Value in rupees · ${name} · Campaign Manager.ai`;
  wireFrames(main);
  screen.commit();

  const details = main.querySelector("[data-pe-estimates]");
  details.addEventListener("toggle", () => {
    if (details.open) openEstimates.add(runId);
    else openEstimates.delete(runId);
  });
  const element = main.querySelector("[data-pe-roi]");
  element.addEventListener("input", () => {
    dirtyRun = runId;
  });
  wireEstimates(
    element,
    (payload) => putRoi(runId, payload),
    () => {
      dirtyRun = null;
      openEstimates.add(runId);
      rerender();
    },
  );
}

/**
 * The estimates form's save: client checks first, then `save(payload)`; a 422 puts the server's words
 * next to its field. `saved()` runs once the server has the figures (the screen draws itself again).
 */
function wireEstimates(element, save, saved) {
  element.addEventListener("submit", async (event) => {
    event.preventDefault();
    const status = element.querySelector("[data-pe-roi-status]");
    const problems = checkForm(element);
    showFieldErrors(element, problems);
    if (Object.keys(problems).length) {
      status.textContent = "Check the highlighted figures.";
      return;
    }
    const data = new FormData(element);
    const payload = {};
    for (const [name, , type] of INPUTS) {
      const raw = String(data.get(name) || "").trim();
      if (type === "direction") payload[name] = data.get(name) === "good";
      else if (type === "number") {
        if (raw !== "") payload[name] = Number(raw); // a blank box is left out: the server says what is missing
      } else payload[name] = raw;
    }
    status.textContent = "Saving…";
    try {
      await save(payload);
      announceStatus("Saved. The value was recalculated.");
      saved();
    } catch (error) {
      const fields = serverFieldErrors(error);
      if (fields) {
        showFieldErrors(element, fields);
        status.textContent = "Check the highlighted figures.";
      } else {
        status.innerHTML = errorBox(error);
      }
    }
  });
}

// --- a campaign's Value Proof Pack (#/pilot/proof/<campaign>) -----------------------------------------

/** What a refusal says, by the server's code; the server's own message is shown under it. */
const PROOF_REFUSED_TITLE = {
  PROOF_SYNTHETIC_DATA: "No Value Proof Pack for generated data",
  PROOF_NOT_MATURE: "The Value Proof Pack appears once the campaign's final result is in",
  PROOF_NOT_TRACEABLE: "This Value Proof Pack cannot be shown",
};

/** The suggestions the pack makes, each with its state and, for an Analyst, the way to approve it. */
function proposalsCard(view, canApprove) {
  const proposals = view.proposals || [];
  if (!proposals.length) return "";
  const items = proposals
    .map((p, i) => {
      const approved = p.status === "approved";
      const by = approved && p.approved_by && p.approved_at ? ` Approved by ${esc(p.approved_by.text)} on ${esc(p.approved_at.text)}.` : "";
      const button =
        !approved && canApprove
          ? `<button type="button" class="btn secondary sm" data-pe-approve="${i}">Approve leaving it out</button>`
          : "";
      return `<li class="pe-proposal" data-pe-proposal="${esc(p.dimension)}"><p><strong>${esc(
        p.segment.text,
      )}</strong>: even the least harmful end of its range is ${esc(p.worst_case.text)}.${by}</p>${button}</li>`;
    })
    .join("");
  return `<section class="card" data-pe-proposals><h3>Suggestions for the next cycle</h3><div class="pe-body">
    <p class="pe-help">${
      view.claim === "stated_random" ? "If the groups were random as you said, these groups did worse when contacted." : "These groups did worse when contacted."
    } Approving a suggestion records it for the next cycle's settings; nothing in any list changes until someone applies it there.</p>
    <ul class="pe-tables">${items}</ul><p class="pe-status" data-pe-proposal-status role="status"></p></div></section>`;
}

/**
 * Plan M M172 (DEC-1602): the pack's headline figures as tiles above it - what the campaign changed and its net value,
 * each a range - in the one number format (rupees in lakh and crore, the pack's exact text in the tooltip). Every
 * figure is the pack's own (`GET /pilot/proof/{id}?format=json`); a section the pack did not measure has no tile.
 */
export function proofTilesHtml(view) {
  const sections = (view && view.sections) || [];
  const section = (key) => sections.find((s) => s.key === key) || null;
  const ranged = (s) => (s && s.status === "measured" ? s.lines || [] : []).filter((line) => line.value && line.low && line.high);
  // A section the pack could not measure is one tile with the em dash, its reason (the pack's words) as the tooltip.
  const missing = (s, label) => (s && s.status !== "measured" ? [{ label, reason: plainText(s.reason || "") }] : []);
  const incremental = section("incremental");
  const net = section("net_value");
  // What the campaign changed is the section's benefit line, chosen by what it is and never by where it sits (the
  // pack may add lines after it, such as the best message's margin): a signed count or amount (engine/pilot/proof.py
  // `_benefit`) whose label says it is the campaign's doing (`_benefit_label`: "... because of ...", "... reduced
  // by ...", "... prevented by ..."). The per-customer difference and the estimate are signed amounts too, but
  // their labels say otherwise. No such line, no tile; a benefit line the pack did not measure is the em dash.
  const isBenefit = (line) =>
    /\b(because of|reduced by|prevented by)\b/i.test(line.label || "") &&
    (!line.value || /^signed_(count|amount)$/.test(line.value.format || ""));
  const benefit = (s) => {
    const line = s && s.status === "measured" ? (s.lines || []).find(isBenefit) : null;
    if (!line) return [];
    if (line.value && line.low && line.high) return [line];
    return line.missing ? [{ label: plainText(line.label), reason: plainText(line.missing) }] : [];
  };
  const picks = [
    ...benefit(incremental),
    ...missing(incremental, "What the campaign changed"),
    ...ranged(net).filter((line) => line.value.format === "inr"),
    ...missing(net, "Net value"),
  ].slice(0, 3);
  if (!picks.length) return "";
  const tile = (line) =>
    line.value
      ? `<div class="kpi"><div class="l">${esc(plainText(line.label))}</div><div class="v">${figureHtml(line.value)}</div><div class="s">likely ${figureHtml(
          line.low,
        )} to ${figureHtml(line.high)}</div></div>`
      : `<div class="kpi" data-pe-tile-missing><div class="l">${esc(line.label)}</div><div class="v">${figureHtml(null, {
          reason: line.reason,
        })}</div>${line.reason ? `<div class="s">${esc(line.reason)}</div>` : ""}</div>`;
  return `<div class="kpis" data-pe-proof-tiles>${picks.map(tile).join("")}</div>`;
}

async function renderProof(app, campaignId, rerender) {
  const crumbsFor = (title) => [RESULTS_CRUMB, { label: "Reports", href: "#/pilot" }, { label: title }];
  const screen = mount(
    app,
    `<main class="screen">${head(crumbsFor("Value Proof Pack"), "Value Proof Pack", null)}<div data-pe-body>${loadingRows}</div></main>`,
  );
  document.title = "Value Proof Pack · Campaign Manager.ai";
  const { main, live } = screen;
  // Ask the list first: a campaign with nothing to prove yet says so there, so the pack itself is not requested
  // only to be refused (a 409 would show as an error in the browser console).
  const listed = await settle(listProofs());
  if (!live()) return;
  const waiting = ((listed.value && listed.value.proofs) || []).find(
    (entry) => entry.campaign_id === campaignId && entry.status !== "ready" && PROOF_REFUSED_TITLE[entry.code],
  );
  if (waiting) {
    const when = waiting.results_available_on;
    main.innerHTML = `${head(crumbsFor("Value Proof Pack"), "Value Proof Pack", null)}${noticeCard({
      title: PROOF_REFUSED_TITLE[waiting.code],
      text: `${waiting.message}${present(when) ? ` It can be read from ${fmtDate(when)}.` : ""}`,
      action: { label: "Back to Reports", href: "#/pilot" },
    })}`;
    screen.commit();
    return;
  }
  const [proof, page, record] = await Promise.all([
    settle(getProof(campaignId)),
    settle(getReportHtml(proofUrl(campaignId, "html"))),
    settle(getCampaign(campaignId)), // Plan M M172: the campaign's goal and month, for its short name
  ]);
  if (!live()) return;
  const error = proof.error || page.error;
  if (error) {
    const detail = (error.body && error.body.detail) || {};
    const title = PROOF_REFUSED_TITLE[detail.code];
    const when = error.body && error.body.results_available_on;
    const notice =
      error.status === 409 && title
        ? noticeCard({
            title,
            text: `${detail.message}${present(when) ? ` It can be read from ${fmtDate(when)}.` : ""}`,
            action: { label: "Back to Reports", href: "#/pilot" },
          })
        : error.status === 404
          ? noticeCard({
              title: "We could not find this campaign",
              text: "It may have been deleted, or the link is incomplete.",
              action: { label: "Back to Reports", href: "#/pilot" },
            })
          : errorBox(error, { retry: true });
    main.innerHTML = `${head(crumbsFor("Value Proof Pack"), "Value Proof Pack", null)}${notice}`;
    screen.commit();
    return;
  }
  const view = proof.value;
  const name = view.campaign_name.text;
  const campaign = (record.value && record.value.campaign) || { use_case_id: view.use_case_id, name };
  const names = campaignNames({ ...campaign, name }, goalShortName);
  const canApprove = await mayCall("POST", "/pilot/proof/{campaign_id}/suppressions");
  const canValue = await mayCall("PUT", "/pilot/proof/{campaign_id}/value");
  if (!live()) return;
  const net = (view.sections || []).find((s) => s.key === "net_value");
  // The form is offered only while the pack read no value inputs (a programme's net value stays unmeasured with them).
  const valued = (view.artefacts || []).some((key) => key.endsWith("/pilot_roi_inputs.json"));
  const needsInputs = canValue && view.claim !== "descriptive" && net && net.status === "not_measured" && !valued;
  const estimates = needsInputs
    ? `<section class="card"><div class="pe-body"><details class="adv" data-pe-estimates open><summary>Value inputs for this campaign</summary>${estimatesForm(
        { value: { inputs: {}, outcome_is_good: view.outcome_is_good } },
      )}</details></div></section>`
    : "";
  main.innerHTML = `${pageHead(
    `${crumbs(crumbsFor(names.short))}<h1 class="h1">Value Proof Pack</h1><p class="sub">${esc(names.short)} · ${esc(
      plainText(view.claim_label),
    )}</p><p class="sub">${userText(name)}</p>${headActions({
      primary: { label: "Download PDF", href: proofUrl(campaignId, "pdf"), attrs: "download" },
    })}`,
  )}<div class="stack">${proofTilesHtml(view)}${proposalsCard(view, canApprove)}${estimates}${frame(page.value, `Value Proof Pack · ${names.short}`)}</div>`;
  document.title = `Value Proof Pack · ${names.short} · Campaign Manager.ai`;
  wireFrames(main);
  screen.commit();

  for (const button of main.querySelectorAll("[data-pe-approve]")) {
    button.addEventListener("click", async () => {
      const proposal = view.proposals[Number(button.dataset.peApprove)];
      const status = main.querySelector("[data-pe-proposal-status]");
      button.disabled = true;
      try {
        await approveSuppression(campaignId, { dimension: proposal.dimension, segment: proposal.segment.value });
        announceStatus("Approved. It is recorded for the next cycle.");
        rerender();
      } catch (failure) {
        button.disabled = false;
        if (status) status.innerHTML = errorBox(failure);
      }
    });
  }
  const form = main.querySelector("[data-pe-roi]");
  if (form) wireEstimates(form, (payload) => putProofValue(campaignId, payload), rerender);
}

// --- the route ---------------------------------------------------------------------------------------

export async function renderPilot(app, parts, demo) {
  const [, second, third, fourth] = parts.map((p) => safeDecode(p));
  try {
    if (second === "view" && (third === "readiness" || third === "results") && fourth) {
      await renderReport(app, third, fourth);
    } else if (second === "value" && third) {
      await renderValue(app, third, () => renderPilot(app, parts, demo), demo);
    } else if (second === "proof" && third) {
      await renderProof(app, third, () => renderPilot(app, parts, demo));
    } else if (second === "kit") {
      await renderKit(app, demo);
    } else {
      await renderReports(app, demo);
    }
  } catch (error) {
    mounted = null;
    app.innerHTML = `<main class="screen">${head([RESULTS_CRUMB, { label: "Reports" }], "Reports", null)}${errorBox(error, {
      retry: true,
    })}</main>`;
  }
}
