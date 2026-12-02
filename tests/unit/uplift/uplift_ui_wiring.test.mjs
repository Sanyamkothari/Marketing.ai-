/* The uplift module's wiring (ui/modules/uplift/index.js), in node with a stubbed `window`,
   `document` and `fetch`: it registers its two routes with ui/modules/router.js, and a route
   render fetches exactly the contract's endpoints and paints what they returned, the run action it
   offers other screens (a scoring run's "Campaign results" block) applies where it should, and a
   use case's header gets no uplift link (Plan H, UI_AUDIT §8.4 item 8). No browser and no npm
   install: a separate file, so the globals stubbed here never leak into the view tests. */
import { test } from "node:test";
import assert from "node:assert/strict";

const calls = [];
const replies = new Map();

function reply(path, status, body) {
  replies.set(path, { status, body });
}

globalThis.window = {
  location: { hash: "#/", origin: "http://api.test" },
  addEventListener() {},
  // `registerRunAction` announces a change of modules (`router.js` MODULES_CHANGED).
  dispatchEvent() {},
  scrollTo() {},
  // `router.js` loads Phase 4b's `boot.js` for its side effects, which wraps `window.fetch` and asks
  // `GET /auth/me` through it. A 404 there means "no sign-in on this deployment" (DEC-790); it is a
  // separate stub from the recording `fetch` below, so the calls this file asserts are unchanged.
  fetch: async () => ({ ok: false, status: 404, json: async () => ({}), text: async () => "" }),
};
/** Just enough of an element for the entry-link code: children, attributes, `after`, `isConnected`. */
function element(tag) {
  return {
    tag,
    className: "",
    innerHTML: "",
    href: "",
    children: [],
    dataset: {},
    isConnected: true,
    setAttribute() {},
    addEventListener() {},
    appendChild(child) {
      this.children.push(child);
    },
  };
}
const documentApp = {
  main: null,
  querySelector: (sel) => (sel === "main.screen" ? documentApp.main : null),
  // What Phase 4b's `boot.js` touches on the app element: the user bar is inserted before it, and the
  // role gates query it for controls (it has none here).
  querySelectorAll: () => [],
  parentNode: { insertBefore() {} },
};
let observed = null;
globalThis.MutationObserver = class {
  constructor(callback) {
    observed = callback;
  }
  observe() {}
  disconnect() {}
};
window.MutationObserver = globalThis.MutationObserver;
globalThis.Event = globalThis.Event || class {
  constructor(type) {
    this.type = type;
  }
};
globalThis.document = {
  title: "",
  addEventListener() {},
  getElementById: (id) => (id === "app" ? documentApp : null),
  createElement: element,
  head: { appendChild() {} },
};
globalThis.fetch = async (url, options = {}) => {
  const path = String(url).replace("http://api.test", "");
  calls.push([options.method || "GET", path, options.body || null]);
  const found = replies.get(path) || { status: 404, body: { detail: { code: "NOT_FOUND", message: "no" } } };
  if (found.gate) await found.gate; // a test holds an answer back to see what arrives first
  return {
    ok: found.status < 400,
    status: found.status,
    text: async () => (found.body === null ? "" : JSON.stringify(found.body)),
  };
};

const UI = new URL("../../../ui/", import.meta.url);
const router = await import(new URL("modules/router.js", UI));
await import(new URL("modules/uplift/index.js", UI));

const fakeApp = () => ({ innerHTML: "", querySelector: () => null, querySelectorAll: () => [] });

const industries = {
  industries: [
    {
      legend: [{ ai_type: "predictive", label: "Predictive" }],
      stages: [{ name: "Retention", use_cases: [{ id: "win-back", name: "Win-back" }] }],
    },
  ],
};
reply("/industries", 200, industries);
reply("/use-cases/win-back", 200, {
  id: "win-back",
  name: "Win-back",
  marker: "P",
  stars: "★",
  ai_type: "predictive",
  lifecycle_stage: "Retention",
});
reply("/runs/r1", 200, {
  run: { run_id: "r1", mode: "score", state: "done", created_at: "2026-09-01T00:00:00Z", file_name: "f.csv" },
  status: { stages: [] },
});
reply("/runs?use_case=win-back", 200, { runs: [] });

