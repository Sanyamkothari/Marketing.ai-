// The "Describe your goal" box at the top of New campaign (custom goals, v1 prototype). Markup only, so the wizard can
// draw it without importing the custom goal page; `./index.js` listens for its submit and its example chips.

import { esc } from "../../dom.js";

export const EXAMPLES = Object.freeze([
  "Customers who bought in the last 3 months but won't buy in the next 2 months",
  "Customers who will buy in the next 30 days",
  "Customers who will buy again within 90 days",
]);

/** The box, then the heading that introduces the ready-made goals below it. */
export function customGoalBoxHtml(text = "") {
  const chips = EXAMPLES.map(
    (example) => `<button type="button" class="cg-chip" data-cg-example="${esc(example)}">${esc(example)}</button>`,
  ).join("");
  return `<section class="card cg-box" data-cg-box>
    <form id="cg-start" class="cg-form" novalidate>
      <label class="cg-label" for="cg-text">Describe your goal</label>
      <p class="cg-hint">In your own words. Campaign Manager.ai drafts it, checks it against your data, and you approve it before anything is trained.</p>
      <div class="cg-row"><input id="cg-text" name="goal" class="cg-input" autocomplete="off" maxlength="400" value="${esc(
        text,
      )}" placeholder="e.g. Customers who bought in the last 3 months but won't buy in the next 2"><button class="btn secondary" type="submit">Continue <span aria-hidden="true">›</span></button></div>
      <div class="cg-chips" aria-label="Examples">${chips}</div>
    </form>
  </section>
  <p class="cg-or">Or pick a ready-made goal</p>`;
}
