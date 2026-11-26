/* The Acquisition, Growth and Retain pages (`ui/journeys.js`, `ui/modules/lifecycle`) and how the New campaign wizard
   follows them: every card opens a real goal, names it as every other page does, the wizard groups its goals by the
   same stages, and a campaign started from a stage page leads back to it. */
import { test } from "node:test";
import assert from "node:assert/strict";
import { installPage } from "./harness.mjs";

installPage(() => ({ status: 404, body: { detail: { code: "NOT_HERE", message: "not used" } } }), { hash: "#/retain" });

const journeys = await import("../../../../ui/journeys.js");
const labels = await import("../../../../ui/labels.js");
const lifecycle = await import("../../../../ui/modules/lifecycle/index.js");
const rules = await import("../../../../ui/modules/campaigns/wizard_rules.js");
const views = await import("../../../../ui/modules/campaigns/wizard_views.js");

const ALL = journeys.JOURNEYS.flatMap((j) => j.models.map((m) => ({ journey: j.id, ...m })));

test("the three stages, in the top menu's order, each with its cards", () => {
  assert.deepEqual(
    journeys.JOURNEYS.map((j) => j.title),
    ["Acquisition", "Growth", "Retain"],
  );
  assert.deepEqual(lifecycle.ROUTES, ["acquisition", "growth", "retain"]);
  assert.equal(ALL.length, 10);
});

test("every card opens a goal at the wizard's Customers step, and none says Coming soon", () => {
  for (const model of ALL) {
    assert.ok(model.goal, `${model.id} has a goal`);
    assert.equal(journeys.goalHref(model), `#/campaigns/new/customers/${model.goal}`, model.id);
  }
  const html = journeys.JOURNEYS.map((j) => lifecycle.stageHtml(j)).join("");
  assert.doesNotMatch(html, /Coming soon/);
  assert.equal((html.match(/class="lc-card /g) || []).length, ALL.length);
});

test("a card names its goal in plain words, as the wizard and every other page do", () => {
  for (const model of ALL) {
    const name = journeys.modelGoalName(model);
    assert.equal(name, labels.GOAL_NAMES[model.goal], `${model.goal} has a plain name in ui/labels.js`);
    assert.deepEqual(labels.findNeverShown(name), {}, name);
  }
});

test("the wizard offers every stage goal, grouped by stage, with the rest under Other goals", () => {
  const industries = {
    default_industry: "generic",
    industries: [
      {
        id: "generic",
        stages: [
          { name: "Awareness", use_cases: [{ id: "targeted-advertisement", status: "available" }] },
          { name: "Service", use_cases: [{ id: "payment-propensity", status: "available" }] },
        ],
      },
    ],
  };
  const { goals } = rules.goalCards(industries);
  const ids = goals.map((g) => g.id);
  for (const goal of new Set(ALL.map((m) => m.goal))) assert.ok(ids.includes(goal), `${goal} is offered`);
  assert.equal(goals.find((g) => g.id === "next-best-time").journey, "growth");
  assert.equal(goals.find((g) => g.id === "payment-propensity").journey, undefined, "a goal no stage lists");
  const holder = document.createElement("div");
  holder.innerHTML = views.goalGroupsHtml(goals, null);
  assert.deepEqual(
    [...holder.querySelectorAll(".cw-group-h")].map((h) => h.textContent),
    ["Acquisition", "Growth", "Retain", "Other goals"],
  );
  const growth = [...holder.querySelectorAll('[data-cw-group="growth"] [data-cw-goal]')].map((b) =>
    b.getAttribute("data-cw-goal"),
  );
  assert.deepEqual(growth, ["hillstrom-email", "next-best-time", "next-best-channel"], "in the page's order, once each");
});

test("a campaign started from a stage page leads back to it, and only while in the wizard", () => {
  window.location.hash = "#/campaigns/new/customers/telco-churn";
  journeys.rememberOrigin("retain");
  assert.match(views.pageHtml("customers", ""), /href="#\/retain"[^>]*>Retain</);
  window.location.hash = "#/campaigns";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  window.location.hash = "#/campaigns/new";
  assert.equal(journeys.originStage(), null, "leaving the wizard forgets where it started");
  assert.match(views.pageHtml("goal", ""), /href="#\/campaigns"[^>]*>Campaigns</);
});
