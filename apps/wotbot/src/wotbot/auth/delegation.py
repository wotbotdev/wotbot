"""Optional OIDC workspace for a host application and its delegated MCP client."""

from __future__ import annotations

import hashlib
import time
from functools import lru_cache
from pathlib import Path

import jwt
import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from wotbot.api_keys.models import ApiKey
from wotbot.api_keys.store import create_api_key
from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.auth.providers import get_agent_principal, principal_for_account
from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory
from wotbot.core.scopes import ROLE_SCOPES
from wotbot.tenants.context import tenant_scope
from wotbot.tenants.store import create_tenant, get_tenant
from wotbot.users.groups import create_group, link_group_admins, list_groups
from wotbot.users.models import UserAccount
from wotbot.users.oidc import _CLOCK_SKEW_SECONDS, OidcError
from wotbot.users.providers import ProviderId
from wotbot.users.store import UserConflictError, create_user


class Workspace(BaseModel):
    model_config = ConfigDict(extra="forbid", str_min_length=1)
    tenant_id: ProviderId
    title: str
    audience: str
    agent_client: str
    required_role: str
    admin_role: str
    groups: dict[str, str | None]
    tools: list[str] = Field(min_length=1)

    def admits(self, claims):
        roles = claims.get("realm_roles")
        return (
            claims.get("tenant_id") == self.tenant_id
            and isinstance(roles, list)
            and self.required_role in roles
            and isinstance(claims.get("groups"), list)
            and all(isinstance(group, str) for group in claims["groups"])
        )


@lru_cache
def read_workspace(path: str) -> Workspace:
    return Workspace.model_validate(yaml.safe_load(Path(path).read_text()))


def workspace(tenant_id):
    path = get_settings().wotbot_delegation_file
    if path and tenant_id and read_workspace(path).tenant_id == tenant_id:
        return read_workspace(path)
    return None


def provision():
    settings = get_settings()
    config = read_workspace(settings.wotbot_delegation_file)
    if not settings.sign_in_enabled or not settings.mcp_enabled or not settings.oidc_issuer:
        raise RuntimeError("Delegation requires MCP and the deployment OIDC client")
    if config.agent_client == settings.oidc_client_id or config.required_role == config.admin_role:
        raise RuntimeError("Delegation requires distinct clients and roles")
    with (
        tenant_scope(config.tenant_id),
        actor_scope(OPERATOR),
        get_session_factory().begin() as session,
    ):
        tenant = get_tenant(session, config.tenant_id)
        rule = {"claim": "realm_roles", "value": config.required_role}
        if not tenant:
            create_tenant(
                session,
                tenant_id=config.tenant_id,
                title=config.title,
                oidc_provider="legacy",
                join_rule=rule,
            )
        elif tenant.oidc_provider != "legacy" or tenant.join_rule != rule:
            raise RuntimeError("Existing tenant has a different identity policy")
        linked = {group.login_group: group for group in list_groups(session)}
        for path, admins in config.groups.items():
            if path in linked:
                if linked[path].admin_login_group != admins:
                    raise RuntimeError(f"Different admin group for {path}")
                continue
            group = create_group(session, name=path.strip("/"), login_group=path)
            if admins:
                link_group_admins(session, group, admins)


