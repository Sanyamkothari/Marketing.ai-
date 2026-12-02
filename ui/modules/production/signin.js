// The sign-in screen and the "change your own password" screen (Phase 4b M46).
//
// Sign-in is shown when the API says a sign-in is needed: `GET /auth/me` - or any other call - answers
// `401 AUTH_REQUIRED` with `auth_mode=local` (DEC-791), and the browser is sent to
// `#/signin/<where it was>`. After `POST /auth/login` succeeds the token is kept for the tab
// (`session.js`) and the browser goes back to where it was. A wrong password, an unknown username
// and a disabled account all read the same server sentence (DEC-720); this screen adds nothing that
// could tell them apart.
//
// Neither password is ever put in screen state, a URL or a re-render: each is read from its input
// only when the form is submitted, and a failed attempt clears the password field. Only the
// username survives a failed attempt, so a person does not have to retype it.
//
// First run: while nobody has an account (`GET /auth/setup` answers `needed`), the screen is "Set up your
// organisation" instead - the organisation's name and its first Admin, sent once to `POST /auth/setup`,
// which signs that person in. The server allows it only from the server's own machine and never on prod;
// anywhere else the screen says so and names the shell command that makes the first Admin.
//
// With `auth_mode=off` there is nothing to sign in to (`POST /auth/login` answers `409 AUTH_OFF`),
// so the screen says so instead of offering a form that cannot work.

import { errorBox, esc, pageHead, techDetails } from "../../dom.js";
import { getDemoLogin, getSetup, postAccountRequest, postLogin, postPassword, postSetup } from "./api.js";
import { adoptSignIn, currentMe, ensureMe, forgetSignIn, sessionStatus, SIGNIN_ROUTE } from "./session.js";
import { mainRole } from "./userbar.js";

const state = { username: "", error: null, busy: false, notice: null };
/** `GET /auth/setup`'s answer, read each time the sign-in screen opens; null when it could not be read. */
let setup = null;
const setupForm = { organisation: "", username: "", display: "", error: null, mismatch: false, busy: false };
/** "Request an account": `open` swaps the sign-in form for the request form; `sent` is the server's sentence. */
const asking = { open: false, username: "", display: "", error: null, mismatch: false, busy: false, sent: null };
/** The local demo's other accounts (`GET /auth/demo-login`'s `roles`), offered as "Sign in as …" buttons. */
let demoRoles = [];

/** A demo link `#/signin/as-admin` names the demo account the form is filled with; null for any other route. */
export function demoRoleFrom(parts) {
  const raw = parts && parts[0] === SIGNIN_ROUTE ? String(parts[1] || "") : "";
  return /^as-[a-z]+$/.test(raw) ? raw.slice(3) : null;
}
const account = { error: null, mismatch: false, busy: false };

/** The minimum length `POST /users/{id}/password` accepts (the same 12 the Users screen asks for). */
export const MIN_PASSWORD = 12;

/** A screen of its own, centred: the header (breadcrumb-free, logo on the right), then one 440px column. */
const centred = (head, body = "") =>
  `<main class="screen">${pageHead("")}<div class="pb-center">${head}${body}</div></main>`;

/** Where to go after signing in: the route the browser was sent away from, or the overview. */
export function nextRoute(parts) {
  if (demoRoleFrom(parts)) return "#/";
  const raw = parts && parts[0] === SIGNIN_ROUTE && parts[1] ? parts.slice(1).join("/") : "";
  let decoded = "";
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    decoded = "";
  }
  // Only ever a hash inside this UI: a crafted link cannot send a fresh sign-in anywhere else.
  if (!decoded || decoded.startsWith(SIGNIN_ROUTE) || /^[a-z]+:|^\/\//i.test(decoded)) return "#/";
  return `#/${decoded.replace(/^#?\/?/, "")}`;
}

/** Leave a message for the sign-in screen to show once (e.g. "Your password was changed"). */
export function noticeForSignIn(text) {
  state.notice = text;
}

/** The sign-in-off answer, shared by the sign-in and the password screens. */
const offBody = (lead) =>
  `<section class="card notice-card" role="status"><h3>Sign-in is turned off</h3><p>${esc(
    lead,
  )}</p><div class="notice-actions"><a class="btn primary" href="#/">Go to Home</a></div><div class="card-body">${techDetails(
    [["Turn sign-in on", "MARKETING_AI_AUTH_MODE=local"]],
    "For administrators",
  )}</div></section>`;

