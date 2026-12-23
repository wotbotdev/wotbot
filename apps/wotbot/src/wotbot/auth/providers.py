import secrets

from fastapi import HTTPException, Request

from wotbot.api_keys import hash_api_key, lookup_api_key_by_hash, touch_last_used
from wotbot.auth.models import User
from wotbot.auth.run_tokens import RUN_TOKEN_PREFIX, RUN_TOKEN_ROUTES, resolve_run_token
from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory
from wotbot.core.scopes import GROUP_ADMIN_SCOPE, ROLE_SCOPES, SERVICE_SCOPES
from wotbot.core.time import utc_now
from wotbot.tenants.models import Tenant
from wotbot.tenants.routing import BrowserRoute, browser_route
from wotbot.users.models import PAUSE_AFTER, UserAccount, UserSession
from wotbot.users.roles import current_role
from wotbot.users.store import SESSION_TOKEN_PREFIX, get_account, resolve_session
from wotbot.views.tokens import VIEW_TOKEN_PREFIX, VIEW_TOKEN_ROUTES

# Device calls, which a panel makes for the person looking at it.
PANEL_CALL_ROUTES = "/api/wot/runtime/"
SERVICE_NAME_HEADER = "X-Registry-Service"
SERVICE_TOKEN_HEADER = "X-Registry-Service-Token"


def _service_token_for(settings, service_name: str) -> str | None:
    if service_name == "wot_runtime":
        return settings.wot_runtime_registry_token
    if service_name == "virtual_servient":
        return settings.virtual_servient_registry_token or settings.wot_runtime_registry_token
    return None


def _get_service_user(request: Request) -> User | None:
    settings = get_settings()
    service_name = request.headers.get(SERVICE_NAME_HEADER, "").strip()
    service_token = request.headers.get(SERVICE_TOKEN_HEADER, "")
    if not service_name or not service_token:
        return None

    expected_token = _service_token_for(settings, service_name)
    if not expected_token:
        return None
    if not secrets.compare_digest(service_token, expected_token):
        return None

    scopes = list(SERVICE_SCOPES.get(service_name, ()))
    return User(
        user_id=f"service:{service_name}",
        preferred_username=service_name,
        scopes=scopes,
        auth_type="service",
        service_id=service_name,
    )


def get_api_key_user(request: Request, *, allow_session: bool = True) -> User | None:
    """The principal behind the bearer token: a login session or an API key."""
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return None

    token = auth_header[7:]
    session_factory = getattr(request.app.state, "orm_session_factory", None)
    if token.startswith(SESSION_TOKEN_PREFIX):
        if not allow_session:
            return None
        return get_session_user_from_token(
            token, session_factory=session_factory, route=browser_route(request, token=token)
        )
    if token.startswith(RUN_TOKEN_PREFIX):
        if not request.url.path.startswith(RUN_TOKEN_ROUTES):
            return None
        with (session_factory or get_session_factory())() as session:
            return resolve_run_token(session, token)
    if token.startswith(VIEW_TOKEN_PREFIX):
        if not request.url.path.startswith(VIEW_TOKEN_ROUTES):
            return None
        from wotbot.views.service import resolve_view

        view = resolve_view(
            token,
            session_factory=session_factory,
            consumer=request.query_params.get("view_session", ""),
            document=request.url.path == "/api/views/document",
        )
        if view is None:
            return None
        request.state.view = view
        return view.principal
    try:
        return _api_key_user(token, session_factory)
    except KeyPausedError as exc:
        # Whoever holds the key may know why it stopped, unlike for unknown keys.
        raise HTTPException(403, str(exc)) from exc


def principal_for_account(session, account: UserAccount) -> User:
    """Whom a person's session, or work of theirs, acts for, with their rights now."""
    from wotbot.users.groups import administers_groups

    role = current_role(account)
    scopes = list(ROLE_SCOPES[role])
    # Admins of the tenant manage every Thing anyway.
    if role == "member" and administers_groups(session, account.id):
        scopes.append(GROUP_ADMIN_SCOPE)
    return User(
        user_id=account.id,
        email=account.email,
        preferred_username=account.display_name or account.email,
        scopes=scopes,
        auth_type="session",
        tenant_id=account.tenant_id,
        account_id=account.id,
        role=role,
        joined_automatically=account.joined_automatically,
    )


