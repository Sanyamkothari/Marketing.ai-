// The phase-module registry (PARALLEL_WORK_PROTOCOL.md §4).
//
// Phase 1's router is `app.js`: it owns the overview, the use-case screen and the three pages,
// and its routes do not change. A phase branch adds whole screens of its own - onboarding,
// generative - and needs somewhere to claim a URL without editing a line `app.js` already has.
// This is that somewhere.
//
// A module registers once, at import time, and claims hash routes by prefix:
//
//     import { registerModule } from "../router.js";   // from ui/modules/<phase>/index.js
//     registerModule({
//       name: "onboarding",
//       routes: ["clients", "sources", "mappings"],
//       render: async (app, parts) => { ... },   // `parts` is the hash, split on "/"
//     });
//
// `app.js` asks `resolveRoute()` first and falls through to its own routing when nothing claims
// the hash - so with no module registered, which is the state of this branch, the UI behaves
// exactly as it did before this file existed.

// The top bar's store (v1 seams, at the end of this file). Imported first, before the Phase 4b block's
// `boot.js`: ES modules evaluate their imports in source order, so a slot or access provider that
// `boot.js` registers finds `chrome.js` already evaluated. `chrome.js` imports only `dom.js`.
import { addNavSlot, refreshChrome, setAccess, setActiveNav as markActiveNav } from "../chrome.js";
// Screens ask this before drawing a control the person could not use (a Viewer's Setup is read-only).
export { canAccess } from "../chrome.js";

const registered = [];

/**
 * Add a module to the registry. `name` must be unique; `routes` are first hash segments it owns
 * (`#/clients/...` is claimed by `"clients"`); `render(app, parts)` draws into the app element.
 */
export function registerModule(module) {
  const { name, routes, render } = module || {};
  if (!name || typeof render !== "function" || !Array.isArray(routes) || routes.length === 0) {
    throw new Error("registerModule needs { name, routes: [...], render(app, parts) }");
  }
  if (registered.some((m) => m.name === name)) {
    throw new Error(`A module named "${name}" is already registered`);
  }
  const taken = routes.find((route) => registered.some((m) => m.routes.includes(route)));
  if (taken) throw new Error(`Route "${taken}" is already claimed by another module`);
  registered.push({ name, routes: [...routes], render });
}

/** Every registered module, in registration order. Read-only: the array is a copy. */
export function phaseModules() {
  return registered.map((m) => ({ name: m.name, routes: [...m.routes] }));
}

/**
 * The module that owns this hash, or `null` when none does - which is every hash until a phase
 * branch registers one, so `app.js` keeps its own routing unchanged.
 */
export function resolveRoute(parts) {
  if (!Array.isArray(parts) || parts.length === 0) return null;
  return registered.find((m) => m.routes.includes(parts[0])) || null;
}

// ===========================================================================
// Shared file (PARALLEL_WORK_PROTOCOL.md §4): three branches edit it at once.
// Add code only inside your own block, at its end. Never edit above your
// block, never reorder, never reformat the rest of the file.
// Importing your module's entry point is enough - it calls registerModule()
// itself, so nothing above this line has to learn its name.
// ===========================================================================

// ---- PHASE-2 (onboarding) — append only below this line ----
// Two seams a hash route cannot give a module (Plan A M35). Onboarding draws no screen of its own:
// it is a way to fill Step 1 of the Phase 1 Setup form ("Build from raw tables"), and it puts a
// client picker in the header every screen shares. So instead of a route it registers a *setup
// source* and a *header tool*, and the Phase 1 modules that own those places ask for them here -
// which keeps the one-way rule this file exists for: `ui/usecase.js` and `ui/dom.js` import this
// registry, never a phase module, and with nothing registered they render exactly as before.
//
// Registration can land after the first screen is painted - `index.html` loads a phase module after
// `app.js` - so every registration announces itself with `MODULES_CHANGED`, and `app.js` repaints
// the current route when it hears it.
//
// The header tool itself is kept by `ui/dom.js`, which draws the header: `dom.js` must not import
// this file (see `setHeaderTool`), so the edge runs from here to there.