export function signInHtml(parts) {
  const status = sessionStatus();
  const me = currentMe();
  if (status === "off") {
    return centred(
      `<h1 class="h1">Sign in</h1>`,
      offBody("Sign-in is turned off on this installation. You can use everything without an account."),
    );
  }
  if (status === "signed-in" && me) {
    const who = me.principal.display_name || me.principal.username;
    const role = mainRole(me.principal.roles);
    return centred(
      `<h1 class="h1">You are signed in</h1><p class="desc">As <b>${esc(who)}</b>${role ? ` (${esc(role)})` : ""}.</p>`,
      `<div class="btn-row next"><a class="btn primary" href="${esc(nextRoute(parts))}">Continue</a></div>`,
    );
  }
  if (setup && setup.needed) return setupHtml();
  if (asking.open) return requestHtml();
  const missing = state.error && state.error.code === "MISSING";
  const refused = state.error && !missing;
  const org = setup && setup.organisation;
  const asRole = demoRoleFrom(parts);
  const adminLink = asRole
    ? ` <a class="pb-link" href="#/signin">Login as user</a>`
    : demoRoles.includes("admin")
      ? ` <a class="pb-link" href="#/signin/as-admin">Login as admin</a>`
      : "";
  return centred(
    `<h1 class="h1">${asRole ? `Sign in as ${esc(asRole)}` : "Sign in"}</h1><p class="desc">${
      org ? `Sign in to <b>${esc(org)}</b> to` : "Sign in to"
    } see results and to do what your role allows. Ask an Admin if you need an account or a new password.</p>`,
    `<section class="card pb-signin"><div class="card-body">
    ${state.notice ? `<p class="field-ok" role="status">${esc(state.notice)}</p>` : ""}
    <form id="pb-signin" class="pb-form" novalidate>
      <label class="pb-field"><span class="sub">Username</span><span class="control"><input id="pb-username" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" required value="${esc(
        state.username,
      )}"${missing ? ` aria-describedby="pb-signin-err"` : ""}></span></label>
      <label class="pb-field"><span class="sub">Password</span><span class="control"><input id="pb-password" name="password" type="password" autocomplete="current-password" required${
        state.error ? ` aria-describedby="pb-signin-err" aria-invalid="true"` : ""
      }></span></label>
      ${missing ? `<p class="field-err" id="pb-signin-err" role="alert">${esc(state.error.message)}</p>` : ""}
      ${refused ? `<div id="pb-signin-err">${errorBox(state.error)}</div>` : ""}
      <div class="actions"><button type="submit" class="btn primary run" id="pb-signin-submit"${state.busy ? " disabled" : ""}>${
        state.busy ? "Signing in…" : "Sign in"
      }</button></div>
    </form>
    <p class="pb-alt"><a class="pb-link" href="#/signin" id="pb-request-open">Create new account</a>${adminLink}</p>
  </div></section>`,
  );
}

/** "Request an account": the person picks a username and password; an Admin lets them in from Users. */
function requestHtml() {
  const a = asking;
  const back = `<p class="pb-alt"><button type="button" class="btn quiet sm" id="pb-request-close">Back to sign in</button></p>`;
  if (a.sent) {
    return centred(
      `<h1 class="h1">Request sent</h1>`,
      `<section class="card notice-card" role="status"><p>${esc(a.sent)}</p>${back}</section>`,
    );
  }
  const org = setup && setup.organisation;
  return centred(
    `<h1 class="h1">Create new account</h1><p class="desc">Choose a username and password${
      org ? ` for <b>${esc(org)}</b>` : ""
    }. An Admin decides what you may do and lets you in; until then you cannot sign in.</p>`,
    `<section class="card pb-signin"><div class="card-body">
    <form id="pb-request" class="pb-form" novalidate>
      <label class="pb-field"><span class="sub">Your name</span><span class="control"><input id="pb-req-display" maxlength="120" autocomplete="name" value="${esc(
        a.display,
      )}"></span></label>
      <label class="pb-field"><span class="sub">Username</span><span class="control"><input id="pb-req-username" required autocomplete="username" autocapitalize="none" spellcheck="false" value="${esc(
        a.username,
      )}"></span></label>
      <label class="pb-field"><span class="sub">Password</span><span class="control"><input id="pb-req-password" type="password" autocomplete="new-password" minlength="${MIN_PASSWORD}" required></span><span class="field-help">At least ${MIN_PASSWORD} characters</span></label>
      <label class="pb-field"><span class="sub">Password, again</span><span class="control"><input id="pb-req-again" type="password" autocomplete="new-password" required${
        a.mismatch ? ` aria-invalid="true" aria-describedby="pb-req-again-err"` : ""
      }></span>${a.mismatch ? `<span class="field-err" id="pb-req-again-err" role="alert">The two passwords are not the same.</span>` : ""}</label>
      ${a.error ? errorBox(a.error, { title: a.error.message || null }) : ""}
      <div class="actions"><button type="submit" class="btn primary run" id="pb-request-submit"${a.busy ? " disabled" : ""}>${
        a.busy ? "Sending…" : "Send request"
      }</button></div>
    </form>
    ${back}
  </div></section>`,
  );
}

