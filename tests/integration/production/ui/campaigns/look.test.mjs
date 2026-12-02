/* Plan M M186 (DEC-1616): the look of the Campaigns list and the campaign page, in jsdom.

   The builders' markup is parsed into a real document and read the way a browser and a screen reader read it:
   - the list: no breadcrumb (a top-level place), the status chip of components.js in each state's tone with its
     icon hidden and its word read, the goal as a quiet tag, the size of its contact list in a number column, and the result as
     the net value with its likely range (a bar hidden from screen readers, the words beside it) once measured;
   - the campaign page: the name, the status chip and the view's ONE primary action in the header, underline tabs
     (role=tablist, aria-selected, the Technical tab marked for M180) over a tab panel named by its tab, the KPI row
     of stat tiles, "What was sent" as a definition list;
   - the Results tab: the results file's drop zone is the file input's label (one file button, CSV or Parquet), the
     form's "Add results" is the only primary; once measured, the evidence chip and the two figures with their ranges.
   Run through tests/integration/test_campaigns_page_ui.py with M176's suites. */
import { test } from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM(`<!DOCTYPE html><html><head></head><body><div id="app"></div></body></html>`, {
  url: "http://localhost/ui/#/",
  pretendToBeVisual: true,
});
globalThis.window = dom.window;
globalThis.document = dom.window.document;

const { STATUS } = await import("../../../../../ui/modules/campaigns/status.js");
const views = await import("../../../../../ui/modules/campaigns/views.js");
const app = document.getElementById("app");
const draw = (html) => {
  app.innerHTML = html;
  return app;
};
const $ = (sel) => app.querySelector(sel);
const $$ = (sel) => [...app.querySelectorAll(sel)];

const base = {
  campaign_id: "c_20261001_aaaaaaaa",
  kind: "scored",
  name: "Win-back, October list",
  use_case_id: "win-back-campaign",
  run_ids: ["r_20261001_00000001"],
  treatment_start: "2026-10-01T09:00:00Z",
  outcome_window_days: 30,
  status: "live",
  outcomes: null,
  test_plan_hash: "abc",
  measured_at: null,
  counts: { intended_treated: 900, intended_holdout: 100 },
};
const plan = { analysis_date: "2026-11-12", outcome_column: "reactivated", positive_label: "1" };
const fig = (value, text, format = "inr") => ({ value, text, format, sources: [], formula: null });
const proof = {
  claim: "proven",
  headline: "Extra outcomes because of the campaign: +26 (likely +9 to +43). Net value ₹88,187 to ₹4,18,481 (4.18 lakh).",
  sections: [
    {
      key: "incremental",
      lines: [
        { label: "Difference", value: fig(0.006, "+0.6 points", "points"), low: fig(0.002, "+0.2"), high: fig(0.01, "+1.0") },
        { label: "Extra outcomes because of the campaign", value: fig(26, "+26", "signed_count"), low: fig(9, "+9", "signed_count"), high: fig(43, "+43", "signed_count") },
      ],
    },
    {
      key: "net_value",
      lines: [
        { label: "Value of what the campaign changed", value: fig(249913, "₹2,49,913"), low: fig(88830, "₹88,830"), high: fig(419124, "₹4,19,124") },
        { label: "Net value", value: fig(249269.49, "₹2,49,269 (2.49 lakh)"), low: fig(88187.1, "₹88,187"), high: fig(418481.2, "₹4,18,481 (4.18 lakh)") },
      ],
    },
  ],
};
const entry = (campaign, status, extra = {}) => ({ campaign, view: { campaign, plan }, proof: null, goal: "Win back lapsed customers", status, ...extra });
const measured = { ...base, campaign_id: "c_20261001_bbbbbbbb", status: "measured", measured_at: "2026-11-13T00:00:00Z" };