import { MODULES_EVENT, headerToolHtml as drawnHeaderTool, setGlossary, setHeaderTool } from "../dom.js";

export const MODULES_CHANGED = MODULES_EVENT;

const extensions = { setupSource: null, headerTool: null };
let announcing = false;
let onlyRegistrations = true;

function announceChange(registration) {
  if (!registration) onlyRegistrations = false;
  if (announcing) return;
  announcing = true;
  const announceNow = (beforeLoad) => {
    const detail = { registration: onlyRegistrations, beforeLoad };
    announcing = false;
    onlyRegistrations = true;
    window.dispatchEvent(new window.CustomEvent(MODULES_CHANGED, { detail }));
  };
  // While the page is loading, the module scripts each register in a task of their own, so a
  // microtask would still give one repaint per module - and every repaint re-runs the route's
  // fetches. `load` fires after the last module script has run: wait for it and announce once.
  // `app.js` draws the first screen on `load` as well, so that screen already shows these changes:
  // `beforeLoad` tells it so (the top bar still repaints on the announcement).
  if (document.readyState !== "complete") {
    window.addEventListener("load", () => queueMicrotask(() => announceNow(true)), { once: true });
  } else {
    queueMicrotask(() => announceNow(false));
  }
}

/** One `MODULES_CHANGED` per task, however many changes it carried: a module that registers
 * a setup source and a header tool together is one change to the screen, not two repaints. */
export function announceModulesChanged() {
  announceChange(false);
}

/** The same, for a change that is only a registration. `app.js` does not redraw a route a module
 * has already drawn for one (a registration cannot change what that page fetched), so a late
 * registration does not re-run the page's requests. */
export function announceRegistration() {
  announceChange(true);
}

/**
 * A second way to fill Setup Step 1 (the first is uploading a prepared file). `source` is
 * `{ name, card(uc, mode, context), mount(container, options), context() }`; `ui/usecase.js`
 * documents what it calls each with. One per page: a second registration is a wiring mistake.
 */
export function registerSetupSource(source) {
  const { name, card, mount, context } = source || {};
  if (!name || typeof card !== "function" || typeof mount !== "function" || typeof context !== "function") {
    throw new Error("registerSetupSource needs { name, card(uc, mode, context), mount(container, options), context() }");
  }
  if (extensions.setupSource) throw new Error(`A setup source ("${extensions.setupSource.name}") is already registered`);
  extensions.setupSource = source;
  announceRegistration();
}

/** The registered setup source, or `null` - in which case Step 1 is the upload control alone. */
export function setupSource() {
  return extensions.setupSource;
}

/**
 * The top bar's context slot - the client picker - `{ name, html() }`. Since v1 the top bar
 * (`ui/chrome.js`) draws it at its right end; the page header's right side is the logo alone. `html()`
 * may return `""` on a route where the tool means nothing.
 */
export function registerHeaderTool(tool) {
  const { name, html } = tool || {};
  if (!name || typeof html !== "function") throw new Error("registerHeaderTool needs { name, html() }");
  if (extensions.headerTool) throw new Error(`A header tool ("${extensions.headerTool.name}") is already registered`);
  extensions.headerTool = tool;
  setHeaderTool(tool);
  announceRegistration();
}

/** The header tool's markup, or `""` when none is registered. */
export function headerToolHtml() {
  return drawnHeaderTool();
}
// ---- END PHASE-2 ----

// ---- PHASE-3A (generative) — append only below this line ----
// ---- END PHASE-3A ----

// ---- PHASE-4A (aws) — append only below this line ----
// ---- END PHASE-4A ----