function bindRequest(root, repaint) {
  root.querySelector("#pb-request-open")?.addEventListener("click", (event) => {
    event.preventDefault();
    Object.assign(asking, { open: true, error: null, mismatch: false, sent: null });
    repaint();
  });
  root.querySelector("#pb-request-close")?.addEventListener("click", () => {
    Object.assign(asking, { open: false, error: null, mismatch: false, sent: null });
    repaint();
  });
  const form = root.querySelector("#pb-request");
  if (!form) return;
  form.querySelector(asking.username ? "#pb-req-password" : "#pb-req-display")?.focus();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const a = asking;
    a.username = form.querySelector("#pb-req-username").value.trim();
    a.display = form.querySelector("#pb-req-display").value.trim();
    const password = form.querySelector("#pb-req-password").value;
    a.mismatch = password !== form.querySelector("#pb-req-again").value;
    a.error = !a.username || !password ? { code: "MISSING", message: "Choose a username and a password." } : null;
    if (a.error || a.mismatch) {
      repaint();
      return;
    }
    a.busy = true;
    repaint();
    const payload = { username: a.username, password };
    if (a.display) payload.display_name = a.display;
    try {
      const answer = await postAccountRequest(payload);
      Object.assign(asking, { busy: false, sent: answer.message, username: "", display: "" });
    } catch (error) {
      a.busy = false;
      a.error = error;
    }
    repaint();
  });
}

/**
 * A local demo fills the form in: the server answers `GET /auth/demo-login` only when sign-in is on, the
 * deployment is not prod, the browser is on the same machine and `data/demo-login.json` exists; anywhere else
 * it answers 404 and the form stays empty. Nothing is filled over what a person has already typed, and the
 * password goes only into the password field (never into screen state, a URL or a re-render).
 */
async function fillDemoLogin(form, role = null) {
  let demo = null;
  try {
    demo = await getDemoLogin(role);
  } catch {
    return;
  }
  if (!demo || !demo.username || !demo.password || !form.isConnected) return;
  const user = form.querySelector("#pb-username");
  const pass = form.querySelector("#pb-password");
  if (!user || !pass || pass.value) return;
  if (!user.value) user.value = demo.username;
  if (user.value.trim().toLowerCase() !== String(demo.username).toLowerCase()) return;
  pass.value = demo.password;
  const submit = form.querySelector("#pb-signin-submit");
  if (submit) submit.focus();
}

/** First run: the organisation's name and its first Admin, or why that cannot be done from this browser. */
function setupHtml() {
  const head = `<h1 class="h1">Set up your organisation</h1><p class="desc">Nobody has an account here yet. Name your organisation and create its first Admin: you. You then add your team from Users, and everyone signs in to the same organisation.</p>`;
  if (!setup.available) {
    return centred(
      head,
      `<section class="card notice-card" role="status"><h3>Set up from the server</h3><p>${esc(
        setup.reason || "Setup is not available from this browser.",
      )}</p></section>`,
    );
  }
  const f = setupForm;
  return centred(
    head,
    `<section class="card pb-signin pb-setup"><div class="card-body">
    <form id="pb-setup" class="pb-form" novalidate>
      <p class="pb-step">Your organisation</p>
      <label class="pb-field"><span class="sub">Organisation name</span><span class="control"><input id="pb-setup-org" maxlength="80" required autocomplete="organization" value="${esc(
        f.organisation,
      )}"></span></label>
      <p class="pb-step">You, its first Admin</p>
      <label class="pb-field"><span class="sub">Your name</span><span class="control"><input id="pb-setup-display" maxlength="120" autocomplete="name" value="${esc(
        f.display,
      )}"></span></label>
      <label class="pb-field"><span class="sub">Username</span><span class="control"><input id="pb-setup-username" required autocomplete="username" autocapitalize="none" spellcheck="false" value="${esc(
        f.username,
      )}"></span><span class="field-help">3 to 64 letters, digits, dots, dashes or @</span></label>
      <label class="pb-field"><span class="sub">Password</span><span class="control"><input id="pb-setup-password" type="password" autocomplete="new-password" minlength="${MIN_PASSWORD}" required aria-describedby="pb-setup-len"></span><span class="field-help" id="pb-setup-len" data-length-check>At least ${MIN_PASSWORD} characters</span></label>
      <label class="pb-field"><span class="sub">Password, again</span><span class="control"><input id="pb-setup-again" type="password" autocomplete="new-password" required${
        f.mismatch ? ` aria-describedby="pb-setup-again-err" aria-invalid="true"` : ""
      }></span>${
        f.mismatch
          ? `<span class="field-err" id="pb-setup-again-err" role="alert">The two passwords are not the same.</span>`
          : ""
      }</label>
      ${f.error ? errorBox(f.error, { title: f.error.message || null }) : ""}
      <div class="actions"><button type="submit" class="btn primary run" id="pb-setup-submit"${f.busy ? " disabled" : ""}>${
        f.busy ? "Setting up…" : "Set up and sign in"
      }</button></div>
    </form>
  </div></section>`,
  );
}

