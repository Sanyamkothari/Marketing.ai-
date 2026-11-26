/* The new shell (Plan M §3, M174, DEC-1604): drawn by `chrome.js` in place of today's top bar when the
   deployment's `ui_layout` is "campaigns" (`ui/layout.js`). Today's bar is untouched in "classic".

     [Minfy | Campaign Manager.ai] [Menu]   Overview  Acquisition  Growth  Retain   [sample data] [profile]
     ┌──────────────┐
     │ Campaigns    │
     │ Data         │   (the page, in #app)
     │ Configurations│
     │ ──────────── │
     │ Help         │
     └──────────────┘

   - The top menu (`TOP_PLACES`) is the Overview and the life-cycle pages (`modules/lifecycle`): Acquisition,
     Growth and Retain. A place with no `href` would be drawn as a disabled "Coming soon" item.
   - The left sidebar is the v1 flow's places of `layout.js` MENU_PLACES but the Overview (Campaigns, Data,
     Configurations), then Help (the tour, the glossary, "Send feedback", "What's new"). Reports and the
     approvals bell stay out of the menu as before; their pages work and Configurations, More tools lists them.
     What a role may DO is still decided by each page and the API. The place marked is the route's `home` in
     layout.js's table, with `aria-current="page"`.
   - The wordmark and the Minfy logo open the Overview (`#/overview`), where "#/" would redirect.
   - Top right: the sample-data chip (slot "demo") and the profile (slot "user": the person's name with their
     role, "Campaign Manager", under it). The wordmark and the Minfy logo stay.
   - Below 900 px the sidebar folds behind a Menu button (the bar's own `data-tb-menu` toggle, so Escape and
     a route change close it as they close the classic panel).
   - Signed out, the shell is the wordmark, the user slot and the logo, as the classic bar is.

   Like `chrome.js`, this file imports only leaf modules (`dom.js`, `layout.js`); it is markup and styles,
   and `chrome.js` keeps all of the behaviour. */

import { LOGO, esc } from "./dom.js";
// <M182>
// Plan M M182 (DEC-1612): the wordmark and the logo are the deployment's brand (`brand.js`); today's by default.
import { brandLogoAlt, brandLogoHtml, brandNameHtml } from "./brand.js";
// </M182>
import { MENU_PLACES, PLACES, homeFor } from "./layout.js";

export const SIDEBAR_ID = "sh-side";
export const HELP_ID = "sh-help";
export const STYLE_ID = "sh-styles";

const svg = (body) =>
  `<svg class="sh-ico" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;

const ICONS = {
  overview: svg('<path d="M3 11l9-7 9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>'),
  campaigns: svg('<path d="M3 10v4h3l7 4V6L6 10H3z"/><path d="M16 9a4 4 0 0 1 0 6"/><path d="M19 6a8 8 0 0 1 0 12"/>'),
  data: svg('<ellipse cx="12" cy="5.5" rx="7" ry="2.5"/><path d="M5 5.5v13c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5v-13"/><path d="M5 12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5"/>'),
  help: svg('<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .9-1 1.7"/><path d="M12 17h.01"/>'),
  reports: svg('<path d="M4 20V10"/><path d="M10 20V4"/><path d="M16 20v-7"/><path d="M22 20H2"/>'),
  settings: svg(
    '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  ),
};

/**
 * The top menu: the Overview, then the life-cycle places (Acquisition, Growth, Retention). A place with no
 * `href` is not built yet: it is drawn as a disabled item marked "Coming soon" and goes nowhere. To link one,
 * give it an `href` (and a route), and it becomes an ordinary link with no other change.
 */
export const TOP_PLACES = Object.freeze([
  { id: "overview", label: "Overview", href: "#/overview" },
  { id: "acquisition", label: "Acquisition", href: "#/acquisition" },
  { id: "growth", label: "Growth", href: "#/growth" },
  { id: "retain", label: "Retain", href: "#/retain" },
]);

/** The top menu's markup, the route's own place marked. */
export function topNavHtml(here) {
  const items = TOP_PLACES.map((place) => {
    if (!place.href) {
      return `<li><span class="sh-top-item soon" role="link" aria-disabled="true" data-place="${esc(
        place.id,
      )}" title="Coming soon">${esc(place.label)}</span></li>`;
    }
    const on = place.id === here;
    return `<li><a class="sh-top-item${on ? " on" : ""}" href="${esc(place.href)}" data-place="${esc(place.id)}"${
      on ? ` aria-current="page"` : ""
    }>${esc(place.label)}</a></li>`;
  }).join("");
  return `<nav class="sh-top" aria-label="Life cycle"><ul>${items}</ul></nav>`;
}