// ---- PHASE-4B (production) — append only below this line ----
// Side effects only, and deliberately not `index.js`: boot.js must run before app.js's first render
// (the bearer token on the very first call) and must not import this file back (DEC-790). The screens
// register themselves from index.html's Phase 4b block once this file has finished evaluating.
import "./production/boot.js";
// ---- END PHASE-4B ----
// ---- PHASE-3B (uplift) — append only below this line ----
// The uplift module (`modules/uplift/index.js`, routes `uplift` and `campaign`) is loaded by its own
// `<script type="module">` in index.html's PHASE-3B block, not imported here: it imports this file
// for `registerModule`, and an import back from here would run it before `registered` exists.
// ---- END PHASE-3B ----
// ---- PLAN-E (pilot) — append only below this line ----
// The pilot module (`modules/pilot/index.js`, route `pilot`) is loaded by its own `<script>` in
// index.html's PLAN-E block, as the uplift module is, for the same reason: it imports this file.
// ---- END PLAN-E ----
// ---- PLAN-G (agents) — append only below this line ----
// A *setup mode* (Plan G M75): a second way through the use-case page's Setup view, offered as a tab
// beside "Manual setup" - today, the Data Quality Manager. `ui/usecase.js` asks for the modes that apply to a
// use case, draws the tab strip when there is at least one, and on that tab hands the mode two empty
// elements to mount into (`main`, left; `aside`, right, above Previous runs) and a `host` - the only
// door back into the Setup form's state:
//
//     host = { uc, mode, mayRun, approved({ upload, primaryKey, target, overrides }), manual() }
//
// `approved` fills the Setup form exactly as Manual setup would have been filled (the upload, the
// two columns, every override - the paths come from the API, never from the module) and Run is then
// the form's own. The Data Quality Manager module (`modules/datadoctor/index.js`) is loaded by its own `<script>` in
// index.html's PLAN-G block, as the uplift and pilot modules are, because it imports this file.

const setupModeList = [];

/**
 * Register a setup mode: `{ name, label, applies(uc), mount({ main, aside }, host) }`. `name` must be
 * unique; `label` is the tab's text; `applies(uc)` says whether the use case offers it. `manualNote()`, if given, is a
 * sentence shown above Manual setup while the mode is offered (or "" for none).
 */
export function registerSetupMode(mode) {
  const { name, label, applies, mount, manualNote } = mode || {};
  if (!name || !label || typeof applies !== "function" || typeof mount !== "function") {
    throw new Error("registerSetupMode needs { name, label, applies(uc), mount({ main, aside }, host) }");
  }
  if (setupModeList.some((m) => m.name === name)) throw new Error(`A setup mode named "${name}" is already registered`);
  setupModeList.push({ name, label, applies, mount, manualNote });
  announceRegistration();
}

/** The registered setup modes that apply to `uc`, in registration order; `[]` for none. */
export function setupModes(uc) {
  return setupModeList.filter((mode) => {
    try {
      return Boolean(mode.applies(uc));
    } catch {
      return false;
    }
  });
}

// Plan H M83: a *run panel* - a full-width section under a run's Results flow, for a step that needs
// more room than a flow block ("Measure the campaign": an upload and its result). `ui/usecase.js`
// draws `runPanelsHtml(uc, run)` below the flow blocks; the module owns the panel's markup, its
// events (delegated, so a repaint of the screen needs no re-binding) and its own in-place redraws.
const runPanelList = [];

/** Register a run panel: `{ name, applies(uc, run), html(uc, run) }`. `name` must be unique. */
export function registerRunPanel(panel) {
  const { name, applies, html } = panel || {};
  if (!name || typeof applies !== "function" || typeof html !== "function") {
    throw new Error("registerRunPanel needs { name, applies(uc, run), html(uc, run) }");
  }
  if (runPanelList.some((p) => p.name === name)) throw new Error(`A run panel named "${name}" is already registered`);
  runPanelList.push({ name, applies, html });
  announceRegistration();
}

/** The markup of every run panel that applies to this run, in registration order; `""` for none. */
export function runPanelsHtml(uc, run) {
  return runPanelList
    .map((panel) => {
      try {
        return panel.applies(uc, run) ? panel.html(uc, run) || "" : "";
      } catch {
        return "";
      }
    })
    .join("");
}