function bindSetup(root, parts, repaint) {
  const form = root.querySelector("#pb-setup");
  if (!form) return;
  const first = form.querySelector(setupForm.organisation ? "#pb-setup-password" : "#pb-setup-org");
  if (first) first.focus();
  const fresh = form.querySelector("#pb-setup-password");
  const hint = form.querySelector("[data-length-check]");
  if (fresh && hint) {
    fresh.addEventListener("input", () => {
      const check = lengthCheck(fresh.value);
      hint.textContent = check.text;
      hint.className = check.ok ? "field-ok" : "field-help";
    });
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const f = setupForm;
    f.organisation = form.querySelector("#pb-setup-org").value.trim();
    f.username = form.querySelector("#pb-setup-username").value.trim();
    f.display = form.querySelector("#pb-setup-display").value.trim();
    const password = form.querySelector("#pb-setup-password").value;
    const again = form.querySelector("#pb-setup-again").value;
    f.error = null;
    f.mismatch = password !== again;
    if (!f.organisation || !f.username || !password) {
      f.error = { code: "MISSING", message: "Give the organisation a name, and choose a username and a password." };
    }
    if (f.error || f.mismatch) {
      repaint();
      return;
    }
    f.busy = true;
    repaint();
    const payload = { organisation: f.organisation, username: f.username, password };
    if (f.display) payload.display_name = f.display;
    try {
      const login = await postSetup(payload);
      await adoptSignIn(login);
      Object.assign(setupForm, { organisation: "", username: "", display: "", busy: false });
      setup = null;
      window.location.hash = nextRoute(parts);
      reloadAfterSignIn();
    } catch (error) {
      f.busy = false;
      f.error = error;
      // Somebody else finished setting up first: show the ordinary sign-in form.
      if (error && error.code === "SETUP_DONE") setup = { needed: false };
      repaint();
    }
  });
}

export function bindSignIn(root, parts, repaint) {
  bindSetup(root, parts, repaint);
  bindRequest(root, repaint);
  const form = root.querySelector("#pb-signin");
  if (!form) return;
  const focus = root.querySelector(state.username ? "#pb-password" : "#pb-username");
  if (focus) focus.focus();
  fillDemoLogin(form, demoRoleFrom(parts));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const username = form.querySelector("#pb-username").value.trim();
    const password = form.querySelector("#pb-password").value;
    state.username = username;
    if (!username || !password) {
      state.error = { code: "MISSING", message: "Enter both your username and your password." };
      repaint();
      return;
    }
    state.busy = true;
    state.error = null;
    repaint();
    try {
      const login = await postLogin(username, password);
      await adoptSignIn(login);
      state.busy = false;
      state.notice = null;
      state.username = "";
      window.location.hash = nextRoute(parts);
      // Start the page again as the person who just signed in: the client list, the demo status and
      // the help catalogue were read at load, before there was a token, and would otherwise keep
      // their signed-out answers (DEC-955). The token is in session storage and survives the reload.
      reloadAfterSignIn();
    } catch (error) {
      state.busy = false;
      state.error = error;
      repaint();
    }
  });
}

// --- your own password ---------------------------------------------------------------------------

