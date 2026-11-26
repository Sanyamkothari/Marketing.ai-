// The life-cycle pages: Acquisition (`#/acquisition`), Growth (`#/growth`) and Retain (`#/retain`), the top menu's
// places beside the Overview (`ui/shell.js` TOP_PLACES). Importing this file is the only wiring it needs;
// `ui/index.html`'s PLAN-O block imports it.
//
// Each page is the stage's name and one-line description in the hero, then the models that can be built for that
// stage, as cards. The stages and their cards are `ui/journeys.js` JOURNEYS, the one list the New campaign wizard
// groups its goals by too. Each card is a goal of the wizard: it opens New campaign with that goal already chosen, at
// step 2, Customers, and the wizard's breadcrumb then leads back to this page.

import { esc } from "../../dom.js";
import { JOURNEYS, goalHref, modelGoalName, rememberOrigin } from "../../journeys.js";
import { announceRegistration, registerModule } from "../router.js";

/** The stages, as this module has always exported them (the list itself lives in `ui/journeys.js`). */
export const STAGES = JOURNEYS;

export const ROUTES = STAGES.map((stage) => stage.id);

export { goalHref };

const STYLE_ID = "lc-styles";

const arrow = `<span class="lc-arrow" aria-hidden="true">›</span>`;

/** One model's card: a link that starts a campaign with its goal, or a "Coming soon" card when it has no goal yet. */
export function modelCardHtml(model, index) {
  const tone = `lc-tone-${index % 4}`;
  const href = goalHref(model);
  const body = `<span class="lc-name">${esc(model.label)}</span>`;
  if (href) {
    return `<li><a class="lc-card ${tone}" href="${esc(href)}" data-model="${esc(model.id)}" data-goal="${esc(
      model.goal,
    )}">${body}<span class="lc-foot"><span class="lc-goal">Goal: ${esc(
      modelGoalName(model),
    )}</span><span class="lc-more">Start a campaign ${arrow}</span></span></a></li>`;
  }
  return `<li><span class="lc-card ${tone} soon" role="link" aria-disabled="true" data-model="${esc(
    model.id,
  )}" title="Coming soon">${body}<span class="lc-more">Coming soon</span></span></li>`;
}

/** A stage's page: the hero (name and description), then its models as cards. */
export function stageHtml(stage) {
  return `<main class="screen lc" data-stage="${esc(stage.id)}"><div class="head"><div class="titles"><h1 class="h1">${esc(
    stage.title,
  )}</h1><p class="desc">${esc(stage.description)}</p></div></div><div class="rule"></div>
  <section class="lc-models" aria-labelledby="lc-models-h"><h2 class="lc-h" id="lc-models-h">Models for this stage</h2>
  <ul class="lc-grid">${stage.models.map(modelCardHtml).join("")}</ul></section></main>`;
}

// Tokens only, with the default look's values as fall-backs, so the page reads well with or without ui/minfy.css.
const CSS = `
.lc-models{margin-top:8px}
.lc-h{margin:0 0 20px;font-size:28px;line-height:36px}
.lc-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:20px;margin:0;padding:0;list-style:none}
.lc-card{display:flex;flex-direction:column;justify-content:space-between;gap:28px;min-height:180px;height:100%;padding:28px;border-radius:var(--r-lg,12px);background:var(--mf-lavender,var(--brand-50));color:var(--ink);text-decoration:none;transition:box-shadow .14s ease,transform .14s ease}
.lc-tone-1{background:var(--mf-mint,var(--good-t))}
.lc-tone-2{background:var(--mf-aqua,var(--info-t))}
.lc-tone-3{background:var(--mf-sand,var(--warning-t))}
.lc-name{font-family:var(--mf-serif,inherit);font-size:24px;line-height:31px;font-weight:400;color:var(--ink)}
.lc-foot{display:flex;flex-direction:column;gap:6px}
.lc-goal{font-size:13px;line-height:18px;color:var(--ink2)}
.lc-more{display:inline-flex;align-items:center;gap:6px;font-size:14px;font-weight:700;color:var(--ink)}
.lc-arrow{font-size:18px;line-height:1}
a.lc-card:hover{box-shadow:0 10px 28px rgba(27,38,59,.14);transform:translateY(-2px)}
a.lc-card:hover .lc-more{color:var(--brand-blue)}
a.lc-card:focus-visible{outline:2px solid var(--brand-blue);outline-offset:3px}
.lc-card.soon{cursor:default}
.lc-card.soon .lc-more{color:var(--muted);font-weight:600}
@media (max-width:700px){.lc-card{min-height:140px;padding:22px}.lc-name{font-size:21px;line-height:28px}}
@media (prefers-reduced-motion:reduce){.lc-card{transition:none}a.lc-card:hover{transform:none}}
`;

function injectStyles(doc = document) {
  if (!doc.head || doc.getElementById(STYLE_ID)) return;
  const style = doc.createElement("style");
  style.id = STYLE_ID;
  style.textContent = CSS;
  doc.head.appendChild(style);
}

const hashParts = () => window.location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);

registerModule({
  name: "lifecycle",
  routes: ROUTES,
  render: (app, parts) => {
    injectStyles();
    const stage = STAGES.find((s) => s.id === (parts && parts[0])) || STAGES[0];
    app.innerHTML = stageHtml(stage);
    document.title = `${stage.title} · Campaign Manager.ai`;
    // A card remembers this stage, so the wizard's breadcrumb leads back here.
    for (const card of app.querySelectorAll("a.lc-card")) card.addEventListener("click", () => rememberOrigin(stage.id));
  },
});

// A deep link to one of these pages was resolved by `app.js` before this module existed: draw it now.
if (ROUTES.includes(hashParts()[0])) announceRegistration();