// Plan H M82 (same workstream and block as Plan G, PARALLEL_WORK_PROTOCOL.md §4): links under a run's
// results to the screens that used to be top-level menu items - Model health, the Schedule, the
// report - so they are found where the use case is, not in the bar. `ui/usecase.js` draws
// `resultLinksHtml(uc, run)` under the flow blocks; with nothing registered it draws nothing.

import { esc as escHtml } from "../dom.js";

const resultLinkList = [];

/**
 * Register a link under a run's results: `{ name, applies(uc, run), link(uc, run) }`, where `link`
 * returns `{ label, href }`. `name` must be unique; links are drawn in registration order.
 * Plan M M180 (DEC-1610): `link` may also return `technical: true` for a link to a technical page (a model
 * report, model health); it is then marked `data-technical`, so "Show technical details" off hides it.
 */
export function registerResultLink(entry) {
  const { name, applies, link } = entry || {};
  if (!name || typeof applies !== "function" || typeof link !== "function") {
    throw new Error("registerResultLink needs { name, applies(uc, run), link(uc, run) }");
  }
  if (resultLinkList.some((e) => e.name === name)) throw new Error(`A result link named "${name}" is already registered`);
  resultLinkList.push({ name, applies, link });
  announceRegistration();
}

/** The links that apply to this run, as one quiet row (`nav.uc-links`); `""` for none. */
export function resultLinksHtml(uc, run) {
  const links = resultLinkList
    .map((entry) => {
      try {
        return entry.applies(uc, run) ? entry.link(uc, run) : null;
      } catch {
        return null;
      }
    })
    .filter((l) => l && l.label && l.href)
    .map(
      (l) =>
        `<a class="uc-link" href="${escHtml(l.href)}"${l.technical ? " data-technical" : ""}>${escHtml(
          l.label,
        )}<span aria-hidden="true"> ›</span></a>`,
    );
  return links.length ? `<nav class="uc-links" aria-label="More for this goal">${links.join("")}</nav>` : "";
}

// Plan H M80 (shares this block): the Connections module (`modules/connections/index.js`, route
// `connections`) is loaded by its own `<script>` in index.html's PLAN-G block, as the agent module is,
// because it imports this file for `registerModule` and `registerNavSlot`.

// UI audit §8.4 item 10: an *upload source* - another way to get the ordinary upload Manual setup's
// Step 1 takes (today, "Pick from a connection"). Unlike the setup source above, whose result is a
// built dataset, an upload source ends in exactly what `POST /uploads` answers, so Step 2 on is the
// file upload's own. `ui/usecase.js` hands each source two places to draw, after every paint:
//
//     entry(container, { uc, mode, disabled, open() })       // beside the file control: the offer
//     panel(container, { uc, mode, onUpload(upload, label), onCancel() })   // in its place, once open
//
// `open()` asks the form to swap the file control for the source's panel; `onUpload` fills Step 1 with
// the upload (`{ upload_id, profile }`) and closes it, `onCancel` closes it. Several sources are drawn
// in registration order.
const uploadSourceList = [];

/** Register an upload source: `{ name, entry(container, ctx), panel(container, ctx) }`; `name` is unique. */
export function registerUploadSource(source) {
  const { name, entry, panel } = source || {};
  if (!name || typeof entry !== "function" || typeof panel !== "function") {
    throw new Error("registerUploadSource needs { name, entry(container, ctx), panel(container, ctx) }");
  }
  if (uploadSourceList.some((s) => s.name === name)) throw new Error(`An upload source named "${name}" is already registered`);
  uploadSourceList.push({ name, entry, panel });
  announceRegistration();
}

/** Every registered upload source, in registration order; `[]` for none (Step 1 is the file control). */
export function uploadSources() {
  return uploadSourceList.slice();
}

