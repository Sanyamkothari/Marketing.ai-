/* The customer journey: Acquisition, Growth and Retain, and the campaign goals that belong to each.

   One list, read by the three stage pages (`modules/lifecycle`), the New campaign wizard's goal step (which groups its
   goals the same way) and the wizard's breadcrumb (which names the stage page a campaign was started from). A card's
   `goal` is a use case id (`configs/use_cases/`); its name on screen is `labels.js` goalName, so a goal reads the same
   everywhere. A card opens a goal only when it IS that goal; a planned model with no goal of its own has `goal: null`
   and reads "Coming soon", so no card opens a page that names something else. A goal may serve more than one card; the wizard lists it once, under the first stage that has it.

   This is a leaf module: it imports only `labels.js`, so any page can read it. */

import { goalName } from "./labels.js";

export const JOURNEYS = Object.freeze([
  {
    id: "acquisition",
    title: "Acquisition",
    description: "This stage will provide models that can be created for acquiring customers.",
    models: [
      { id: "lead-prediction", label: "Lead prediction", goal: "targeted-advertisement" },
      { id: "targeted-product-prediction", label: "Targeted product prediction", goal: "bank-term-deposit" },
    ],
  },
  {
    id: "growth",
    title: "Growth",
    description: "This stage will provide models that can be created for growing customers.",
    models: [
      // The e-mail goal chooses, for each customer, which offer to send (or none) by how much it changes their buying.
      // It is not a product recommender, so the card does not say so.
      { id: "next-best-offer", label: "Next best offer", goal: "hillstrom-email" },
      // No goal yet: it needs the arbitration screen (engine/decide/arbitrate.py). It used to open the offer choice
      // above, a different goal under another name, so it is "Coming soon" until it has its own.
      { id: "next-best-action", label: "Next best action", goal: null },
      { id: "next-best-time", label: "Next best time", goal: "next-best-time" },
      { id: "next-best-channel", label: "Next best channel", goal: "next-best-channel" },
    ],
  },
  {
    id: "retain",
    title: "Retain",
    description: "This stage will provide models that can be created for retaining customers.",
    models: [
      { id: "churn-prediction", label: "Churn prediction", goal: "telco-churn" },
      { id: "win-back-prediction", label: "Win back prediction", goal: "win-back-campaign" },
      // The spend goal keeps its place here under its own name; it used to sit behind "Inactivity prediction".
      { id: "customer-spend", label: "Customer spend prediction", goal: "customer-spend" },
      // No goal of their own yet: they used to open other goals (spend, and the same churn goal as the card above).
      { id: "inactivity-prediction", label: "Inactivity prediction", goal: null },
      { id: "early-churn-prediction", label: "Early churn prediction", goal: null },
    ],
  },
]);

/** A stage by its id (the route), or null. */
export const journeyById = (id) => JOURNEYS.find((j) => j.id === id) || null;

/** The first stage a goal belongs to, or null for a goal no stage lists. */
export const journeyOfGoal = (goalId) => JOURNEYS.find((j) => j.models.some((m) => m.goal === goalId)) || null;

/** A card's goal name, as every page shows it. */
export const modelGoalName = (model) => (model && model.goal ? goalName(model.goal, model.goal) : "");

/** Where a card leads: the New campaign wizard with its goal chosen (step 2, Customers), or nowhere without a goal. */
export const goalHref = (model) =>
  model && model.goal ? `#/campaigns/new/customers/${encodeURIComponent(model.goal)}` : null;

// --- where a campaign was started from ----------------------------------------------------------------------------
// A card on a stage page remembers its stage for this tab, so the wizard's breadcrumb leads back there instead of to
// Campaigns. It is forgotten as soon as the person leaves the wizard. Storage may be blocked: then the breadcrumb is
// simply the usual one.

export const ORIGIN_KEY = "marketing-ai.journey-origin";
const WIZARD = /^#\/campaigns\/new(\/|$)/;

export function rememberOrigin(stageId) {
  try {
    window.sessionStorage.setItem(ORIGIN_KEY, stageId);
  } catch {
    // blocked storage: the breadcrumb stays the usual one
  }
}

export function forgetOrigin() {
  try {
    window.sessionStorage.removeItem(ORIGIN_KEY);
  } catch {
    // nothing to forget
  }
}

/** The stage the wizard was opened from, while the person is still in the wizard; else null. */
export function originStage() {
  if (typeof window === "undefined" || !WIZARD.test(window.location.hash || "")) return null;
  try {
    return journeyById(window.sessionStorage.getItem(ORIGIN_KEY));
  } catch {
    return null;
  }
}

// Leaving the wizard (to any page but the stage pages, which set it again) forgets where it was started from.
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("hashchange", () => {
    if (!WIZARD.test(window.location.hash || "")) forgetOrigin();
  });
}