test("the list: no breadcrumb, a status chip of the one mapping per state, the goal as a tag, numbers in a number column", () => {
  draw(
    views.campaignsListHtml({
      entries: [
        entry({ ...base, test_plan_hash: null, campaign_id: "c_1" }, STATUS.draft),
        entry({ ...base, campaign_id: "c_2" }, STATUS.live),
        entry({ ...base, campaign_id: "c_3" }, STATUS.waiting),
        entry(measured, STATUS.measured, { proof }),
      ],
    }),
  );
  assert.equal($(".crumbs"), null, "Campaigns is a top-level place");
  assert.equal($$(".head-actions .btn.primary").length, 1);
  const chips = $$("tbody [data-status]");
  assert.deepEqual(
    chips.map((c) => [c.dataset.status, c.dataset.tone, c.textContent]),
    [
      ["draft", "neutral", "Draft"],
      ["live", "info", "Live"],
      ["waiting", "warning", "Waiting for results"],
      ["measured", "good", "Measured"],
    ],
  );
  for (const c of chips) {
    assert.ok(c.classList.contains("badge"), "the components.js chip, not the old black badge");
    assert.equal(c.querySelector("svg").getAttribute("aria-hidden"), "true", "an icon beside the word, never colour alone");
  }
  for (const tr of $$("tbody tr")) {
    assert.equal(tr.querySelector("td:nth-child(2) .tag").textContent, "Win back lapsed customers");
    assert.ok(tr.querySelector("td:nth-child(4)").classList.contains("num"), "right-aligned, tabular figures");
  }
  assert.equal($("thead th:nth-child(4)").className, "num");
});

test("the list: a measured campaign's result is its net value and likely range, not a sentence", () => {
  draw(views.campaignsListHtml({ entries: [entry(measured, STATUS.measured, { proof })] }));
  const cell = $("[data-result]");
  assert.equal(cell.querySelector(".cp-result-value .num").textContent, "₹2.49 lakh");
  assert.equal(cell.querySelector(".cp-result-value .num").getAttribute("title"), "₹2,49,269 (2.49 lakh)");
  assert.equal(cell.querySelector(".vr-text").textContent, "Likely ₹88,187 to ₹4.18 lakh", "the words a screen reader reads");
  assert.equal(cell.querySelector(".vr-track").getAttribute("aria-hidden"), "true");
  assert.ok(cell.querySelector(".vr-dot"), "the dot marks the net value inside its range");
  assert.ok(!cell.textContent.includes(proof.headline), "the Pack's sentence stays on the Results tab");
  // No Pack (it could not be read): the verdict's short sentence; nothing at all: "Measured".
  const verdict = { headline: "The campaign added about 26 conversions" };
  draw(views.campaignsListHtml({ entries: [entry(measured, STATUS.measured, { view: { campaign: measured, verdict } })] }));
  assert.equal($("[data-result]").textContent, verdict.headline);
  // The long recorded name is one secondary line, whole in its tooltip.
  const sub = $(".cp-sub");
  assert.equal(sub.getAttribute("title"), base.name);
  assert.ok(sub.hasAttribute("data-user-text"));
});

test("the list: the server's own default name is not shown as a second name; a person's name and a custom goal's are", () => {
  const second = (campaign) => {
    draw(views.campaignsListHtml({ entries: [entry(campaign, STATUS.live)] }));
    return $(".cp-sub") ? $(".cp-sub").textContent : null;
  };
  // Made by the server: "<goal>, <start day>". The engine's old wording and the screens' wording are both just that.
  const made = { ...base, campaign_id: "c_a", use_case_id: "retail-win-back", treatment_start: "2026-12-01T08:01:09Z" };
  assert.equal(second({ ...made, name: "Retail Win-back, 1 Dec 2026" }), null, "the engine's old default name");
  assert.equal(second({ ...made, name: "Bring back shoppers who stopped buying, 1 Dec 2026" }), null, "the new default name");
  assert.equal(second({ ...made, name: "Retail Win-back, 1 Dec 2026 (2)" }), null, "a second one that day");
  // A person's own name stays, even when it ends in a date that is not the start day.
  assert.equal(second({ ...made, name: "Diwali push" }), "Diwali push");
  assert.equal(second({ ...made, name: "Diwali push, 12 Nov 2026" }), "Diwali push, 12 Nov 2026", "another day");
  // A custom goal's title is cut short, so its recorded name is the line that gives it in full.
  const custom = { ...made, use_case_id: "custom-customers-who-will-buy-again-in-90-days-9919" };
  assert.equal(
    second({ ...custom, name: "Customers who will buy again in 90 days, 1 Dec 2026" }),
    "Customers who will buy again in 90 days, 1 Dec 2026",
  );
});

test("a campaign page does not name the campaign twice under the title either", () => {
  const made = { ...base, use_case_id: "retail-win-back", treatment_start: "2026-12-01T08:01:09Z", name: "Retail Win-back, 1 Dec 2026" };
  draw(views.campaignPageHtml(pageModel({ campaign: made, view: { campaign: made, plan }, status: STATUS.live })));
  assert.equal($("[data-long-name]"), null, "the goal and the month are already said");
  const typed = { ...made, name: "Diwali push" };
  draw(views.campaignPageHtml(pageModel({ campaign: typed, view: { campaign: typed, plan }, status: STATUS.live })));
  assert.equal($("[data-long-name]").textContent, "Diwali push");
});

