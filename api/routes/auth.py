"""Signing in and managing users (Phase 4b M46): `/auth/*` and the Admin's `/users` routes.

**Sign-in** (`POST /auth/login`) is public and answers a bearer token that the UI sends as
`Authorization: Bearer <token>` (DEC-711). A wrong password, an unknown username and a disabled user
all get the same 401 and the same sentence, so the form confirms nothing about which accounts exist;
the audit event tells them apart with a `reason_code` and, when the user is known, their id - never
the username that was typed and never the password (DEC-720). With `auth_mode=off` there is nobody
to sign in as, and the route says so with `409 AUTH_OFF` rather than issuing a token nothing checks.

**`GET /auth/me`** answers who the caller is and, for every declared route, whether they may use it
and the sentence to show when not ("Only an Approver can approve a champion."). The UI hides and
explains actions from this one response rather than from a copy of the policy table of its own, so
the two cannot drift (plan M46: "The UI hides actions the user cannot take and explains why").

**User management** is Admin-only, with one exception: anybody signed in may change their *own*
password, and must give the current one to do it - a session left open on a shared screen must not
be enough to take over the account. Changing roles or disabling a user revokes their sign-ins at
once; the last active Admin cannot be disabled or demoted (`LAST_ADMIN`, DEC-712). A role change is
audited as `users.roles_change` with the new role set, so "who made Asha an Approver, and when" is
one filter in the audit viewer.

Every route here is audited by the middleware (`api/access.py`); these handlers only enrich that one
event with `set_audit_context`.
"""

from __future__ import annotations

import ipaddress
import json
import threading
from typing import Final

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel

from api.access import (
    PrincipalDep,
    UserStoreDep,
    client_address,
    get_login_throttle,
    get_platform_engine,
    get_user_store,
    set_audit_context,
)
from api.access_policy import RoutePolicy, all_policies, refusal_message, register
from api.deps import SettingsDep
from api.routes.uploads import http_error
from api.schemas import (
    AccountRequest,
    AccountRequestView,
    BrandView,
    ErrorResponse,
    LoginRequest,
    LoginResponse,
    MeResponse,
    OrganisationUpdateRequest,
    OrganisationView,
    PasswordChangeRequest,
    PermissionView,
    PreferencesUpdateRequest,
    PreferencesView,
    PrincipalView,
    SetupRequest,
    SetupStatusView,
    UserCreateRequest,
    UserListResponse,
    UserUpdateRequest,
    UserView,
)
from engine.access.identity import bearer_token
from engine.access.organisation import OrganisationError, SqlOrganisationStore, clean_name
from engine.access.preferences import SqlPreferenceStore
from engine.access.roles import Principal, Role, effective_roles
from engine.access.throttle import LockScope, account_key
from engine.access.users import AccessError, UserRecord
from engine.audit.events import content_hash

__all__ = ["POLICIES", "router"]

router: APIRouter = APIRouter(tags=["auth"])