def get_account_principal(user_id: str, *, session_factory=None) -> User | None:
    """Whom work without a signed-in person acts for, such as a key of theirs.

    None if the account was deleted or deactivated, or is paused.
    """
    with (session_factory or get_session_factory())() as session:
        account = get_account(session, user_id)
        if account is None or not account.is_active or not _active(session, account.tenant_id):
            return None
        if account.is_paused:
            return None
        return principal_for_account(session, account)


def get_session_user_from_token(
    token: str, *, session_factory=None, route: BrowserRoute | None = None
) -> User | None:
    """The signed-in person. May ask the sign-in provider first, so it can block."""
    # Imported here: signing in itself needs this package.
    from wotbot.users.session_checks import check_session, is_confirmed, needs_check

    sessions = session_factory or get_session_factory()
    found = _live_session(sessions, token, route)
    if found is not None and needs_check(found[1]):
        # What the provider says may have changed the account, or ended the session.
        goes_on = check_session(sessions, token, found[1])
        found = _live_session(sessions, token, route) if goes_on else None
    if found is None or not is_confirmed(found[1]):
        return None
    with sessions() as session:
        return principal_for_account(session, found[0])


def _live_session(
    sessions, token: str, route: BrowserRoute | None
) -> tuple[UserAccount, UserSession] | None:
    with sessions() as session:
        found = resolve_session(session, token, route=route)
        return found if found is not None and _account_active(session, found[0]) else None


def credentials_still_valid(request: Request) -> bool:
    """Whether a long response may go on for the credentials it was started with.

    It never asks the sign-in provider: an open stream is not someone working.
    """
    from wotbot.users.session_checks import is_confirmed

    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not token.startswith(SESSION_TOKEN_PREFIX):
        settings = getattr(request.app.state, "settings", None) or get_settings()
        if token in ("", settings.internal_api_key):  # a service, or the UI without sign-in
            return True
        try:
            return get_api_key_user(request) is not None
        except HTTPException:  # paused
            return False
    sessions = getattr(request.app.state, "orm_session_factory", None) or get_session_factory()
    found = _live_session(sessions, token, browser_route(request, token=token))
    return found is not None and is_confirmed(found[1])


def _account_active(session, account: UserAccount) -> bool:
    if account.tenant_id is None:
        return current_role(account) == "platform_admin"
    return _active(session, account.tenant_id)


def _active(session, tenant_id: str | None) -> bool:
    if tenant_id is None:
        return False
    row = session.get(Tenant, tenant_id)
    return row is not None and row.status == "active"


class KeyPausedError(PermissionError):
    """A valid API key whose owner has to sign in before it works again."""


def _owner_scopes(
    session, owner_user_id: str | None, scopes: list[str], tenant_id: str | None
) -> list[str] | None:
    """Cap a key's scopes by its owner's current role; None if the owner is gone.

    Raises ``KeyPausedError`` while the owner is paused.
    """
    if owner_user_id is None:
        return scopes
    owner = get_account(session, owner_user_id)
    if (
        owner is None
        or not owner.is_active
        or owner.tenant_id != tenant_id
        or current_role(owner) == "disabled"
    ):
        return None
    if owner.is_paused:
        raise KeyPausedError(
            "This API key is paused: the sign-in provider has not confirmed its owner "
            f"for {PAUSE_AFTER.days} days, or no longer lets them in. "
            "It works again after their next sign-in."
        )
    allowed = set(ROLE_SCOPES[current_role(owner)])
    return [scope for scope in scopes if scope in allowed]


def get_api_key_user_from_token(token: str, *, session_factory=None) -> User | None:
    """Resolve a live API key, retaining its identity independently of its user."""
    try:
        return _api_key_user(token, session_factory)
    except KeyPausedError:
        return None