test("the list: no campaigns is an empty state with an icon, one sentence and the one primary action", () => {
  draw(views.campaignsListHtml({ entries: [] }));
  const empty = $("[data-campaigns-empty] .empty-state");
  assert.ok(empty.querySelector(".es-icon svg"), "a line icon");
  assert.equal(empty.querySelectorAll("a, button").length, 1);
  assert.equal($$(".btn.primary").length, 1, "the empty state's action is the page's one primary");
});

const pageModel = (over = {}) => ({
  campaign: base,
  view: { campaign: base, plan },
  plan,
  status: STATUS.live,
  goal: "Win back lapsed customers",
  tab: "overview",
  results: {},
  refresh: {},
  summary: { treat_rows: 900, total_rows: 1000, offer_counts: { "Discount 10%": 900 } },
  contactListHref: "/runs/r_1/treat_list.csv",
  canAdd: true,
  canRefresh: true,
  ...over,
});

test("the campaign page: the name, its status chip and the view's one primary action in the header, over underline tabs", () => {
  draw(views.campaignPageHtml(pageModel({ summary: null })));
  assert.equal($$("h1").length, 1);
  assert.equal($(".head .cp-title [data-status]").textContent, "Live");
  assert.equal($(".head .cp-title [data-status]").dataset.tone, "info");
  const list = $('[role="tablist"]');
  assert.equal(list.getAttribute("aria-label"), "Campaign");
  const tabs = $$('[role="tab"]');
  assert.deepEqual(tabs.map((t) => t.dataset.tab), ["overview", "audience", "results", "technical"]);
  assert.deepEqual(tabs.map((t) => t.getAttribute("aria-selected")), ["true", "false", "false", "false"]);
  assert.deepEqual(tabs.map((t) => t.getAttribute("tabindex")), ["0", "-1", "-1", "-1"], "a roving tabindex: arrows move");
  assert.ok(tabs[3].hasAttribute("data-technical"), "M180's switch still hides Technical details");
  const panel = $('[role="tabpanel"]');
  assert.equal(panel.getAttribute("aria-labelledby"), "cp-tab-overview");
  assert.ok(document.getElementById("cp-tab-overview"), "the panel is named by its tab");
  // One primary per view, in the header, by tab.
  const primaryOf = (over) => {
    draw(views.campaignPageHtml(pageModel(over)));
    const all = $$(".btn.primary");
    return all.map((b) => [b.closest(".head") ? "head" : "body", b.textContent.trim()]);
  };
  assert.deepEqual(primaryOf({}), [["head", "Download contact list"]]);
  assert.deepEqual(primaryOf({ tab: "audience" }), [["head", "Download contact list"]]);
  assert.deepEqual(primaryOf({ tab: "results" }), [["body", "Add results"]], "the form's own button");
  assert.deepEqual(primaryOf({ tab: "technical" }), []);
  const done = { ...measured };
  // The Value Proof Pack's "Open the full report" is frozen for v1 (plan stage 0): a measured Results tab has no primary.
  assert.deepEqual(primaryOf({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof, tab: "results" }), []);
  assert.deepEqual(primaryOf({ listHold: "unknown", tab: "audience" }), [], "a held list offers no download");
});

test("the campaign page: where it stands, a KPI row of stat tiles with the net value's range, and what was sent as a definition list", () => {
  const done = { ...measured };
  draw(views.campaignPageHtml(pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof })));
  assert.equal($("[data-overview] [data-next-step]").textContent, "Measured on 13 Nov 2026. Read the result on the Results tab.");
  assert.ok($("[data-overview] .cp-stand-icon.tone-good svg"), "the status's own icon and tone");
  assert.ok($("[data-overview] [data-refresh-ask].btn.secondary"), "Refresh the list stays a secondary action");
  const tiles = $$("[data-kpis] > .stat");
  assert.deepEqual(
    tiles.map((t) => [t.querySelector(".stat-label").textContent, t.querySelector(".stat-value").textContent]),
    [
      ["Contacted", "900"],
      ["Comparison group", "100"],
      ["Net value", "₹2.49 lakh"],
    ],
  );
  assert.equal($("[data-tile-value] .vr-text").textContent, "Likely ₹88,187 to ₹4.18 lakh");
  assert.equal($$("dl.cp-dl > .cp-kv-row > dt").length, 3);
  assert.deepEqual(
    $$("dl.cp-dl dd").map((d) => d.textContent),
    ["1 Oct 2026", "900 customers", "900 customers"],
  );
});