POLICIES: Final[dict[tuple[str, str], RoutePolicy]] = {
    ("POST", "/auth/login"): RoutePolicy(
        role=None, action="auth.login", object_type="user", purpose="sign in"
    ),
    # Local demo only: fills the sign-in form when `data/demo-login.json` exists (see `demo_login` below).
    ("GET", "/auth/demo-login"): RoutePolicy(
        role=None, action="auth.demo_login", object_type="user", purpose="fill the local demo sign-in"
    ),
    ("POST", "/auth/logout"): RoutePolicy(
        role=Role.VIEWER, action="auth.logout", object_type="user", purpose="sign out"
    ),
    ("GET", "/auth/me"): RoutePolicy(
        role=Role.VIEWER, action="auth.me", purpose="see who you are signed in as"
    ),
    # Plan M M180 (DEC-1610): anybody signed in sets their own display choices (only their own: the route takes no
    # user id). The choice hides or shows screens; it never grants or removes a permission.
    ("PUT", "/auth/me/preferences"): RoutePolicy(
        role=Role.VIEWER,
        action="auth.preferences_update",
        object_type="user",
        purpose="change your own display choices",
    ),
    # First run: the organisation and its first Admin, from the browser, while nobody has an account (see `setup`).
    ("GET", "/auth/setup"): RoutePolicy(
        role=None, action="auth.setup_status", purpose="see whether this installation is set up"
    ),
    ("POST", "/auth/setup"): RoutePolicy(
        role=None, action="auth.setup", object_type="user", purpose="set up this installation"
    ),
    # Anyone may ask for an account; it is created switched off, and only an Admin can let the person in.
    ("POST", "/auth/request-account"): RoutePolicy(
        role=None, action="auth.request_account", object_type="user", purpose="ask for an account"
    ),
    ("PUT", "/organisation"): RoutePolicy(
        role=Role.ADMIN, action="organisation.update", purpose="rename the organisation"
    ),
    ("GET", "/users"): RoutePolicy(role=Role.ADMIN, action="users.list", purpose="see the users"),
    ("POST", "/users"): RoutePolicy(
        role=Role.ADMIN, action="users.create", object_type="user", purpose="add a user"
    ),
    ("PATCH", "/users/{user_id}"): RoutePolicy(
        role=Role.ADMIN,
        action="users.update",
        object_type="user",
        object_param="user_id",
        purpose="change a user",
    ),
    ("POST", "/users/{user_id}/password"): RoutePolicy(
        role=Role.VIEWER,
        action="users.password_change",
        object_type="user",
        object_param="user_id",
        purpose="change a password",
    ),
}
"""This router's rows of the policy table, registered at import (see `api/access_policy.py`)."""

register(POLICIES)

ACCESS_ERROR_STATUS: Final[dict[str, int]] = {
    "USER_NOT_FOUND": 404,
    "USERNAME_TAKEN": 409,
    "LAST_ADMIN": 409,
}
"""`AccessError.code` -> status; every other code is the caller's input, a 422."""

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
_LOGIN_ERRORS: dict[int | str, dict[str, object]] = {**_ERRORS, 429: {"model": ErrorResponse}}

_LOCKED: Final[dict[LockScope, str]] = {
    # An Admin's password reset (or re-enabling the user) lifts an account lock (DEC-867), so the
    # account sentence may offer it; it does nothing for an address lock, so that one does not.
    "account": (
        "Too many sign-in attempts failed. Try again in {minutes} minute(s), "
        "or ask an Admin to reset your password."
    ),
    "address": "Too many sign-in attempts failed from this network. Try again in {minutes} minute(s).",
}

_BAD_CREDENTIALS: Final[str] = "The username or password is not right."


def access_http(exc: AccessError) -> HTTPException:
    """An `AccessError` in the error envelope."""
    return http_error(ACCESS_ERROR_STATUS.get(exc.code, 422), exc.code, exc.message)


def _sorted_roles(roles: frozenset[Role]) -> tuple[Role, ...]:
    return tuple(sorted(roles, key=lambda role: role.value))


def principal_view(principal: Principal, *, display_name: str | None = None) -> PrincipalView:
    """A `Principal` as the UI shows it."""
    return PrincipalView(
        user_id=principal.user_id,
        username=principal.username,
        display_name=display_name,
        roles=_sorted_roles(effective_roles(principal.roles)),
        kind=principal.kind,
    )


def user_view(user: UserRecord) -> UserView:
    """A `UserRecord` as an Admin sees it."""
    return UserView(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        roles=_sorted_roles(user.roles),
        disabled=user.disabled,
        created_at=user.created_at,
        created_by=user.created_by,
        updated_at=user.updated_at,
    )


def _as_principal(user: UserRecord) -> Principal:
    return Principal(
        user_id=user.user_id, username=user.username, roles=effective_roles(user.roles), kind="user"
    )


def _roles_detail(roles: frozenset[Role]) -> str:
    return ",".join(role.value for role in _sorted_roles(roles))


