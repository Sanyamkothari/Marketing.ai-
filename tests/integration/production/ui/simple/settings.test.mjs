/* Plan H M82: the Configurations page (`#/settings`) in the whole page with sign-in off - the AI service,
   Privacy and Schedules; the advanced tools folded away; no Admin while sign-in is off; About says
   the version and that sign-in is off - and, from its pure builder, the Admin group an Admin gets
   once sign-in is on. */
import { test } from "node:test";
import fs from "node:fs";
import assert from "node:assert/strict";
import { $, $$, until } from "../harness.mjs";
import { fixture, installWholePage } from "./fake.mjs";

const world = { runs: fixture("runs_empty"), waiting: null };
const { w } = await installWholePage({ hash: "#/settings", world });
const { settingsHtml } = await import("../../../../../ui/modules/simple/pages.js");

const hrefs = (sel) => $$(`${sel} a`).map((a) => a.getAttribute("href"));

test("Configurations groups what a new user does not need, each a link to a screen that already exists", async () => {
  await until(() => $("[data-settings-main]") && $("[data-signin-off]"), 3000, "the Configurations page");
  assert.equal($("main h1").textContent, "Configurations");
  // Plan M M173: Costs (`#/cost`) had no way in; it is the fourth entry.
  // Plan M M192 (DEC-1622): the AI service has its own page, Configurations › AI service, instead of the Connections page.
  assert.deepEqual(hrefs("[data-settings-main]"), ["#/settings/ai", "#/privacy/consent", "#/monitoring/schedules", "#/cost"]);
  assert.deepEqual(
    $$("[data-settings-main] a").map((a) => a.textContent),
    ["AI service", "Privacy", "Schedules", "Costs"],
  );
  assert.equal($("#pb-bar .tn-item.on").textContent.trim(), "Configurations");
});

test("the advanced tools are folded away: uplift, the data kit, raw tables, Model health, the assistant", () => {
  const details = $("[data-settings-advanced] details");
  assert.ok(details, "under a disclosure");
  assert.equal(details.open, false, "closed until asked for");
  assert.equal(details.querySelector("summary").textContent, "Advanced tools");
  assert.deepEqual(
    $$("[data-settings-advanced] .sp-entry").map((li) => (li.querySelector("a, .sp-label") || {}).textContent),
    [
      "Campaign effect workbench", // Plan M M172: "uplift" is the effect of contacting them
      "Data request kit",
      "Build from raw tables",
      "Model health",
      // Plan M M173: `#/approvals` had a notice that exists only while a model waits; and a second way in to
      // three screens that had one each
      "Waiting for approval",
      "Data Quality Manager",
      "Check a past campaign",
      // Plan M M178: Reports' way in while the classic layout has no sidebar
      "Reports",
      // Stage 0 freeze: the proof pages are listed here and nowhere on the main path
      "Value Proof Packs",
      "Programme summary",
      // Plan M M175 and M179: the Overview's and the Data page's ways in, the same way
      "Overview",
      "Data",
      "Contact lists waiting for results",
      "Document assistant",
    ],
  );
  assert.deepEqual(hrefs("[data-settings-advanced]"), [
    "#/uplift",
    "#/pilot/kit",
    "#/monitoring/alerts",
    "#/approvals",
    "#/doctor",
    "#/audit",
    "#/reports",
    "#/reports/value-proof",
    "#/reports/programme",
    "#/overview",
    "#/data",
    "#/monitoring/runs",
    "#/uc/ai-onboarding-assistant",
  ]);
});

test("Build from raw tables is plain text saying where it is, not a link to Home", () => {
  const raw = $("[data-settings-advanced] [data-raw-tables]");
  assert.ok(raw, "the entry is there");
  assert.equal(raw.querySelector("a"), null, "no link that does not open what it names");
  assert.equal($('[data-settings-advanced] a[href="#/"]'), null);
  assert.match(raw.textContent, /Open a goal, choose Manual setup, then Build from raw tables\./);
});

