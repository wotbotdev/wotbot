import secrets

from fastapi import Request

from wotbot.api_keys import hash_api_key, lookup_api_key_by_hash, touch_last_used
from wotbot.auth.models import User
from wotbot.auth.run_tokens import RUN_TOKEN_PREFIX, RUN_TOKEN_ROUTES, resolve_run_token
from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory
from wotbot.core.scopes import ROLE_SCOPES, SERVICE_SCOPES
from wotbot.core.time import utc_now
from wotbot.tenants.models import Tenant
from wotbot.users.models import UserAccount
from wotbot.users.roles import current_role
from wotbot.tenants.routing import BrowserRoute, browser_route
from wotbot.users.store import SESSION_TOKEN_PREFIX, get_account, resolve_session

SERVICE_NAME_HEADER = "X-Registry-Service"
SERVICE_TOKEN_HEADER = "X-Registry-Service-Token"


def _service_token_for(settings, service_name: str) -> str | None:
    if service_name == "wot_runtime":
        return settings.WOT_RUNTIME_REGISTRY_TOKEN
    if service_name == "virtual_servient":
        return settings.VIRTUAL_SERVIENT_REGISTRY_TOKEN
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
    return get_api_key_user_from_token(token, session_factory=session_factory)


def principal_for_account(account: UserAccount) -> User:
    role = current_role(account)
    return User(
        user_id=account.id,
        email=account.email,
        preferred_username=account.display_name or account.email,
        scopes=list(ROLE_SCOPES[role]),
        auth_type="session",
        tenant_id=account.tenant_id,
        account_id=account.id,
        role=role,
    )


def get_account_principal(user_id: str, *, session_factory=None) -> User | None:
    """A user account's current principal; None if it was deleted or deactivated."""
    with (session_factory or get_session_factory())() as session:
        account = get_account(session, user_id)
        if account is None or not account.is_active or not _active(session, account.tenant_id):
            return None
        return principal_for_account(account)


def get_session_user_from_token(
    token: str, *, session_factory=None, route: BrowserRoute | None = None
) -> User | None:
    with (session_factory or get_session_factory())() as session:
        account = resolve_session(session, token, route=route)
        return (
            principal_for_account(account)
            if account is not None and _account_active(session, account)
            else None
        )


def _account_active(session, account: UserAccount) -> bool:
    if account.tenant_id is None:
        return current_role(account) == "platform_admin"
    return _active(session, account.tenant_id)


def _active(session, tenant_id: str | None) -> bool:
    if tenant_id is None:
        return False
    row = session.get(Tenant, tenant_id)
    return row is not None and row.status == "active"


def _owner_scopes(
    session, owner_user_id: str | None, scopes: list[str], tenant_id: str | None
) -> list[str] | None:
    """Cap a key's scopes by its owner's current role; None if the owner is gone."""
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
    allowed = set(ROLE_SCOPES[current_role(owner)])
    return [scope for scope in scopes if scope in allowed]


def get_api_key_user_from_token(token: str, *, session_factory=None) -> User | None:
    """Resolve a live API key, retaining its identity independently of its user."""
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
        scopes = _owner_scopes(session, key.owner_user_id, list(key.scopes or []), key.tenant_id)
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
    if request.headers.get("X-WoTBot-Development") == "workspace":
        from fastapi import HTTPException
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