test("the module claims the uplift and campaign routes", () => {
  const mine = router.phaseModules().find((m) => m.name === "uplift");
  assert.ok(mine, "uplift is registered");
  assert.deepEqual(mine.routes, ["uplift", "campaign"]);
  assert.equal(router.resolveRoute(["campaign", "x", "y"]).name, "uplift");
  assert.equal(router.resolveRoute(["uc", "x"]), null, "Phase 1 routes stay with app.js");
});

test("#/uplift lists every use case from GET /industries", async () => {
  const app = fakeApp();
  window.location.hash = "#/uplift";
  await router.resolveRoute(["uplift"]).render(app, ["uplift"]);
  assert.match(app.innerHTML, /href="#\/uplift\/win-back"/);
});

test("the output page reads the run and its uplift artefacts, and 404s become em dashes", async () => {
  calls.length = 0;
  const app = fakeApp();
  const parts = ["uplift", "win-back", "output", "r1"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  const paths = calls.map(([, path]) => path);
  for (const name of ["uplift_validation.json", "segments.json", "policy_recommendation.json"]) {
    assert.ok(paths.includes(`/runs/r1/uplift/${name}`), name);
  }
  assert.match(app.innerHTML, /Available once the model is built\./); // Plan M M172
  assert.match(app.innerHTML, /href="http:\/\/api\.test\/runs\/r1\/scores\.csv"/);
  assert.ok(!/undefined|NaN/.test(app.innerHTML));
});

test("the campaign page asks GET /runs/{id}/campaign-results and renders the stored report", async () => {
  reply("/runs/r1/campaign-results", 200, {
    run_id: "r1",
    outcome_column: "y",
    outcome_window_days: 30,
    as_of: "2026-09-02T00:00:00Z",
    status: "immature",
    results_available_on: "2026-10-01",
    treated_rows: 0,
    treated_conversions: 0,
    treated_rate: null,
    control_rows: 0,
    control_conversions: 0,
    control_rate: null,
    absolute_lift: null,
    relative_lift: null,
    incremental_conversions: null,
    p_value: null,
    rows_immature: 10,
    rows_without_outcome: 0,
    rows_suppressed_or_untreated: 0,
    causal: true,
    summary: "",
    computed_at: "2026-09-02T00:00:00Z",
  });
  const app = fakeApp();
  const parts = ["campaign", "win-back", "r1"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.match(app.innerHTML, /Results available on 01 Oct 2026/);
});

test("an unknown uplift URL renders a calm not-found card with one way back, not a blank page", async () => {
  const app = fakeApp();
  const parts = ["uplift", "win-back", "nonsense", "r1"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.match(app.innerHTML, /data-not-found/);
  assert.match(app.innerHTML, /This page could not be found/);
  assert.match(app.innerHTML, /href="#\/uplift\/win-back">Back to uplift Setup/);
  assert.ok(!app.innerHTML.includes("‹&nbsp; Uplift modelling"), "no hard-coded back link");
});

test("a campaign that is not there says so and leads back to all contact lists", async () => {
  const app = fakeApp();
  const parts = ["campaign", "win-back", "r_missing"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.match(app.innerHTML, /This campaign could not be found/);
  assert.match(app.innerHTML, /href="#\/monitoring\/runs">Back to all contact lists/);
});

test("a server fault renders a plain sentence with Try again, the code under Details", async () => {
  reply("/runs/r500", 500, { detail: { code: "INTERNAL", message: "boom" } });
  const app = fakeApp();
  const parts = ["uplift", "win-back", "model", "r500"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.match(app.innerHTML, /This screen could not be loaded/);
  assert.match(app.innerHTML, /data-retry/);
  assert.match(app.innerHTML, /<details class="tech"><summary>Details<\/summary>/);
});

test("the module paints no entry pill on other screens: the links are run actions instead", () => {
  window.location.hash = "#/uc/win-back/run/r1";
  const main = { dataset: {}, querySelector: () => null };
  documentApp.main = main;
  observed();
  assert.equal(documentApp.main, main);
  assert.ok(!("entry" in main), "nothing is inserted under a Phase 1 header");
});

test("a use case's header gets no uplift link: Plan H makes uplift step 4 and the workbench a Configurations entry", () => {
  // UI_AUDIT §8.4 item 8: the related link "Also: target with uplift ›" is gone from every use case;
  // the workbench stays reachable at #/uplift (the route below) and from Configurations → Advanced.
  const winBack = { id: "win-back", name: "Win-back", ai_type: "predictive", status: "available" };
  assert.equal(router.runActionsHtml(winBack, null), "");
  assert.equal(router.runActionsHtml({ id: "assistant", ai_type: "generative" }, null), "");
  assert.equal(router.runActionsHtml({ id: "soon", ai_type: "predictive", status: "planned" }, null), "");
  assert.equal(router.resolveRoute(["uplift"]).name, "uplift", "#/uplift still opens the workbench");
  assert.equal(router.resolveRoute(["uplift", "win-back"]).name, "uplift", "#/uplift/<uc> still opens its Setup");
});

test("a finished scoring run gets the Campaign results flow block; a training run does not", () => {
  const winBack = { id: "win-back", name: "Win-back", ai_type: "predictive" };
  const scoring = { run_id: "r1", mode: "score", state: "done" };
  const html = router.runActionsHtml(winBack, scoring);
  assert.match(html, /<a class="block" href="#\/campaign\/win-back\/r1" data-action="campaign-results">/);
  assert.match(html, /<span>Campaign results<\/span><span class="bstate waiting">After the campaign<\/span>/);
  assert.ok(!html.includes("Also: target with uplift"), "the related link is for the use case header only");
  assert.equal(router.runActionsHtml(winBack, { ...scoring, mode: "train" }), "");
  assert.equal(router.runActionsHtml(winBack, { ...scoring, state: "running" }), "");
});

/** The 409 `POST /uplift/runs` really sends (api/routes/uplift.py `_validation_conflict`): the two
    reports at the top level, beside an error envelope that is always an object. */
const REFUSED = {
  detail: {
    code: "UPLIFT_VALIDATION_FAILED",
    message: "This file cannot be used as an experiment yet: TREATMENT_NOT_RANDOM.",
    path: null,
  },
  validation: {
    schema_version: 1,
    upload_id: "u9",
    passed: true,
    error_count: 0,
    warning_count: 1,
    checks: [
      {
        code: "LOW_POSITIVE_RATE",
        severity: "warning",
        message: "Only a few customers converted.",
        suggestion: "Check the outcome column.",
        details: {},
        acknowledged: false,
      },
    ],
  },
  uplift_validation: {
    schema_version: 1,
    upload_id: "u9",
    treatment_column: "treatment",
    passed: false,
    causal: false,
    randomness_auc: 0.8821,
    checks: [
      {
        code: "TREATMENT_NOT_RANDOM",
        severity: "error",
        message: "Who was treated can be predicted from the customer data.",
        suggestion: "Use a campaign whose treatment was assigned at random.",
        details: { auc: 0.8821 },
        acknowledgeable: true,
        acknowledged: false,
      },
    ],
  },
};

test("a real 409 from POST /uplift/runs renders both reports and the acknowledge control", async () => {
  const controller = await import(new URL("modules/uplift/controller.js", UI));
  const { ApiError } = await import(new URL("api.js", UI));
  const { upliftScreenHtml } = await import(new URL("modules/uplift/views.js", UI));

  // The parser, on the exact body shape.
  const parsed = controller.refusal(new ApiError(409, "UPLIFT_VALIDATION_FAILED", "no", REFUSED));
  assert.deepEqual(parsed, { validation: REFUSED.validation, upliftValidation: REFUSED.uplift_validation });
  // The nested fallback still works, and anything that is not a 409 with a report is not a refusal.
  const nested = { detail: { validation: REFUSED.validation, uplift_validation: REFUSED.uplift_validation } };
  assert.deepEqual(controller.refusal(new ApiError(409, "X", "no", nested)), parsed);
  assert.equal(controller.refusal(new ApiError(409, "X", "no", { detail: REFUSED.detail })), null);
  assert.equal(controller.refusal(new ApiError(422, "X", "no", REFUSED)), null);

  // End to end through the Setup controller: submit, get the 409, render what the state holds.
  reply("/uplift/runs", 409, REFUSED);
  const uc = {
    id: "win-back",
    name: "Win-back",
    entity: "customer",
    marker: "P",
    stars: "★",
    ai_type: "predictive",
    lifecycle_stage: "Retention",
  };
  let renders = 0;
  const setup = controller.createSetupController(uc, () => (renders += 1));
  Object.assign(setup.state, {
    mode: "train",
    upload: {
      upload_id: "u9",
      profile: {
        file_name: "c.csv",
        row_count: 10,
        column_count: 4,
        file_size_bytes: 100,
        columns: ["customer_id", "treatment", "converted", "visits"].map((name) => ({ name })),
      },
    },
    pk: "customer_id",
    target: "converted",
    treatment: "treatment",
  });
  const listeners = {};
  const form = { addEventListener: (event, fn) => (listeners[event] = fn) };
  setup.bind({ querySelector: (sel) => (sel === "#u-setup" ? form : null), querySelectorAll: () => [] });
  calls.length = 0;
  listeners.submit({ preventDefault() {} });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(
    calls.map(([method, path]) => [method, path]),
    [["POST", "/uplift/runs"]],
  );
  const s = setup.state;
  assert.equal(s.submitError, null, "a refusal is not a generic error");
  assert.deepEqual(s.upliftValidation, REFUSED.uplift_validation);
  assert.deepEqual(s.validation, REFUSED.validation);
  assert.ok(renders > 0);
  const html = upliftScreenHtml(uc, s);
  assert.match(html, /data-uack="TREATMENT_NOT_RANDOM"/);
  assert.match(html, /Who was treated can be predicted from the customer data/);
  assert.match(html, /Only a few customers converted/);
  // The randomness measure is merged into the refusal and red, with the limit the check used.
  assert.match(html, /<span class="pill bad" data-code="RANDOMNESS">Not random<\/span>/);
  assert.match(html, /Randomness measured 0\.882 \(0\.5 = random\)/);
  assert.ok(!/undefined|NaN/.test(html));
});

test("the output page asks for the budget curve once a recommendation exists, and a refusal stays in its card", async () => {
  reply("/runs/r2", 200, {
    run: { run_id: "r2", mode: "score", state: "done", created_at: "2026-09-01T00:00:00Z", file_name: "f.csv" },
    status: { stages: [] },
  });
  reply("/runs/r2/uplift/policy_recommendation.json", 200, {
    run_id: "r2",
    computed_on: "scored",
    rows: 10,
    eligible_persuadables: 4,
    contacts_recommended: 4,
    stop_reason: "all_persuadables",
    budget_contacts: null,
    predicted_incremental_conversions: 1.2,
    expected_incremental_conversions: null,
    cost_per_contact: null,
    value_per_conversion: null,
    expected_cost: null,
    expected_value: null,
    expected_net_value: null,
    causal: true,
  });
  reply("/runs/r2/uplift/profit-curve", 409, {
    detail: { code: "PROFIT_CURVE_UNAVAILABLE", message: "No budget curve for this run." },
  });
  calls.length = 0;
  const app = fakeApp();
  const parts = ["uplift", "win-back", "output", "r2"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.ok(calls.some(([method, path]) => method === "GET" && path === "/runs/r2/uplift/profit-curve"));
  assert.match(app.innerHTML, /What if the budget changed\?/);
  assert.match(app.innerHTML, /No budget curve for this run\./);
  assert.match(app.innerHTML, /Targeting recommendation/);
  assert.ok(!/undefined|NaN/.test(app.innerHTML));
});

test("the output page without a recommendation never asks for a budget curve", async () => {
  calls.length = 0;
  const app = fakeApp();
  const parts = ["uplift", "win-back", "output", "r1"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.ok(!calls.some(([, path]) => path.includes("profit-curve")));
  assert.ok(!/What if the budget changed\?/.test(app.innerHTML));
});

// --- Plan M M173 (DEC-1603): no request for what is known not to exist -------------------------------------
//
// The browser logs every 404 and 409 as a console error, however the page handles it, so a page that asks
// for a file it can tell is not there is noisy for ever. Each page below asks the thing that already knows.

const calledPaths = () => calls.map(([, path]) => path);

test("the campaign page asks the value view first, and draws 'no results yet' without asking for results that cannot exist", async () => {
  reply("/runs/r_none", 200, {
    run: { run_id: "r_none", mode: "score", state: "done", created_at: "2026-09-01T00:00:00Z", file_name: "f.csv" },
    status: { stages: [] },
  });
  reply("/pilot/roi/r_none", 200, { run_id: "r_none", status: "not_measured", source: null, campaign_id: null, causal: false });
  calls.length = 0;
  const app = fakeApp();
  const parts = ["campaign", "win-back", "r_none"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.ok(calledPaths().includes("/pilot/roi/r_none"), "the value view was asked");
  assert.ok(!calledPaths().includes("/runs/r_none/campaign-results"), "no request that could only answer 404");
  assert.match(app.innerHTML, /No campaign results yet/);
  assert.ok(!/undefined|NaN/.test(app.innerHTML));
});

test("the campaign page still asks for the report when the value view says something was measured, or cannot say", async () => {
  const run = (id) => ({
    run: { run_id: id, mode: "score", state: "done", created_at: "2026-09-01T00:00:00Z", file_name: "f.csv" },
    status: { stages: [] },
  });
  reply("/runs/r_meas", 200, run("r_meas"));
  reply("/pilot/roi/r_meas", 200, { run_id: "r_meas", status: "not_mature", source: "incrementality_report", campaign_id: null });
  reply("/runs/r_unknown", 200, run("r_unknown")); // no /pilot/roi/r_unknown: the API answers 404, so the value view is not known
  for (const id of ["r_meas", "r_unknown"]) {
    calls.length = 0;
    const parts = ["campaign", "win-back", id];
    window.location.hash = `#/${parts.join("/")}`;
    await router.resolveRoute(parts).render(fakeApp(), parts);
    assert.ok(calledPaths().includes(`/runs/${id}/campaign-results`), `${id}: the report is asked for`);
  }
});

test("a contact list ranked by the propensity model shows the API's refusal of a budget curve without asking for one", async () => {
  reply("/runs/r_risk", 200, {
    run: {
      run_id: "r_risk",
      mode: "score",
      state: "done",
      created_at: "2026-09-01T00:00:00Z",
      file_name: "f.csv",
      artefacts: { "policy_recommendation.json": "k", "ranking_choice.json": "k", "scoring_summary.json": "k" },
    },
    status: { stages: [] },
  });
  reply("/runs/r_risk/uplift/policy_recommendation.json", 200, {
    run_id: "r_risk",
    computed_on: "scored",
    rows: 10,
    eligible_persuadables: 4,
    contacts_recommended: 4,
    stop_reason: "all_persuadables",
    budget_contacts: null,
    predicted_incremental_conversions: 1.2,
    expected_incremental_conversions: null,
    cost_per_contact: null,
    value_per_conversion: null,
    expected_cost: null,
    expected_value: null,
    expected_net_value: null,
    causal: true,
  });
  reply("/runs/r_risk/artefacts/ranking_choice.json", 200, {
    run_id: "r_risk",
    ranking: "propensity_model",
    code: "UPLIFT_NOT_BETTER_THAN_RISK",
    beats_risk: false,
    contacts: 4,
    reason: "This model does not beat risk ranking.",
  });
  reply("/runs/r_risk/artefacts/scoring_summary.json", 200, { run_id: "r_risk" });
  calls.length = 0;
  const app = fakeApp();
  const parts = ["uplift", "win-back", "output", "r_risk"];
  window.location.hash = `#/${parts.join("/")}`;
  await router.resolveRoute(parts).render(app, parts);
  assert.ok(!calledPaths().some((p) => p.includes("profit-curve")), "no budget-curve request that can only answer 409");
  assert.match(app.innerHTML, /What if the budget changed\?/);
  assert.match(
    app.innerHTML,
    /ranked by likelihood because the effect model does not beat ranking by risk, so it has no budget curve\./, // Plan M M172
  );
});

test("the model page makes no request for a saved estimate; opening the card reads it, once", async () => {
  const controller = await import(new URL("modules/uplift/controller.js", UI));
  reply("/runs/r_ope", 200, {
    run: {
      run_id: "r_ope",
      mode: "train",
      state: "done",
      created_at: "2026-09-01T00:00:00Z",
      file_name: "f.csv",
      problem_type: "uplift",
      artefacts: { "run.json": "k" },
    },
    status: { stages: [] },
  });
  reply("/runs/r_ope/uplift/ope_report.json", 200, { run_id: "r_ope", policy_description: "top 10%", rows: 100, estimates: [] });
  calls.length = 0;
  let renders = 0;
  const model = controller.createModelController("r_ope", () => (renders += 1));
  await model.load();
  assert.ok(!calledPaths().some((p) => p.endsWith("ope_report.json")), "not asked for with the page");
  assert.equal(model.state.ope.report, null);
  // The card opens: that is when the saved estimate is read.
  const listeners = {};
  const card = { open: true, addEventListener: (event, fn) => (listeners[event] = fn) };
  model.bind({ querySelector: (sel) => (sel === "details.uwhatif" ? card : null) });
  await listeners.toggle();
  assert.ok(calledPaths().includes("/runs/r_ope/uplift/ope_report.json"));
  assert.equal(model.state.ope.report.policy_description, "top 10%");
  assert.equal(model.state.ope.open, true);
  assert.equal(renders, 1, "repainted with the saved estimate");
  const asked = calledPaths().filter((p) => p.endsWith("ope_report.json")).length;
  await listeners.toggle(); // closing and opening again does not ask again
  assert.equal(calledPaths().filter((p) => p.endsWith("ope_report.json")).length, asked);
});

test("opening the estimate card when nothing was estimated leaves it open and empty, with no error", async () => {
  const controller = await import(new URL("modules/uplift/controller.js", UI));
  const { modelPageHtml } = await import(new URL("modules/uplift/views.js", UI));
  reply("/runs/r_noope", 200, {
    run: {
      run_id: "r_noope",
      mode: "train",
      state: "done",
      created_at: "2026-09-01T00:00:00Z",
      file_name: "f.csv",
      problem_type: "uplift",
      artefacts: { "run.json": "k" },
    },
    status: { stages: [] },
  });
  const model = controller.createModelController("r_noope", () => {});
  await model.load();
  const listeners = {};
  const card = { open: true, addEventListener: (event, fn) => (listeners[event] = fn) };
  model.bind({ querySelector: (sel) => (sel === "details.uwhatif" ? card : null) });
  await listeners.toggle();
  assert.equal(model.state.ope.report, null);
  assert.equal(model.state.ope.error, null, "no estimate yet is not an error");
  const html = modelPageHtml({ id: "win-back", name: "Win-back" }, model.state.run, model.state.art, model.state.ope);
  assert.match(html, /<details class="adv ufold uwhatif" open>/, "the card stays open once opened");
});

test("a saved estimate that arrives after the person has estimated does not replace their result or the share they typed", async () => {
  const controller = await import(new URL("modules/uplift/controller.js", UI));
  reply("/runs/r_race", 200, {
    run: { run_id: "r_race", mode: "train", state: "done", created_at: "2026-09-01T00:00:00Z", file_name: "f.csv", problem_type: "uplift", artefacts: { "run.json": "k" } },
    status: { stages: [] },
  });
  let release = () => {};
  const gate = new Promise((resolve) => (release = resolve));
  replies.set("/runs/r_race/uplift/ope_report.json", { status: 200, body: { run_id: "r_race", policy_description: "OLD saved", rows: 1, estimates: [] }, gate });
  reply("/runs/r_race/uplift/ope", 200, { run_id: "r_race", policy_description: "NEW just now", rows: 2, estimates: [] });
  const model = controller.createModelController("r_race", () => {});
  await model.load();
  const listeners = {};
  const card = { open: true, addEventListener: (event, fn) => (listeners[event] = fn) };
  const form = { addEventListener: (event, fn) => (listeners[`form:${event}`] = fn) };
  const input = { value: "25" };
  model.bind({ querySelector: (sel) => ({ "details.uwhatif": card, "#u-ope": form, "#u-ope-share": input })[sel] || null });
  const reading = listeners.toggle(); // the saved estimate is on its way
  await listeners["form:submit"]({ preventDefault() {} }); // the person submits first
  assert.equal(model.state.ope.report.policy_description, "NEW just now");
  release();
  await reading;
  assert.equal(model.state.ope.report.policy_description, "NEW just now", "the late saved estimate did not overwrite it");
});

test("a failure that is not the API's while reading the saved estimate is shown on the card, not thrown out of the listener", async () => {
  const controller = await import(new URL("modules/uplift/controller.js", UI));
  reply("/runs/r_net", 200, {
    run: { run_id: "r_net", mode: "train", state: "done", created_at: "2026-09-01T00:00:00Z", file_name: "f.csv", problem_type: "uplift", artefacts: { "run.json": "k" } },
    status: { stages: [] },
  });
  const model = controller.createModelController("r_net", () => {});
  await model.load();
  const listeners = {};
  const card = { open: true, addEventListener: (event, fn) => (listeners[event] = fn) };
  model.bind({ querySelector: (sel) => (sel === "details.uwhatif" ? card : null) });
  const before = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    text: async () => {
      throw new TypeError("the body stream broke"); // not an ApiError: it used to leave the listener as a rejection
    },
  });
  try {
    await listeners.toggle(); // must not reject
  } finally {
    globalThis.fetch = before;
  }
  assert.ok(model.state.ope.error, "the failure is kept for the card to show");
});