test("the Advanced tools card has no padding band above its summary", () => {
  const details = $("[data-settings-advanced] > details.adv");
  assert.ok(details, "the disclosure is the card's only child");
  const css = w.document.getElementById("sp-styles").textContent;
  assert.match(css, /\.sp \.card>details\.adv\{border-top:0;padding:0\}/, "the global details.adv padding is undone in a card");
  assert.ok(details.matches(".sp .card>details.adv"), "the rule reaches the Advanced tools disclosure");
  // It undoes ui/index.html's global rule, which gave the band, and outranks it: (0,3,1) over (0,1,1).
  // jsdom does not cascade shorthands reliably, so the rules are read here; the screenshot shows it.
  const page = fs.readFileSync(new URL("../../../../../ui/index.html", import.meta.url), "utf8");
  assert.match(page, /^details\.adv\{border-top:1px solid var\(--line\);padding:14px 0 0\}$/m, "the global rule it undoes");
});

test("the assistant's id is a real use case", () => {
  const assistant = fixture("industries").industries.flatMap((i) => i.stages.flatMap((s) => s.use_cases));
  assert.ok(assistant.some((u) => u.id === "ai-onboarding-assistant"), "the assistant's id is a real use case");
});

test("with sign-in off there is no Admin group, and About says so with the version", () => {
  assert.equal($("[data-settings-admin]"), null);
  assert.equal($('#app a[href="#/admin/users"]'), null);
  assert.match($("[data-signin-off]").textContent, /Sign-in is off/);
  assert.match($("[data-settings-about]").textContent, new RegExp(fixture("healthz").version.replace(/\./g, "\\.")));
});

test("with sign-in on, an Admin gets Users and Audit log, and a role that may not sees less", () => {
  const draw = (can) => {
    const holder = w.document.createElement("div");
    holder.innerHTML = settingsHtml({ can, status: "signed-in", version: null });
    return holder;
  };
  const admin = draw(() => true);
  assert.deepEqual(
    [...admin.querySelectorAll("[data-settings-admin] a")].map((a) => a.getAttribute("href")),
    ["#/admin/users", "#/admin/audit"],
  );
  assert.equal(admin.querySelector("[data-signin-off]"), null);
  const viewer = draw((method, path) => !["/users", "/audit/events", "/privacy/purposes", "/schedules"].includes(path) && method === "GET");
  assert.equal(viewer.querySelector("[data-settings-admin]"), null);
  assert.equal(viewer.querySelector('a[href="#/privacy/consent"]'), null);
  assert.equal(viewer.querySelector('a[href="#/monitoring/schedules"]'), null);
  assert.equal(viewer.querySelector('a[href="#/connections"]'), null, "changing the AI service is a PUT");
  // Plan M M192: a role that may only read the AI service still finds its page, which says who may connect one; the
  // page's Connect buttons are the PUT (simple/ai_service.test.mjs).
  assert.equal(viewer.querySelector('a[href="#/settings/ai"]').textContent, "AI service");
  assert.equal(viewer.querySelector('a[href^="#/connections/ai/"]'), null, "no key form from Configurations itself");
});

test("v1 (the campaigns layout): Configurations shows AI service and Privacy, the rest is under More tools; classic is unchanged", () => {
  const draw = (v1) => {
    const holder = w.document.createElement("div");
    holder.innerHTML = settingsHtml({ can: () => true, status: "off", version: null, v1 });
    return holder;
  };
  const hrefs = (holder, sel) => [...holder.querySelectorAll(`${sel} a`)].map((a) => a.getAttribute("href"));
  const v1 = draw(true);
  assert.deepEqual(hrefs(v1, "[data-settings-main]"), ["#/settings/ai", "#/privacy/consent"]);
  assert.equal(v1.querySelector("[data-settings-advanced] summary").textContent, "More tools");
  const more = hrefs(v1, "[data-settings-advanced]");
  for (const href of ["#/monitoring/schedules", "#/cost", "#/reports", "#/approvals", "#/doctor", "#/audit"]) {
    assert.ok(more.includes(href), `${href} is listed under More tools`);
  }
  assert.ok(!more.includes("#/overview") && !more.includes("#/data"), "the sidebar's own places are not repeated");
  const classic = draw(false);
  assert.ok(hrefs(classic, "[data-settings-main]").includes("#/monitoring/schedules"));
  assert.equal(classic.querySelector("[data-settings-advanced] summary").textContent, "Advanced tools");
});