test("the Results tab: the results file's drop zone is the file input's label, with one file button", () => {
  draw(views.campaignPageHtml(pageModel({ tab: "results", status: STATUS.waiting })));
  const zone = $("[data-results-drop]");
  assert.equal(zone.tagName, "LABEL");
  const input = $("[data-results-file-input]");
  assert.equal(zone.getAttribute("for"), input.id, "a click anywhere on the zone opens the file chooser");
  assert.ok(zone.contains(input));
  assert.equal(input.getAttribute("accept"), ".csv,.parquet");
  assert.ok(input.required);
  assert.match(zone.textContent, /Drop the results file here, or choose a file/);
  assert.equal($("[data-results-chosen]").hidden, true, "nothing is named until a file is chosen");
  assert.equal($$("form .btn.primary").length, 1);
  assert.equal($("form .btn.primary").getAttribute("type"), "submit");
});

test("the Results tab once measured: the evidence chip, the Pack's sentence and two figures with their ranges", () => {
  const done = { ...measured };
  draw(views.campaignPageHtml(pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof, tab: "results" })));
  const chip = $("[data-evidence] [data-status]");
  assert.deepEqual([chip.textContent, chip.dataset.tone], ["Proven", "good"]);
  assert.equal($("[data-headline]").textContent, proof.headline);
  const tiles = $$("[data-result-tiles] > .stat");
  assert.deepEqual(
    tiles.map((t) => [t.querySelector(".stat-value").textContent, t.querySelector(".vr-text").textContent]),
    [
      ["+26", "Likely +9 to +43"],
      ["₹2.49 lakh", "Likely ₹88,187 to ₹4.18 lakh"],
    ],
  );
  // An estimated result says so with its own tone.
  draw(
    views.campaignPageHtml(
      pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof: { ...proof, claim: "stated_random" }, tab: "results" }),
    ),
  );
  assert.deepEqual([$("[data-evidence] [data-status]").textContent, $("[data-evidence] [data-status]").dataset.tone], ["Estimated", "info"]);
});

// --- the reviews' regressions (M186 review) -------------------------------------------------------------------------

/** A Pack whose net value is not measured (no value per outcome entered): only what the campaign changed. */
const noRupees = {
  ...proof,
  sections: [proof.sections[0], { key: "net_value", status: "not_measured", lines: [] }],
};

test("review: a Pack with no rupee value shows what the campaign changed, in the list and the third tile", () => {
  draw(views.campaignsListHtml({ entries: [entry(measured, STATUS.measured, { proof: noRupees })] }));
  const cell = $("[data-result]");
  assert.equal(cell.dataset.result, "changed");
  assert.equal(cell.querySelector(".cp-result-value").textContent, "+26 extra outcomes");
  assert.equal(cell.querySelector(".vr-text").textContent, "Likely +9 to +43");
  assert.ok(!cell.textContent.includes("added about"), "not the verdict's sentence");
  const done = { ...measured };
  draw(views.campaignPageHtml(pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof: noRupees })));
  assert.equal($("[data-tile-value] .stat-label").textContent, "Extra outcomes because of the campaign");
  assert.equal($("[data-tile-value] .stat-value").textContent, "+26");
  assert.ok(!/predicted/i.test($("[data-kpis]").textContent), "a measured campaign shows no prediction beside its figures");
  // No Pack at all: no third tile rather than a prediction.
  draw(views.campaignPageHtml(pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof: null })));
  assert.equal($$("[data-kpis] > .stat").length, 2);
  assert.equal(views.changedUnit({ label: "Extra amount because of the campaign" }), "extra amount");
});

test("review: on a measured Results tab the figures lead and the Pack's sentence is secondary text", () => {
  const done = { ...measured };
  draw(views.campaignPageHtml(pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof, tab: "results" })));
  const holder = $("[data-results-measured]");
  assert.equal(holder.firstElementChild.getAttribute("data-result-tiles"), "", "the KPI row comes first");
  const sentence = $("[data-headline]");
  assert.ok(sentence.classList.contains("cp-help") && !sentence.classList.contains("cp-headline"), "demoted");
  assert.ok(holder.firstElementChild.compareDocumentPosition(sentence) & 4, "the sentence follows the figures");
  // Without figures the sentence is the result, as before.
  draw(views.campaignPageHtml(pageModel({ campaign: done, view: { campaign: done, plan }, status: STATUS.measured, proof: { ...proof, sections: [] }, tab: "results" })));
  assert.ok($("[data-headline]").classList.contains("cp-headline"));
});

