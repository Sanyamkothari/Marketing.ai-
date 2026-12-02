// What a campaign is called and where it stands (Plan M M176, DEC-1606).
//
// The ONE rule for a campaign's status chip, used by the Campaigns list and by the campaign page, so the two
// can never disagree. It reads only what the API already answers: the campaign record (`GET /campaigns` or
// `GET /campaigns/{id}`), its test plan (the `plan` of `GET /campaigns/{id}`) and its stored report. Nothing here
// changes what the engine decided; it only puts it in four words. In order:
//
//   Measured             the campaign's final result is stored (`status: measured`). An early look never makes a
//                        campaign Measured: the engine keeps it `live` until the analysis date (DEC-1304).
//   Waiting for results  the results date has come and the result is not stored yet.
//   Draft                one of our own campaigns with no test plan, no results file and no result, whose results
//                        date has not come: how it will be judged is not fixed yet, and Plan M sends no list out
//                        before it is (§3.1; M177's wizard records such a campaign before its plan is approved).
//   Live                 anything else: the list went out and the results date has not come yet. A results file
//                        that is in, or an early look, before that date does not change it (the date decides).
//
// The results date is the test plan's analysis date; without a plan, the day every customer's outcome window
// has closed (the day the campaign went out plus the outcome window). With neither, there is no date to wait
// for, and the campaign stays Live (or Draft) until its result is stored.
//
// Live and Waiting for results are decided by the date alone, as M175's `campaign_state()` decides them for the
// Overview (`engine/measurement/overview.py`); the cases both must agree on are in
// `tests/fixtures/campaigns/status_cases.json` (DEC-1606 (b)).
//
// Every function is pure: no request, no DOM, so node tests can call it directly.

import { monthYear, shortCampaignName, SHORT_NAME_MAX } from "../../format.js";
import { GOAL_NAMES, goalShortName, term } from "../../labels.js";

/** The four chips, in the order a campaign moves through them. `tone` picks the chip's colour. */
export const STATUS = Object.freeze({
  draft: Object.freeze({ key: "draft", label: "Draft", tone: "neutral" }),
  live: Object.freeze({ key: "live", label: "Live", tone: "live" }),
  waiting: Object.freeze({ key: "waiting", label: "Waiting for results", tone: "warn" }),
  measured: Object.freeze({ key: "measured", label: "Measured", tone: "ok" }),
});

const DAY_MS = 24 * 60 * 60 * 1000;

/** `YYYY-MM-DD` of an ISO instant or a Date, in UTC; null for nothing or an unreadable value. */
export function isoDay(value) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const at = value instanceof Date ? value : new Date(value);
  return Number.isNaN(at.getTime()) ? null : at.toISOString().slice(0, 10);
}

/**
 * The day the campaign's results can be read: the test plan's analysis date, else the day the outcome window
 * closes (`treatment_start` + `outcome_window_days`), else null.
 */
export function resultsDue(campaign, plan = null) {
  if (plan && plan.analysis_date) return isoDay(plan.analysis_date);
  const days = campaign ? campaign.outcome_window_days : null;
  if (days === null || days === undefined || !campaign.treatment_start) return null;
  const start = new Date(campaign.treatment_start);
  if (Number.isNaN(start.getTime())) return null;
  return isoDay(new Date(start.getTime() + Number(days) * DAY_MS));
}

/**
 * The status chip: one of `STATUS`. `report` is the stored report when known (an early look is still not a
 * result), `today` the day to judge "the results date has come" by (a Date or `YYYY-MM-DD`; now by default).
 */
export function campaignStatus({ campaign, plan = null, report = null, today = new Date() } = {}) {
  if (!campaign) return STATUS.draft;
  if (campaign.status === "measured") return STATUS.measured;
  const due = resultsDue(campaign, plan);
  const day = isoDay(today);
  if (due && day && day >= due) return STATUS.waiting;
  const ours = !campaign.kind || campaign.kind === "scored";
  if (ours && !campaign.test_plan_hash && !plan && !campaign.outcomes && !report) return STATUS.draft;
  return STATUS.live;
}

/**
 * A campaign another tool ran and that was audited here (Plan M §8 q3): listed, and marked "Sent by another tool"
 * (DEC-1606 (e): the plan's "Run elsewhere" uses "run", a word §4.1 never shows).
 */
export const runElsewhere = (campaign) => !!campaign && campaign.kind === "external";

/** A whole-programme readout (every customer against the universal comparison group), not one campaign. */
export const wholeProgramme = (campaign) => !!campaign && campaign.kind === "programme";

// --- names ------------------------------------------------------------------------------------------------

/**
 * Goal names in business words (Plan M §4.2), by goal id: ONE table, `ui/labels.js` GOAL_NAMES (M172), re-exported
 * here for this folder's callers. Display only: ids, configuration and the API keep their own names.
 */
export { GOAL_NAMES };

/** A goal's name: the §4.2 name (`ui/labels.js` goalName), else the name the API gave (`fallback`), else "Campaign". */
export function goalName(useCaseId, fallback = null) {
  return (useCaseId && GOAL_NAMES[useCaseId]) || fallback || "Campaign";
}