def _api_key_user(token: str, session_factory) -> User | None:
    key_hash = hash_api_key(token)
    if session_factory is None:
        session_factory = get_session_factory()

    with session_factory() as session:
        row = lookup_api_key_by_hash(session, key_hash)
        if (
            row is None
            or not row.is_active
            or (row.tenant_id is not None and not _active(session, row.tenant_id))
        ):
            return None
        if row.expires_at is not None and row.expires_at < utc_now():
            return None

        scopes = _owner_scopes(session, row.owner_user_id, list(row.scopes or []), row.tenant_id)
        if scopes is None:
            return None

        touch_last_used(session, row)
        return User(
            user_id=row.user_id,
            scopes=scopes,
            auth_type="api_key",
            api_key_id=str(row.id),
            tenant_id=row.tenant_id,
            account_id=row.owner_user_id,
        )


def get_agent_principal(owner: str, *, session_factory=None, auth_type="api_key") -> User | None:
    """Recheck a stored invoking key without the original token or a last-used write.

    The principal carries the key's current scopes (capped by its owner's role):
    the agent acts with them when the key invokes it.
    """
    from wotbot.api_keys.models import ApiKey

    with (session_factory or get_session_factory())() as session:
        key = session.get(ApiKey, owner)
        if not key or not key.is_active or not _active(session, key.tenant_id):
            return None
        try:
            scopes = _owner_scopes(
                session, key.owner_user_id, list(key.scopes or []), key.tenant_id
            )
        except KeyPausedError:
            return None
        if scopes is None or "agent:invoke" not in scopes:
            return None
        if key.expires_at is not None and key.expires_at <= utc_now():
            return None
        return User(
            user_id=key.user_id,
            api_key_id=owner,
            auth_type=auth_type,
            scopes=scopes,
            tenant_id=key.tenant_id,
            account_id=key.owner_user_id,
        )


def get_current_user(request: Request) -> User | None:
    user = _authenticated(request)
    if (
        user is None
        or user.auth_type == "service"
        or not request.url.path.startswith(PANEL_CALL_ROUTES)
    ):
        return user
    from wotbot.panels.opening import through_panel

    return through_panel(request, user)


def _authenticated(request: Request) -> User | None:
    if get_settings().wotbot_delegation_file and request.headers.get("X-Delegated-Read"):
        from wotbot.auth.delegation import authenticate

        route = getattr(request.scope.get("route"), "path", "")
        if (request.method, route) not in {
            ("GET", "/api/things"),
            ("GET", "/api/things/{thing_id:path}"),
            ("POST", "/api/wot/runtime/read-property"),
            ("GET", "/api/panels"),
            ("POST", "/api/panels/embed"),
            # Sharing has no effect on devices. Who may share what is checked as usual.
            ("GET", "/api/thing-shares/{thing_id:path}"),
            ("PUT", "/api/thing-shares/{thing_id:path}"),
            ("GET", "/api/panels/{panel_id}/shares"),
            ("PUT", "/api/panels/{panel_id}/shares"),
        }:
            raise HTTPException(403, "Unsupported delegated operation")
        return authenticate(request, agent=False)
    if request.headers.get("X-WoTBot-Development") == "workspace":
        from wotbot.core.api_dependencies import require_internal_credential
        from wotbot.tenants.binding import TENANT_HEADER

        settings = getattr(request.app.state, "settings", None) or get_settings()
        if settings.sign_in_enabled or not request.headers.get(TENANT_HEADER):
            raise HTTPException(403, "Development workspace unavailable")
        require_internal_credential(request)
        from wotbot.tenants.context import InvalidTenantIdError, validate_tenant_id

        try:
            validate_tenant_id(request.headers[TENANT_HEADER])
        except InvalidTenantIdError as exc:
            raise HTTPException(422, str(exc)) from exc
        return User(
            user_id="development",
            role="admin",
            auth_type="development",
            tenant_id=request.headers[TENANT_HEADER],
            scopes=list(ROLE_SCOPES["admin"]),
        )
    service_user = _get_service_user(request)
    if service_user is not None:
        return service_user

    api_key_user = get_api_key_user(request)
    if api_key_user is not None:
        return api_key_user

    return None