test("review: the goal chip stays on one line with an ellipsis and the whole goal in its title", () => {
  draw(views.campaignsListHtml({ entries: [entry(base, STATUS.live)] }));
  const tag = $("tbody td:nth-child(2) .tag");
  assert.equal(tag.getAttribute("title"), "Win back lapsed customers");
  const css = $("style[data-campaigns-style]").textContent;
  assert.match(css, /\.cp \.cp-list \.tag\{display:inline-block;max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap/);
  assert.ok($("tbody .cp-sub").classList.contains("td-sub"), "the long name is the cell's second line (theme td-sub)");
});

test("review: small buttons and links are 40px on a phone or a coarse pointer", () => {
  draw(views.campaignsListHtml({ entries: [entry(base, STATUS.live)] }));
  const css = $("style[data-campaigns-style]").textContent;
  assert.match(css, /@media \(max-width:700px\),\(pointer:coarse\)\{\s*\.cp \.btn\.sm,\.cp \.btn\.tertiary,\.cp \.btn\.quiet\{min-height:40px\}/);
});

test("figureText writes each server figure in ui/format.js's one format", () => {
  assert.equal(views.figureText(fig(418481.2, "₹4,18,481")), "₹4.18 lakh");
  assert.equal(views.figureText(fig(26, "+26", "signed_count")), "+26");
  assert.equal(views.figureText(fig(-3580.84, "-3,580.84", "signed_amount")), "−3,581");
  assert.equal(views.figureText(fig(0.53, "53.2%", "share")), "53.0%");
  assert.equal(views.figureText(fig(null, "Not measured", "text")), "Not measured");
  assert.equal(views.figureText(null), "—");
});

test("a Draft says it is not sent and shows no sent date", () => {
  draw(views.campaignPageHtml(pageModel({ status: STATUS.draft })));
  assert.equal($(".desc").textContent.includes("sent on"), false);
  assert.match($(".desc").textContent, /not sent yet/);
  assert.equal($("[data-what-was-sent] h3").textContent, "What will be sent");
  assert.equal($$("[data-what-was-sent] dt").some((dt) => dt.textContent === "Sent on"), false);
  assert.match($("[data-tile-contacted]").textContent, /To contact/);
  assert.match($("[data-tile-contacted]").textContent, /planned for/);
  assert.doesNotMatch($("[data-tile-contacted]").textContent, /sent the campaign/);
});

test("contact count: the list and the page show the contact list's size; the eligible number is only in the comparison detail", () => {
  // 900 eligible customers are not held back, but the list is only the best 403 of them.
  draw(views.campaignsListHtml({ entries: [entry({ ...base, campaign_id: "c_1" }, STATUS.live, { summary: { treat_rows: 403, total_rows: 1000 } })] }));
  assert.equal($("thead th:nth-child(4)").textContent, "Contact list");
  assert.equal($("tbody td:nth-child(4)").textContent, "403");
  // A list that cannot be read shows no number, never the eligible one.
  draw(views.campaignsListHtml({ entries: [entry({ ...base, campaign_id: "c_2" }, STATUS.live)] }));
  assert.equal($("tbody td:nth-child(4)").textContent, "—");
  // A campaign another tool sent has no list of ours: its reported count stands.
  draw(views.campaignsListHtml({ entries: [entry({ ...base, kind: "external", run_ids: [] }, STATUS.live)] }));
  assert.equal($("tbody td:nth-child(4)").textContent, "900");
  // The page: the tile is the list size; the comparison tile says "eligible".
  draw(views.campaignPageHtml(pageModel({ summary: { treat_rows: 403, total_rows: 1000 } })));
  assert.equal($("[data-tile-contacted] .stat-value").textContent, "403");
  assert.match($("[data-tile-comparison] .stat-caption").textContent, /^900 eligible, 10% kept back for comparison\./);
  assert.match($(".desc").textContent, /sent on .* to 403 customers\./);
  // An unreadable list drops the "to N customers" clause instead of showing a dash.
  draw(views.campaignPageHtml(pageModel({ summary: null })));
  assert.doesNotMatch($(".desc").textContent, /—|to \d/);
});