/**
 * The goal's name for a goal of the person's own (`custom-…`), which no list of ours names: the campaign's
 * recorded name without its trailing date ("Customers who will buy in 30 days, 24 Nov 2026" -> "Customers who
 * will buy in 30 days"). Null for any other goal.
 */
export function customGoalName(campaign) {
  if (!campaign || !String(campaign.use_case_id || "").startsWith("custom-") || !campaign.name) return null;
  return String(campaign.name).replace(/,\s*\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s*$/, "").trim() || null;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/**
 * Whether a campaign's recorded name is the one the server gave it when it was made ("<goal>, 1 Dec 2026", with
 * " (2)" when that day's name was taken), not one a person typed. It is recognised by its shape and by the date it
 * ends with being the campaign's own start day, so it does not depend on the goal's name: campaigns made before the
 * server used the screens' goal names carry the engine's own ("Retail Win-back, 1 Dec 2026").
 */
export function isDefaultName(campaign) {
  const found = /^.+, (\d{1,2}) ([A-Z][a-z]{2}) (\d{4})(?: \(\d+\))?$/.exec(String((campaign && campaign.name) || ""));
  if (!found || !campaign.treatment_start) return false;
  const start = new Date(campaign.treatment_start);
  if (Number.isNaN(start.getTime())) return false;
  return (
    Number(found[1]) === start.getUTCDate() &&
    found[2] === MONTHS[start.getUTCMonth()] &&
    Number(found[3]) === start.getUTCFullYear()
  );
}

/** "Oct 2026": the month a campaign went out, in UTC; "" when unknown (`ui/format.js` monthYear). */
export const monthOf = (iso) => monthYear(iso);

export { SHORT_NAME_MAX };

/** Cut `text` to at most `max` characters at a word boundary, ending in "…" when it was cut. */
export function clip(text, max) {
  const s = String(text || "").trim();
  if (s.length <= max) return s;
  const room = s.slice(0, Math.max(1, max - 1));
  const space = room.lastIndexOf(" ");
  const cut = (space > max / 2 ? room.slice(0, space) : room).replace(/[\s,;:·-]+$/, "");
  return `${cut}…`;
}

/**
 * The name a list shows: M172's one rule (`ui/format.js` shortCampaignName), the goal's short name
 * (`ui/labels.js` goalShortName) and the month it went out, at most 40 characters ("Win back lapsed customers —
 * Oct 2026"). `goal` is the API's name for a goal §4.2 does not name. A campaign run elsewhere, or a programme
 * readout, has no goal of ours: its own recorded name is shortened instead. The long recorded name is the subtitle
 * (`campaign.name`).
 */
export function shortName(campaign, goal = null) {
  if (!campaign) return "";
  if (runElsewhere(campaign) || wholeProgramme(campaign) || !campaign.use_case_id) {
    return clip(campaign.name || "Campaign", SHORT_NAME_MAX);
  }
  const id = campaign.use_case_id;
  const head = GOAL_NAMES[id] ? goalShortName(id) : goal || goalName(id);
  return shortCampaignName(head, campaign.treatment_start);
}

// --- the next step -----------------------------------------------------------------------------------------

/**
 * One sentence: what to do next, with the date when there is one. `fmtDay(day)` formats a `YYYY-MM-DD` (the
 * page's own date format is passed in, so this file stays free of the DOM helpers).
 */
export function nextStep({ status, campaign, plan = null, report = null }, fmtDay = (d) => d) {
  const due = resultsDue(campaign, plan);
  switch (status.key) {
    case "draft":
      return "Next step: fix how the result will be judged, then download the contact list.";
    case "live":
      if (report && report.early_look && plan && plan.analysis_date) {
        return `An early look is in. The result is final on ${fmtDay(isoDay(plan.analysis_date))}: add the results again then.`;
      }
      if (campaign && campaign.outcomes && due) {
        return `The results file is in. The result can be read on or after ${fmtDay(due)}.`;
      }
      return due
        ? `Next step: add results on or after ${fmtDay(due)}.`
        : "Next step: add results once customers have had time to respond.";
    case "waiting":
      if (campaign && campaign.outcomes) return "The results file is in. Read the result on the Results tab.";
      return due ? `Next step: add results. They were due on ${fmtDay(due)}.` : "Next step: add results.";
    case "measured":
      return campaign && campaign.measured_at
        ? `Measured on ${fmtDay(isoDay(campaign.measured_at))}. Read the result on the Results tab.`
        : "Measured. Read the result on the Results tab.";
    default:
      return "";
  }
}

/** The evidence label in words (Plan M §4.1): the Proof Pack's `claim`, never its technical label. */
export const EVIDENCE = Object.freeze({
  proven: Object.freeze({
    label: term("evidenceProven"),
    text: "The customers held back for comparison were chosen at random, so the difference was caused by the campaign.",
  }),
  stated_random: Object.freeze({
    label: term("evidenceEstimated"),
    text: "You said the comparison group was chosen at random. The files cannot confirm it, so the result is an estimate.",
  }),
  descriptive: Object.freeze({
    label: term("evidenceNotProven"),
    text: "The comparison group was not chosen at random, so the difference may have other causes.",
  }),
});

/** The evidence entry for a Proof Pack `claim`; "Not yet proven" for anything else. */
export const evidenceOf = (claim) => EVIDENCE[claim] || EVIDENCE.descriptive;