export function accountHtml() {
  const status = sessionStatus();
  const me = currentMe();
  if (status === "off") {
    return centred(
      `<h1 class="h1">Change your password</h1>`,
      offBody("Sign-in is turned off on this installation, so there is no account or password to change."),
    );
  }
  if (status !== "signed-in" || !me || me.principal.kind !== "user") {
    return centred(
      `<h1 class="h1">Change your password</h1><p class="desc">Sign in first to change your password.</p>`,
      `<div class="btn-row next"><a class="btn primary" href="#/signin/account">Sign in</a></div>`,
    );
  }
  return centred(
    `<h1 class="h1">Change your password</h1><p class="desc">Changing it signs you out everywhere, this tab included. Then sign in again with the new one.</p>`,
    `<section class="card pb-signin"><div class="card-body">
    <form id="pb-account" class="pb-form" novalidate>
      <label class="pb-field"><span class="sub">Current password</span><span class="control"><input id="pb-current" type="password" autocomplete="current-password" required></span></label>
      <label class="pb-field"><span class="sub">New password</span><span class="control"><input id="pb-new" type="password" autocomplete="new-password" minlength="${MIN_PASSWORD}" required aria-describedby="pb-new-len"></span><span class="field-help" id="pb-new-len" data-length-check>At least ${MIN_PASSWORD} characters</span></label>
      <label class="pb-field"><span class="sub">New password, again</span><span class="control"><input id="pb-again" type="password" autocomplete="new-password" required${
        account.mismatch ? ` aria-describedby="pb-again-err" aria-invalid="true"` : ""
      }></span>${
        account.mismatch
          ? `<span class="field-err" id="pb-again-err" role="alert">The two new passwords are not the same.</span>`
          : ""
      }</label>
      ${account.error ? errorBox(account.error) : ""}
      <div class="actions"><button type="submit" class="btn primary run" id="pb-account-submit"${account.busy ? " disabled" : ""}>${
        account.busy ? "Saving…" : "Change password"
      }</button></div>
    </form>
  </div></section>`,
  );
}

/** The live "12+ characters" line under the new password: muted until it is met, then confirmed. */
export function lengthCheck(value) {
  const length = String(value || "").length;
  if (length >= MIN_PASSWORD) return { ok: true, text: `At least ${MIN_PASSWORD} characters: done` };
  const left = MIN_PASSWORD - length;
  return {
    ok: false,
    text: length
      ? `At least ${MIN_PASSWORD} characters: ${left} more to go`
      : `At least ${MIN_PASSWORD} characters`,
  };
}

export function bindAccount(root, repaint) {
  const form = root.querySelector("#pb-account");
  if (!form) return;
  const fresh = form.querySelector("#pb-new");
  const hint = form.querySelector("[data-length-check]");
  if (fresh && hint) {
    fresh.addEventListener("input", () => {
      const check = lengthCheck(fresh.value);
      hint.textContent = check.text;
      hint.className = check.ok ? "field-ok" : "field-help";
    });
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const current = form.querySelector("#pb-current").value;
    const next = form.querySelector("#pb-new").value;
    const again = form.querySelector("#pb-again").value;
    if (next !== again) {
      account.mismatch = true;
      account.error = null;
      repaint();
      return;
    }
    account.busy = true;
    account.mismatch = false;
    account.error = null;
    repaint();
    try {
      await postPassword(currentMe().principal.user_id, { password: next, current_password: current });
      account.busy = false;
      // The server has revoked every session of this person, this one included (DEC-711).
      forgetSignIn();
      noticeForSignIn("Your password was changed. Sign in with the new one.");
      window.location.hash = "#/signin";
    } catch (error) {
      account.busy = false;
      account.error = error;
      repaint();
    }
  });
}

/** Both screens wait for the boot-time `GET /auth/me`, so they never flash the wrong state. */
export const ready = () => ensureMe();

/** The sign-in screen also asks whether this installation still needs setting up (an older API: it does not). */
export async function readySignIn() {
  await ensureMe();
  try {
    setup = sessionStatus() === "signed-out" ? await getSetup() : null;
  } catch {
    setup = null;
  }
  try {
    const demo = sessionStatus() === "signed-out" ? await getDemoLogin() : null;
    demoRoles = demo && Array.isArray(demo.roles) ? demo.roles : [];
  } catch {
    demoRoles = [];
  }
}

/** Test seam: forget the setup answer and the form between cases. */
export function _resetSetupForTests() {
  setup = null;
  demoRoles = [];
  Object.assign(asking, { open: false, username: "", display: "", error: null, mismatch: false, busy: false, sent: null });
  Object.assign(setupForm, { organisation: "", username: "", display: "", error: null, mismatch: false, busy: false });
}

/** A full reload, where the browser offers one (jsdom does not; there nothing was loaded before). */
function reloadAfterSignIn() {
  try {
    if (!/jsdom/i.test(window.navigator.userAgent || "")) window.location.reload();
  } catch {
    // no reload: the screens repaint on the route change as before
  }
}