// Plan I (DEC-1255, same workstream and block as Plan G): a *page panel* - a section a module adds to a
// run's Data, Model or Output page (today, "Ask your data" on the Data page). `app.js` asks for
// `pagePanelsHtml(kind, uc, run)` when it draws the page and `pages.js` puts it at the end of the page's
// cards; the module owns the panel's markup, its events (delegated, so a repaint needs no re-binding)
// and its own in-place redraws. With nothing registered the page is drawn exactly as before.
const pagePanelList = [];

/** Register a page panel: `{ name, applies(kind, uc, run), html(kind, uc, run) }`. `name` must be unique. */
export function registerPagePanel(panel) {
  const { name, applies, html } = panel || {};
  if (!name || typeof applies !== "function" || typeof html !== "function") {
    throw new Error("registerPagePanel needs { name, applies(kind, uc, run), html(kind, uc, run) }");
  }
  if (pagePanelList.some((p) => p.name === name)) throw new Error(`A page panel named "${name}" is already registered`);
  pagePanelList.push({ name, applies, html });
  announceRegistration();
}

/** The markup of every page panel that applies to this page of this run, in registration order; `""` for none. */
export function pagePanelsHtml(kind, uc, run) {
  return pagePanelList
    .map((panel) => {
      try {
        return panel.applies(kind, uc, run) ? panel.html(kind, uc, run) || "" : "";
      } catch {
        return "";
      }
    })
    .join("");
}
// ---- END PLAN-G ----

// ---- V1-UI (foundation seams, docs/ui/FOUNDATION.md) ----
// How a module fills the top bar and the shared screens without editing them. `registerNavSlot`,
// `registerAccess` and `registerGlossary` only forward to `chrome.js` / `dom.js`, which are evaluated
// before `production/boot.js` (see the import at the top), so they are safe to call from boot.
// `registerRunAction` keeps its list here: call it from a module's entry point, as `registerModule`.

/**
 * Fill a top-bar slot: `name` is "models", "admin", "demo", "help", "user" or "badge:approvals"
 * (see `chrome.js`); `slot` is `{ html(), bind?(bar), order? }`. Several registrations under one name are
 * drawn in registration order, or by `order` (a number, lowest first) when they carry one - the Help
 * menu uses it to keep its entries in the order Plan M gives them (M173). The bar redraws on every
 * route change and `MODULES_CHANGED`; call `refreshTopBar()` when only the slot's own state changed.
 */
export function registerNavSlot(name, slot) {
  const { html, bind, order } = slot || {};
  if (!name || typeof html !== "function" || (bind !== undefined && typeof bind !== "function")) {
    throw new Error("registerNavSlot needs (name, { html(), bind?(bar), order? })");
  }
  addNavSlot(name, { html, bind, order });
}

/**
 * Who may see what in the top bar: `{ can(method, path), status?() }` - `can` as the production
 * session's, `status()` returning "signed-out" to draw the wordmark and the user slot only. With no
 * provider every item is drawn (a deployment without sign-in).
 */
export function registerAccess(provider) {
  if (!provider || typeof provider.can !== "function") throw new Error("registerAccess needs { can(method, path) }");
  setAccess(provider);
}

/**
 * The plain-language catalogue (`GET /pilot/help`): `{ code, term, metric, setting }` as lookup
 * functions or maps, or the catalogue itself. `errorBox` then leads with a code's title, and screens
 * read `glossaryCode` / `glossaryTerm` / `glossaryMetric` / `glossarySetting` from `dom.js`.
 */
export function registerGlossary(glossary) {
  if (!glossary || typeof glossary !== "object") {
    throw new Error("registerGlossary needs { code, term, metric, setting }");
  }
  setGlossary(glossary);
}

const runActions = [];

/**
 * An action offered on a run's results (a button in the Output page's header, or a flow block):
 * `{ name, applies(uc, run), html(uc, run) }`. `name` must be unique.
 */