# ---------------------------------------------------------------------------
# /auth
# ---------------------------------------------------------------------------
@router.post("/auth/login", response_model=LoginResponse, responses=_LOGIN_ERRORS, summary="Sign in")
def login(body: LoginRequest, request: Request, settings: SettingsDep) -> LoginResponse:
    """Exchange a username and password for a bearer token (DEC-711, DEC-720).

    Rate limited per username and per client address (Plan D M54, DEC-861): while either is locked
    the answer is **429 `LOGIN_LOCKED`** with `Retry-After`, and the password is not checked at all.
    The failure that starts a lock-out is audited with `lockout` naming the scope(s) it locked, and
    every refused attempt while locked is audited as `denied` with `reason_code: LOGIN_LOCKED`.
    Attempts on one username are taken one at a time (DEC-867), so parallel guesses cannot get more
    than the account's limit of 401s before the 429s start.
    """
    if settings.auth_mode != "local":
        set_audit_context(request, outcome="failed", details={"reason_code": "AUTH_OFF"})
        raise http_error(
            409,
            "AUTH_OFF",
            "Sign-in is switched off on this deployment: everyone acts as the local operator.",
        )
    users = get_user_store(request)
    throttle = get_login_throttle(request)
    account, address = account_key(body.username), client_address(request, settings)
    # One attempt per account at a time (DEC-867): the lock check, the password check and the count
    # happen under the account's mutex, so parallel guesses cannot all slip past the lock check.
    with throttle.attempt(account):
        lock = throttle.locked(account, address)
        if lock is not None:
            known = users.find_by_username(body.username)
            set_audit_context(
                request,
                outcome="denied",
                object_id=None if known is None else known.user_id,
                details={"reason_code": "LOGIN_LOCKED", "lockout": lock.scope},
            )
            minutes = -(-lock.retry_after_seconds // 60)
            exc = http_error(429, "LOGIN_LOCKED", _LOCKED[lock.scope].format(minutes=minutes))
            exc.headers = {"Retry-After": str(lock.retry_after_seconds)}
            raise exc
        try:
            user = users.check_credentials(body.username, body.password)
        except AccessError as exc:
            started = throttle.record_failure(account, address)
            details: dict[str, str | int | float | bool | None] = {"reason_code": exc.code}
            if started:
                details["lockout"] = ",".join(started)
            set_audit_context(request, outcome="failed", object_id=exc.user_id, details=details)
            raise http_error(401, "BAD_CREDENTIALS", _BAD_CREDENTIALS) from None
        throttle.record_success(account)
    issued = users.create_session(user.user_id)
    principal = _as_principal(user)
    view = principal_view(principal, display_name=user.display_name)
    # `after_hash` names the principal signed in as, not the response: the response holds the token,
    # and even a hash of a secret has no business in the audit trail.
    set_audit_context(request, actor=principal, object_id=user.user_id, after_hash=content_hash(view))
    return LoginResponse(token=issued.token, expires_at=issued.expires_at, principal=view)


@router.post("/auth/logout", status_code=204, response_class=Response, responses=_ERRORS, summary="Sign out")
def logout(request: Request, principal: PrincipalDep, settings: SettingsDep) -> Response:
    """Revoke the token this request was made with. With sign-in off there is nothing to revoke."""
    set_audit_context(request, object_id=principal.user_id)
    token = bearer_token(request.headers.get("authorization"))
    if settings.auth_mode == "local" and token is not None:
        get_user_store(request).revoke_session(token)
    return Response(status_code=204)


@router.get("/auth/me", response_model=MeResponse, responses=_ERRORS, summary="Who am I, and what may I do")
def me(request: Request, principal: PrincipalDep, settings: SettingsDep) -> MeResponse:
    """The caller, the sign-in mode, and one permission per declared route (plan M46)."""
    display_name: str | None = None
    if principal.kind == "user" and settings.auth_mode == "local":
        user = get_user_store(request).get_user(principal.user_id)
        display_name = user.display_name if user is not None else None
    permissions = []
    for (method, path), policy in sorted(all_policies().items(), key=lambda item: (item[0][1], item[0][0])):
        allowed = policy.role is None or principal.has(policy.role)
        permissions.append(
            PermissionView(
                method=method,
                path=path,
                action=policy.action,
                role=policy.role,
                allowed=allowed,
                reason=None if allowed else refusal_message(policy),
            )
        )
    return MeResponse(
        preferences=_own_preferences(request, principal, settings.auth_mode),
        principal=principal_view(principal, display_name=display_name),
        auth_mode=settings.auth_mode,
        permissions=tuple(permissions),
        ui_layout=settings.ui_layout,  # Plan M M174 (DEC-1604): which shell the UI draws
        brand=BrandView(  # Plan M M182 (DEC-1612): the name, logo and colour the UI draws
            name=settings.brand_name,
            logo_url=settings.brand_logo_url,
            logo_alt=settings.brand_logo_alt,
            color=settings.brand_color,
        ),
        data_doctor=True,  # PLAN-O (M247): the one Data Quality Manager screen is always on
        organisation=get_organisation_store(request).get_name(),
    )


# ---------------------------------------------------------------------------
# Plan M M180 (DEC-1610): "Show technical details", remembered per signed-in person
# ---------------------------------------------------------------------------
def get_preference_store(request: Request) -> SqlPreferenceStore:
    """Per-user display choices, on the platform database the user store uses (`engine.access.preferences`)."""
    state = request.app.state
    store = getattr(state, "preference_store", None)
    if not isinstance(store, SqlPreferenceStore):
        store = SqlPreferenceStore(get_platform_engine(request))
        state.preference_store = store
    return store


def _own_preferences(request: Request, principal: Principal, auth_mode: str) -> PreferencesView | None:
    """The caller's saved choices, when there is a person to keep them for; `None` with sign-in off."""
    if auth_mode != "local" or principal.kind != "user":
        return None
    saved = get_preference_store(request).get(principal.user_id)
    return PreferencesView(show_technical=saved.show_technical)


@router.put(
    "/auth/me/preferences",
    response_model=PreferencesView,
    responses=_ERRORS,
    summary="Change your own display choices",
)
def update_preferences(
    body: PreferencesUpdateRequest, request: Request, principal: PrincipalDep, settings: SettingsDep
) -> PreferencesView:
    """Save "Show technical details" for the person signed in; any role may, for themselves only (DEC-1610).

    With sign-in off there is no person to remember it for: **409 `AUTH_OFF`**, and the UI keeps the choice in
    the browser instead. A service principal (`system`) has no screens, and gets the same answer.
    """
    set_audit_context(request, object_id=principal.user_id, details={"setting": "show_technical"})
    if settings.auth_mode != "local" or principal.kind != "user":
        set_audit_context(request, details={"reason_code": "AUTH_OFF"})
        raise http_error(
            409,
            "AUTH_OFF",
            "Sign-in is switched off on this deployment, so this browser remembers your display choices instead.",
        )
    saved = get_preference_store(request).set_show_technical(principal.user_id, body.show_technical)
    return PreferencesView(show_technical=saved.show_technical)


# ---------------------------------------------------------------------------
# /users (Admin)
# ---------------------------------------------------------------------------
@router.get("/users", response_model=UserListResponse, responses=_ERRORS, summary="List users")
def list_users(users: UserStoreDep) -> UserListResponse:
    """Every user, by username. Admin only."""
    return UserListResponse(users=tuple(user_view(user) for user in users.list_users()))


@router.post("/users", response_model=UserView, status_code=201, responses=_ERRORS, summary="Add a user")
def create_user(
    body: UserCreateRequest, request: Request, principal: PrincipalDep, users: UserStoreDep
) -> UserView:
    """Create a user with a password and at least one role. Admin only."""
    try:
        user = users.create_user(
            body.username,
            body.password,
            roles=body.roles,
            created_by=principal.user_id,
            display_name=body.display_name,
        )
    except AccessError as exc:
        set_audit_context(request, details={"reason_code": exc.code})
        raise access_http(exc) from None
    view = user_view(user)
    set_audit_context(
        request,
        object_id=user.user_id,
        after_hash=content_hash(view),
        details={"target_user_id": user.user_id, "roles": _roles_detail(user.roles)},
    )
    return view


@router.patch("/users/{user_id}", response_model=UserView, responses=_ERRORS, summary="Change a user")
def update_user(
    user_id: str, body: UserUpdateRequest, request: Request, principal: PrincipalDep, users: UserStoreDep
) -> UserView:
    """Change roles, display name or disabled. Roles or disabling revoke the user's sign-ins.

    An Admin cannot add a role to their own account (409 `SELF_ROLE_GRANT`, DEC-723): Admin does not
    include Approver (DEC-703), and a separation of duties the Admin could grant themselves is none.
    Removing one of your own roles is allowed (the last-Admin rule still applies).
    """
    before = users.get_user(user_id)
    if before is None:
        raise http_error(404, "USER_NOT_FOUND", "There is no user with that id.")
    roles_changing = body.roles is not None and frozenset(body.roles) != before.roles
    if (
        roles_changing
        and body.roles is not None
        and principal.kind == "user"
        and principal.user_id == user_id
        and not effective_roles(frozenset(body.roles)) <= effective_roles(before.roles)
    ):
        set_audit_context(
            request,
            action="users.roles_change",
            details={"target_user_id": user_id, "reason_code": "SELF_ROLE_GRANT"},
        )
        raise http_error(
            409,
            "SELF_ROLE_GRANT",
            "You cannot give yourself a role. Another Admin has to grant it.",
            path="roles",
        )
    changed = [
        name
        for name, value in (
            ("display_name", body.display_name),
            ("roles", body.roles),
            ("disabled", body.disabled),
        )
        if value is not None
    ]
    details: dict[str, str | int | float | bool | None] = {
        "target_user_id": user_id,
        "setting": ",".join(changed),
    }
    if roles_changing and body.roles is not None:
        details["roles"] = _roles_detail(frozenset(body.roles))
    set_audit_context(
        request,
        action="users.roles_change" if roles_changing else None,
        before_hash=content_hash(user_view(before)),
        details=details,
    )
    try:
        after = users.update_user(
            user_id, display_name=body.display_name, roles=body.roles, disabled=body.disabled
        )
    except AccessError as exc:
        set_audit_context(request, details={"reason_code": exc.code})
        raise access_http(exc) from None
    if before.disabled and not after.disabled:
        # Re-enabled by an Admin: whatever lock-out built up meanwhile is lifted (DEC-867).
        get_login_throttle(request).clear(account_key(after.username))
    view = user_view(after)
    set_audit_context(request, after_hash=content_hash(view))
    return view


@router.post(
    "/users/{user_id}/password",
    status_code=204,
    response_class=Response,
    responses=_ERRORS,
    summary="Change a password",
)
def change_password(
    user_id: str, body: PasswordChangeRequest, request: Request, principal: PrincipalDep, users: UserStoreDep
) -> Response:
    """An Admin may set anyone's password; anybody may change their own, giving the current one.

    An Admin's reset of someone else's password is audited as its own action,
    `users.password_reset`, with the target's roles, and it signs the target out everywhere, so a
    takeover of an Approver's account is neither silent to them nor hidden in the trail (DEC-723).
    """
    own = principal.user_id == user_id
    if not own and not principal.has(Role.ADMIN):
        raise http_error(403, "ROLE_REQUIRED", "Only an Admin can change another user's password.")
    target = users.get_user(user_id)
    if target is None:
        raise http_error(404, "USER_NOT_FOUND", "There is no user with that id.")
    set_audit_context(request, details={"target_user_id": user_id})
    if not own:
        set_audit_context(
            request, action="users.password_reset", details={"roles": _roles_detail(target.roles)}
        )
    if own and principal.kind == "user":
        if not body.current_password:
            raise http_error(422, "CURRENT_PASSWORD_REQUIRED", "Give your current password to change it.")
        try:
            users.check_credentials(target.username, body.current_password)
        except AccessError:
            set_audit_context(request, details={"reason_code": "CURRENT_PASSWORD_WRONG"})
            raise http_error(422, "CURRENT_PASSWORD_WRONG", "The current password is not right.") from None
    try:
        users.set_password(user_id, body.password)
    except AccessError as exc:
        set_audit_context(request, details={"reason_code": exc.code})
        raise access_http(exc) from None
    if not own:
        # An Admin's reset lifts the target's sign-in lock-out (DEC-867): the 429 tells a locked-out
        # user to ask for exactly this, and every guess made so far was at the old password.
        get_login_throttle(request).clear(account_key(target.username))
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# /auth/demo-login: the local demo's sign-in, filled in for you
# ---------------------------------------------------------------------------
DEMO_LOGIN_FILE: Final[str] = "demo-login.json"
"""`{"username": ..., "password": ...}` in the data folder (git-ignored). Its presence turns the route on."""


class DemoLoginView(BaseModel):
    """The demo account the sign-in screen fills in, and which other demo roles it can sign in as."""

    username: str
    password: str
    roles: list[str] = []
    """The `as` values this demo offers (`admin`, `analyst`, ...): `demo-login.json`'s `accounts` keys."""


def _from_this_machine(request: Request) -> bool:
    """The direct peer is a loopback address. `X-Forwarded-For` is never read: a proxy in front means not local."""
    host = request.client.host if request.client is not None else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@router.get(
    "/auth/demo-login",
    response_model=DemoLoginView,
    responses={404: {"model": ErrorResponse}},
    summary="The local demo's sign-in (local demo only)",
)
def demo_login(
    request: Request, settings: SettingsDep, as_role: str | None = Query(None, alias="as")
) -> DemoLoginView:
    """The demo username and password the sign-in screen fills in, on a local demo only.

    Answers **404 `DEMO_LOGIN_OFF`** unless every one of these holds: sign-in is on (`auth_mode=local`), the
    deployment is not `prod`, the request comes straight from this machine (a loopback peer), and the data
    folder holds `demo-login.json`. The password is never written to the audit log or the page's code; it
    lives in that one git-ignored file, and it is a demo password - not one to use anywhere else.

    `?as=admin` (or another key of the file's optional `accounts` map) answers that demo account instead, so a local
    link such as `#/signin/as-admin` can sign straight in as the demo Admin; an unknown `as` is the same 404.
    """
    off = http_error(404, "DEMO_LOGIN_OFF", "There is no demo sign-in here.")
    if settings.auth_mode != "local" or settings.env == "prod" or not _from_this_machine(request):
        raise off
    path = settings.data_dir / DEMO_LOGIN_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        accounts = raw.get("accounts") or {}
        roles = sorted(str(key) for key in accounts) if isinstance(accounts, dict) else []
        chosen = raw if not as_role else accounts[as_role]
        return DemoLoginView(username=str(chosen["username"]), password=str(chosen["password"]), roles=roles)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise off from None


# ---------------------------------------------------------------------------
# The organisation, and setting it up on first run
# ---------------------------------------------------------------------------
FIRST_ADMIN_ROLES: Final[frozenset[Role]] = frozenset({Role.ADMIN, Role.ANALYST, Role.APPROVER})
"""What the person who sets an installation up holds: they add the team, and can run and approve campaigns
until there is a team to share the work with. An Admin can take roles away from themselves later (the last
Admin keeps Admin, DEC-712). Approving their own work still needs `allow_self_approval`, as for anyone."""

SETUP_CREATED_BY: Final[str] = "system:setup"
"""`created_by` of the first Admin made by `POST /auth/setup` (a shell-made one says `system:bootstrap`)."""

_SHELL_COMMAND: Final[str] = "python -m scripts.create_user --username <name> --role admin"

_SETUP_LOCK: Final[threading.Lock] = threading.Lock()
"""One setup at a time in this process, so two first visitors cannot both become the first Admin."""


def get_organisation_store(request: Request) -> SqlOrganisationStore:
    """The organisation's name, on the platform database the user store uses (`engine.access.organisation`)."""
    state = request.app.state
    store = getattr(state, "organisation_store", None)
    if not isinstance(store, SqlOrganisationStore):
        store = SqlOrganisationStore(get_platform_engine(request))
        state.organisation_store = store
    return store


def _setup_status(request: Request, settings: SettingsDep) -> SetupStatusView:
    organisation = get_organisation_store(request).get_name()
    if settings.auth_mode != "local" or get_user_store(request).list_users():
        return SetupStatusView(needed=False, available=False, organisation=organisation)
    reason: str | None = None
    if settings.env == "prod":
        reason = f"On a production deployment the first Admin is created from a shell: {_SHELL_COMMAND}."
    elif not _from_this_machine(request):
        reason = (
            "Set this installation up from a browser on the server itself, "
            f"or create the first Admin from a shell: {_SHELL_COMMAND}."
        )
    return SetupStatusView(needed=True, available=reason is None, reason=reason, organisation=organisation)


@router.get(
    "/auth/setup",
    response_model=SetupStatusView,
    summary="Whether this installation still needs its organisation and first Admin",
)
def setup_status(request: Request, settings: SettingsDep) -> SetupStatusView:
    """`needed` is true while sign-in is on and nobody has an account; the sign-in screen then offers the setup form.

    The answer names no user and holds nothing secret: only whether accounts exist, and the organisation's name.
    """
    return _setup_status(request, settings)


@router.post(
    "/auth/setup",
    response_model=LoginResponse,
    status_code=201,
    responses=_ERRORS,
    summary="Set up this installation: its organisation and first Admin",
)
def setup(body: SetupRequest, request: Request, settings: SettingsDep) -> LoginResponse:
    """Name the organisation, create its first Admin, and sign that person in.

    It works once, and only where a stranger cannot get there first: while there are no accounts at all, never on a
    production deployment, and only from a browser on the server itself (a loopback peer; `X-Forwarded-For` is never
    read). Anywhere else the first Admin is made from a shell with `scripts/create_user.py`, as before.

    * **409 `SETUP_DONE`** once anybody has an account;
    * **403 `SETUP_NOT_HERE`** on a production deployment or from another machine, with the shell command to use;
    * **422 `ORGANISATION_NAME_INVALID`**, or the user store's own codes for the username and password.
    """
    with _SETUP_LOCK:
        status = _setup_status(request, settings)
        if not status.needed:
            set_audit_context(request, outcome="denied", details={"reason_code": "SETUP_DONE"})
            raise http_error(
                409,
                "SETUP_DONE",
                "This installation is already set up. Sign in, or ask its Admin for an account.",
            )
        if not status.available:
            set_audit_context(request, outcome="denied", details={"reason_code": "SETUP_NOT_HERE"})
            raise http_error(403, "SETUP_NOT_HERE", status.reason or "Setup is not available from here.")
        try:
            name = clean_name(body.organisation)
        except OrganisationError as exc:
            set_audit_context(request, outcome="failed", details={"reason_code": exc.code})
            raise http_error(422, exc.code, str(exc), path="organisation") from None
        users = get_user_store(request)
        try:
            user = users.create_user(
                body.username,
                body.password,
                roles=FIRST_ADMIN_ROLES,
                created_by=SETUP_CREATED_BY,
                display_name=body.display_name,
            )
        except AccessError as exc:
            set_audit_context(request, outcome="failed", details={"reason_code": exc.code})
            raise access_http(exc) from None
        get_organisation_store(request).set_name(name)
    issued = users.create_session(user.user_id)
    principal = _as_principal(user)
    view = principal_view(principal, display_name=user.display_name)
    set_audit_context(
        request,
        actor=principal,
        object_id=user.user_id,
        after_hash=content_hash(view),
        details={
            "target_user_id": user.user_id,
            "roles": _roles_detail(user.roles),
            "setting": "organisation",
        },
    )
    return LoginResponse(token=issued.token, expires_at=issued.expires_at, principal=view)


@router.put(
    "/organisation",
    response_model=OrganisationView,
    responses=_ERRORS,
    summary="Rename the organisation",
)
def rename_organisation(body: OrganisationUpdateRequest, request: Request) -> OrganisationView:
    """The organisation's new name, shown to everyone at their next page load. Admin only."""
    set_audit_context(request, details={"setting": "organisation"})
    try:
        name = get_organisation_store(request).set_name(body.name)
    except OrganisationError as exc:
        set_audit_context(request, details={"reason_code": exc.code})
        raise http_error(422, exc.code, str(exc), path="name") from None
    return OrganisationView(name=name)


# ---------------------------------------------------------------------------
# Asking for an account
# ---------------------------------------------------------------------------
REQUESTED_BY: Final[str] = "self:request"
"""`created_by` of an account somebody asked for themselves. With `disabled` it means "waiting for an Admin"."""

MAX_PENDING_REQUESTS: Final[int] = 25
"""How many unanswered requests may wait at once: a public form must not be a way to fill the user table."""

REQUESTED_ROLES: Final[frozenset[Role]] = frozenset({Role.VIEWER})
"""What a requested account holds until an Admin chooses its roles: reading only, and switched off besides."""


def is_pending(user: UserRecord) -> bool:
    """An account somebody asked for that no Admin has let in yet."""
    return user.disabled and user.created_by == REQUESTED_BY


@router.post(
    "/auth/request-account",
    response_model=AccountRequestView,
    status_code=202,
    responses=_ERRORS,
    summary="Ask for an account; an Admin lets you in",
)
def request_account(body: AccountRequest, request: Request, settings: SettingsDep) -> AccountRequestView:
    """Create the account switched off, as a Viewer. Nobody can sign in with it until an Admin enables it.

    The Admin sees it under "Waiting for approval" on the Users screen and chooses its roles there. Answers
    **409 `AUTH_OFF`** with sign-in off, **409 `SETUP_NEEDED`** before the installation is set up, **429
    `TOO_MANY_REQUESTS`** while `MAX_PENDING_REQUESTS` are waiting, and the user store's codes otherwise.
    """
    if settings.auth_mode != "local":
        raise http_error(
            409, "AUTH_OFF", "Sign-in is switched off on this deployment: there are no accounts."
        )
    users = get_user_store(request)
    everyone = users.list_users()
    if not everyone:
        raise http_error(409, "SETUP_NEEDED", "This installation is not set up yet: set it up first.")
    if sum(1 for user in everyone if is_pending(user)) >= MAX_PENDING_REQUESTS:
        set_audit_context(request, outcome="denied", details={"reason_code": "TOO_MANY_REQUESTS"})
        raise http_error(
            429, "TOO_MANY_REQUESTS", "Too many requests are waiting for an Admin. Ask your Admin directly."
        )
    try:
        user = users.create_user(
            body.username,
            body.password,
            roles=REQUESTED_ROLES,
            created_by=REQUESTED_BY,
            display_name=body.display_name,
            disabled=True,
        )
    except AccessError as exc:
        set_audit_context(request, outcome="failed", details={"reason_code": exc.code})
        raise access_http(exc) from None
    set_audit_context(request, object_id=user.user_id, details={"target_user_id": user.user_id})
    return AccountRequestView(
        username=user.username,
        message="Your request was sent. An Admin will let you in; then sign in with this username and password.",
    )