def subject_account(session, claims, config, client):
    """No email linking. Access tokens may have only the provider's immutable subject."""
    if (
        client.provider_id != "legacy"
        or claims["iss"] != client.issuer
        or claims.get("tenant_id") != config.tenant_id
    ):
        return None
    subject = claims["sub"]
    # A browser's first page can start several parallel reads before an
    # account exists. Serialize those first inserts as well as key creation.
    label = hashlib.sha256(f"{client.issuer}\0{subject}".encode()).hexdigest()
    session.execute(
        text("select pg_advisory_xact_lock(:lock_id)"), {"lock_id": int(label[:15], 16)}
    )
    name = str(claims.get("name") or claims.get("preferred_username") or "")[:128]
    account = session.scalar(
        select(UserAccount)
        .where(
            UserAccount.tenant_id == config.tenant_id,
            UserAccount.oidc_issuer == client.issuer,
            UserAccount.oidc_subject == subject,
        )
        .with_for_update()
    )
    if account is None:
        if not config.admits(claims):
            return None
        # Internal, non-deliverable label for the required, unique email column.
        account = create_user(session, email=f"{label}@oidc.invalid", role="member")
        account.oidc_provider = client.provider_id
        account.oidc_issuer = client.issuer
        account.oidc_subject = subject
        account.joined_automatically = True
    if account.oidc_provider != client.provider_id or not account.joined_automatically:
        return None
    if name and (claims.get("name") or not account.display_name):
        account.display_name = name
    return account


def _agent_owner(session, account):
    # Existing task, panel and view ownership stays bound to a revocable personal
    # key. Its random secret is discarded. Revocation must never recreate it.
    identity = f"oidc:{account.id}"
    key = session.scalar(
        select(ApiKey).where(
            ApiKey.owner_user_id == account.id,
            ApiKey.tenant_id == account.tenant_id,
            ApiKey.user_id == identity,
        )
    )
    if key is None:
        key, _ = create_api_key(
            session,
            user_id=identity,
            name="Delegated MCP",
            tenant_id=account.tenant_id,
            owner_user_id=account.id,
            commit=False,
            scopes=[*ROLE_SCOPES["member"], "things:write"],
        )
    return key.id


def verify(token, config, client, *, agent):
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise jwt.InvalidTokenError()
        claims = jwt.decode(
            token,
            client._signing_key(header["kid"]),
            algorithms=["RS256"],
            issuer=client.issuer,
            audience=config.audience,
            leeway=_CLOCK_SKEW_SECONDS,
            options={"require": ["iss", "aud", "exp", "iat", "sub"]},
        )
        # The leeway is for tokens from a clock ahead of ours, not for expired
        # ones: panel grants end with the token.
        if int(claims["exp"]) <= time.time():
            raise jwt.ExpiredSignatureError("Signature has expired")
    except (jwt.PyJWTError, OidcError) as exc:
        raise HTTPException(401, "Invalid access token") from exc
    expected = config.agent_client if agent else client.client_id
    if claims.get("typ") != "Bearer" or claims.get("azp") != expected or not claims["sub"]:
        raise HTTPException(403, "Invalid delegated client")
    if claims.get("tenant_id") != config.tenant_id:
        raise HTTPException(403, "Workspace access denied")
    return claims


def authenticate(request, *, agent):
    from wotbot.users.login import LoginError, apply_login, destination

    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or request.headers.get("X-WoTBot-Tenant"):
        raise HTTPException(401, "Access token required")
    config = read_workspace(get_settings().wotbot_delegation_file)
    tenant = config.tenant_id
    with tenant_scope(tenant):
        try:
            with get_session_factory()() as session:
                client = destination(session, tenant)
                session.commit()
                claims = verify(auth[7:], config, client, agent=agent)
                if destination(session, tenant, lock=True) is not client:
                    raise HTTPException(403, "Provider changed")
                account = subject_account(session, claims, config, client)
                if not account or not account.is_active:
                    raise HTTPException(403, "Account unavailable")
                if not apply_login(session, account, claims, client):
                    # Preserve removal of login groups, sessions and key access.
                    session.commit()
                    raise HTTPException(403, "Workspace access denied")
                if agent:
                    owner = _agent_owner(session, account)
                else:
                    principal = principal_for_account(session, account)
                    if hasattr(request, "state"):
                        request.state.delegated_expiry = int(claims["exp"])
                session.commit()
        except (LoginError, UserConflictError, IntegrityError) as exc:
            raise HTTPException(403, "Account unavailable") from exc
        if agent:
            principal = get_agent_principal(owner)
            if not principal:
                raise HTTPException(403, "Delegation revoked")
        return principal