export function registerRunAction(action) {
  const { name, applies, html } = action || {};
  if (!name || typeof applies !== "function" || typeof html !== "function") {
    throw new Error("registerRunAction needs { name, applies(uc, run), html(uc, run) }");
  }
  if (runActions.some((a) => a.name === name)) throw new Error(`A run action named "${name}" is already registered`);
  runActions.push({ name, applies, html });
  announceRegistration();
}

/** The markup of every run action that applies to this run, in registration order; `""` for none. */
export function runActionsHtml(uc, run) {
  return runActions
    .map((action) => {
      try {
        return action.applies(uc, run) ? action.html(uc, run) || "" : "";
      } catch {
        return "";
      }
    })
    .join("");
}

/** Mark a top-bar goal active for the current route only ("campaigns" on a scoring run's Output). */
export function setActiveNav(id) {
  markActiveNav(id);
}

/** Redraw the top bar now that a slot's own state changed (a count, the signed-in user). */
export function refreshTopBar() {
  refreshChrome();
}
// ---- END V1-UI ----

// ---- PLAN-J (product) — append only below this line ----
// M94 (DEC-1304 (k)): a *results list* - a list the Results page draws beside its runs (today, the
// campaigns of `ui/modules/decide/`). `load()` fetches what the list shows and `html(data)` draws it;
// the Results page awaits every registered list, draws a failed or empty one as nothing, and with
// nothing registered looks exactly as before.
const resultsListEntries = [];

/** Register a results list: `{ name, load(), html(data) }`. `name` must be unique. */
export function registerResultsList(entry) {
  const { name, load, html } = entry || {};
  if (!name || typeof load !== "function" || typeof html !== "function") {
    throw new Error("registerResultsList needs { name, load(), html(data) }");
  }
  if (resultsListEntries.some((e) => e.name === name)) throw new Error(`A results list named "${name}" is already registered`);
  resultsListEntries.push({ name, load, html });
  announceRegistration();
}

/** The markup of every registered results list, loaded now, in registration order; `[]` for none. */
export async function resultsListsHtml() {
  return Promise.all(
    resultsListEntries.map(async (entry) => {
      try {
        return entry.html(await entry.load()) || "";
      } catch {
        return "";
      }
    }),
  );
}
// ---- END PLAN-J ----
// ---- PLAN-L (data doctor) — append only below this line ----
// Plan L M150 (DEC-1505): how the Setup form says what Data Quality Manager's intake did to a file, without importing
// a phase module. `ui/modules/intake/index.js` registers `{ accept, html(intake, options), bind(root, handlers) }`;
// with nothing registered the form draws no notes and its file control accepts CSV and Parquet, as before.
let uploadNotesProvider = null;

/** Register the upload notes: `{ accept, html(intake, { undo, busy }), bind(root, { onAsIs, onSheet }) }`. */
export function registerUploadNotes(provider) {
  const { accept, html, bind } = provider || {};
  if (typeof accept !== "string" || typeof html !== "function" || typeof bind !== "function") {
    throw new Error("registerUploadNotes needs { accept, html(intake, options), bind(root, handlers) }");
  }
  uploadNotesProvider = { accept, html, bind };
  announceRegistration();
}

/** The file types an upload control accepts. */
export const tableFileTypes = () => (uploadNotesProvider ? uploadNotesProvider.accept : ".csv,.parquet");

/** The notes for one upload's `intake`, or "" with no provider. */
export const uploadNotesHtml = (intake, options = {}) =>
  uploadNotesProvider ? uploadNotesProvider.html(intake, options) : "";

/** Wire the notes' buttons; nothing without a provider. */
export function bindUploadNotes(root, handlers = {}) {
  if (uploadNotesProvider) uploadNotesProvider.bind(root, handlers);
}
// ---- END PLAN-L ----
// ---- PLAN-K (agents that check) — append only below this line ----
// ---- END PLAN-K ----
// ---- PLAN-M (simple UI) — append only below this line ----
// ---- END PLAN-M ----
// ---- PLAN-O (Data Quality Manager) — append only below this line ----
// ---- END PLAN-O ----