/**
 * The Admin section: the admin-only links of the bar's "admin" slot (Users, Audit log, Privacy, Export feedback; the
 * user bar draws them only for whoever may open the user list), under its own heading. The slot's other entries
 * (the classic bar's "AI service", shown to anyone who may connect one) stay out: Configurations has AI service.
 * Nothing at all for a person who may not open the user list.
 */
const ADMIN_LINK = /<a\s[^>]*href="(?:#\/admin\/|#\/privacy\/|[^"]*\/pilot\/feedback\/export)[^"]*"[^>]*>[\s\S]*?<\/a>/g;

export function adminHtml(entries) {
  const links = String(entries || "").match(ADMIN_LINK) || [];
  if (!links.some((link) => link.includes('href="#/admin/users"'))) return "";
  return `<div class="sh-admin" data-sh-admin><p class="sh-group-h">Admin</p>${links.join("")}</div>`;
}

/** The sidebar: Campaigns, Data and Configurations (the v1 places but the Overview), the route's own marked; Admin (admins only); Help last. */
export function sidebarHtml(here, help = "", admin = "") {
  const items = MENU_PLACES.filter((place) => !TOP_PLACES.some((top) => top.id === place.id))
    .map((place) => {
      const on = place.id === here;
      return `<li><a class="sh-item${on ? " on" : ""}" href="${esc(place.href)}" data-place="${esc(place.id)}" title="${esc(place.label)}"${
        on ? ` aria-current="page"` : ""
      }>${ICONS[place.id] || ""}<span>${esc(place.label)}</span></a></li>`;
    })
    .join("");
  return `<nav class="sh-side" id="${SIDEBAR_ID}" aria-label="Main"><ul>${items}${admin ? `<li>${admin}</li>` : ""}${
    help ? `<li>${help}</li>` : ""
  }</ul></nav>`;
}

/** Help: the registered "help" entries in a menu, as the sidebar's last item; nothing when no module registered any. */
export function helpHtml(entries, open) {
  if (!String(entries || "").trim()) return "";
  return `<div class="menu sh-help"><button type="button" class="sh-item sh-help-btn" data-menu="${HELP_ID}" aria-expanded="${open}" aria-controls="${HELP_ID}" aria-label="Help" title="Help">${ICONS.help}<span>Help</span></button><div class="menu-pop" id="${HELP_ID}"${
    open ? "" : " hidden"
  }>${entries}</div></div>`;
}

/**
 * The shell's bar, as one element (chrome.js swaps its `.tb-row` for it). `ctx` is what the bar knows:
 * `{ hash, status, slot(name), context, menu, panel }` - the route, the session state ("signed-out" draws
 * no places), a slot's markup, the header tool's markup, the open menu's id and whether the folded sidebar
 * is open.
 */
export function shellBarHtml(ctx) {
  // The wordmark and the logo open the Overview itself, not "#/" (which redirects there): one step, no redirect.
  const home = esc(PLACES[0].href);
  const signedOut = ctx.status === "signed-out";
  const here = homeFor(ctx.hash);
  const user = ctx.slot("user");
  if (signedOut) {
    return `<div class="tb-row sh-row"><a class="wordmark" href="${home}">${brandNameHtml()}</a><div class="tb-context"></div>${
      user ? `<div class="sh-utils">${user}</div>` : ""
    }<a class="tb-logo" href="${home}" aria-label="${esc(brandLogoAlt())}, home">${brandLogoHtml(LOGO)}</a></div>`;
  }
  const menuBtn = `<button type="button" class="btn secondary sm sh-menu-btn" data-tb-menu aria-expanded="${Boolean(
    ctx.panel,
  )}" aria-controls="${SIDEBAR_ID}">Menu</button>`;
  const help = helpHtml(ctx.slot("help"), ctx.menu === HELP_ID);
  const utils = `${ctx.slot("demo")}${user}`;
  return `<div class="tb-row sh-row"><a class="wordmark" href="${home}">${brandNameHtml()}</a>${menuBtn}${topNavHtml(
    here,
  )}${sidebarHtml(here, help, ctx.status === "signed-in" ? adminHtml(ctx.slot("admin")) : "")}<div class="tb-context">${ctx.context || ""}</div><div class="sh-utils">${utils}</div><a class="tb-logo" href="${home}" aria-label="${esc(brandLogoAlt())}, home">${brandLogoHtml(LOGO)}</a></div>`;
}

// Tokens only (index.html's :root), so both themes apply. The sidebar sits under the sticky bar, fixed to
// the left; #app makes room for it. Below 900 px it is a panel the Menu button opens.
export const SHELL_CSS = `
.topbar.sh-on .sh-row{max-width:none;padding:0 16px 0 20px}
.sh-utils{display:flex;align-items:center;gap:6px}
.sh-icon{position:relative;display:inline-grid;place-items:center;width:36px;height:36px;padding:0;border:0;border-radius:8px;background:none;color:var(--ink2);font:inherit;font-size:15px;font-weight:600;cursor:pointer}
.sh-icon:hover,.sh-icon.on{background:var(--soft);color:var(--ink)}
.sh-icon.on{box-shadow:inset 0 -2px 0 var(--brand-blue)}
.sh-help{position:relative}
.sh-help .menu-pop a:focus-visible,.sh-help .menu-pop button:focus-visible{outline:2px solid var(--brand-blue);outline-offset:-2px}
.sh-menu-btn{display:none}
.sh-side{position:fixed;top:57px;left:0;bottom:0;z-index:40;width:216px;padding:16px 12px;overflow-y:auto;background:var(--surface);border-right:1px solid var(--line)}
.sh-side>ul{display:flex;flex-direction:column;gap:4px;margin:0;padding:0;list-style:none}
.sh-item{display:flex;align-items:center;gap:12px;height:40px;padding:0 12px;border-radius:8px;color:var(--ink2);font-size:14px;font-weight:500}
.sh-item:hover{background:var(--soft);color:var(--ink)}
.sh-item.on{background:var(--p-t);color:var(--brand-blue);font-weight:600;box-shadow:inset 3px 0 0 var(--brand-blue)}
.sh-item:focus-visible,.sh-icon:focus-visible{outline:2px solid var(--brand-blue);outline-offset:-2px}
.sh-ico{flex:none}
.sh-top>ul{display:flex;align-items:center;gap:4px;margin:0;padding:0;list-style:none}
.sh-top-item{display:inline-flex;align-items:center;height:40px;padding:0 12px;color:var(--ink);font-size:14px;font-weight:600}
.sh-top-item.on{color:var(--brand-blue)}
.sh-top-item.soon{color:var(--muted);cursor:default}
.sh-help-btn{width:100%;border:0;background:none;font:inherit;cursor:pointer;text-align:left}
.sh-group-h{margin:16px 12px 6px;font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.sh-admin{display:flex;flex-direction:column;gap:2px}
.sh-admin>a{display:flex;align-items:center;height:36px;padding:0 12px;border-radius:8px;color:var(--ink2);font-size:14px;font-weight:500}
.sh-admin>a:hover{background:var(--soft);color:var(--ink)}
.topbar.sh-side-on~#app{margin-left:216px;padding:0 24px}
@media (max-width:900px){
  .sh-menu-btn{display:inline-flex}
  .sh-side{display:none}
  .topbar.open .sh-side{display:block;top:57px;right:0;bottom:auto;width:auto;max-height:calc(100vh - 57px);border-right:0;border-bottom:1px solid var(--line);box-shadow:0 12px 24px rgba(17,24,39,.12)}
  .topbar.sh-side-on~#app{margin-left:0;padding:0}
}
@media (max-width:600px){
  .topbar.sh-on .sh-row{padding:0 12px;gap:6px}
  .topbar.sh-on .tb-logo{margin-left:0}
  .topbar.sh-on .tb-logo .logo{width:72px;height:20px}
  .sh-utils{gap:2px}
}
`;

/** Put the shell's styles in the page once. Only called in the campaigns layout. */
export function injectShellStyles(doc = document) {
  if (!doc || doc.getElementById(STYLE_ID)) return;
  const style = doc.createElement("style");
  style.id = STYLE_ID;
  style.textContent = SHELL_CSS;
  (doc.head || doc.documentElement).appendChild(style);
}
