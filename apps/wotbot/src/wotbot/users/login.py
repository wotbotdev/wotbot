"""An OIDC login has exactly one destination, fixed before leaving the UI."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.core.config import get_settings
from wotbot.core.time import utc_now
from wotbot.tenants.context import all_tenants_scope, tenant_scope
from wotbot.tenants.models import Tenant
from wotbot.tenants.routing import BrowserRoute
from wotbot.users.claims import claim_values, describe_claims, may_join
from wotbot.users.groups import sync_login_groups
from wotbot.users.roles import platform_admin_emails
from wotbot.users.models import LoginAttempt, UserAccount
from wotbot.users.oidc import OidcClient, new_secret
from wotbot.users.providers import provider_version, registry
from wotbot.users.store import (
    UserConflictError,
    create_session,
    create_user,
    delete_sessions_for,
)

LOGIN_ATTEMPT_TTL = timedelta(minutes=10)


class LoginError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _state_hash(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def destination(session: Session, tenant_id: str | None, *, lock=False) -> OidcClient:
    name = get_settings().wotbot_platform_oidc_provider
    if tenant_id is not None:
        tenant = session.get(
            Tenant,
            tenant_id,
            with_for_update={"read": True} if lock else None,
            populate_existing=True,
        )
        if not tenant or tenant.status != "active" or not tenant.oidc_provider:
            raise LoginError(403, "Sign-in unavailable")
        name = tenant.oidc_provider
    client = registry().get(name)
    if not client:
        raise LoginError(403, "Sign-in unavailable")
    return client


def start_login(
    session: Session,
    client: OidcClient,
    *,
    tenant_id: str | None,
    return_to: str = "/",
    probe: bool = False,
    route: BrowserRoute | None = None,
) -> tuple[str, str]:
    route = route or BrowserRoute(client.ui_origin)
    if not route.permits(tenant_id):
        raise LoginError(403, "Sign-in unavailable")
    state, nonce, verifier = new_secret(), new_secret(), new_secret()
    url = client.authorization_url(
        state=state, nonce=nonce, verifier=verifier, ui_origin=route.origin
    )
    now = utc_now()
    session.execute(delete(LoginAttempt).where(LoginAttempt.expires_at <= now))
    session.add(
        LoginAttempt(
            state_hash=_state_hash(state),
            nonce=nonce,
            code_verifier=verifier,
            return_to=return_to,
            expires_at=now + LOGIN_ATTEMPT_TTL,
            tenant_id=tenant_id,
            provider_id=client.provider_id,
            ui_origin=route.origin,
            provider_version=provider_version(client),
            probe=probe,
        )
    )
    session.commit()
    return url, state


def finish_login(
    session: Session,
    *,
    code: str,
    state: str,
    provider_id: str,
    issuer: str | None,
    route: BrowserRoute,
) -> dict[str, Any]:
    attempt = session.scalar(
        delete(LoginAttempt)
        .where(LoginAttempt.state_hash == _state_hash(state))
        .returning(LoginAttempt)
    )
    session.commit()
    if attempt is None or attempt.expires_at <= utc_now():
        raise LoginError(400, "Expired or unknown sign-in")
    tenant_id = attempt.tenant_id
    client = registry().get(provider_id)
    if (
        attempt.ui_origin != route.origin
        or not route.permits(tenant_id)
        or client is None
        or provider_id != attempt.provider_id
        or provider_version(client) != attempt.provider_version
        or (issuer is not None and issuer != client.issuer)
    ):
        raise LoginError(400, "Unexpected sign-in provider")
    if not attempt.probe and destination(session, tenant_id) is not client:
        raise LoginError(400, "Sign-in provider changed")
    session.commit()
    tokens = client.exchange_code(code, attempt.code_verifier, ui_origin=attempt.ui_origin)
    claims = client.verify_id_token(tokens.id_token or "", nonce=attempt.nonce)
    if attempt.probe:
        # A test started by a platform admin, who sees what arrived. Never issue a session.
        received = describe_claims(claims, client.groups_claim, trust_email=client.trust_email)
        received["checked_in_sessions"] = tokens.refresh_token is not None
        return {"probe": True, "provider_id": provider_id, "received": received}
    if destination(session, tenant_id, lock=True) is not client:
        raise LoginError(400, "Sign-in provider changed")
    try:
        with tenant_scope(tenant_id) if tenant_id else all_tenants_scope():
            account = match_account(session, claims, tenant_id, client, attempt)
            if account is None or not account.is_active:
                raise LoginError(403, "There is no active account for this login.")
            was_paused = account.is_paused
            if not apply_login(session, account, claims, client):
                # Keep what that changed: this person is signed out everywhere.
                session.commit()
                raise LoginError(403, "This login does not meet the tenant's rule for joining.")
            account.last_login_at = utc_now()
            account.updated_at = account.last_login_at
            token, expires_at = create_session(
                session,
                account.id,
                ttl=timedelta(hours=get_settings().session_ttl_hours),
                ui_origin=attempt.ui_origin,
                refresh_token=tokens.refresh_token,
            )
            session.commit()
            if was_paused:
                resume_jobs(session, account)
    except (UserConflictError, IntegrityError) as exc:
        session.rollback()
        raise LoginError(403, "Could not bind this account") from exc
    return {
        "session_token": token,
        "expires_at": expires_at.isoformat(),
        "return_to": attempt.return_to,
        "user": {
            "id": account.id,
            "tenant_id": account.tenant_id,
            "email": account.email,
            "display_name": account.display_name,
            "role": account.role,
        },
    }


def _join_rule(session: Session, tenant_id: str | None) -> dict[str, str] | None:
    tenant = session.get(Tenant, tenant_id) if tenant_id else None
    return tenant.join_rule if tenant else None


def apply_login(
    session: Session, account: UserAccount, claims: dict[str, Any], client: OidcClient
) -> bool:
    """Take over what the login says about an account; False if it may not stay.

    Invited people stay until an admin removes them. Those who joined by the
    tenant's rule have to keep meeting it; otherwise their sessions and their
    memberships from the login end, and their API keys and jobs pause.
    """
    if account.tenant_id is None:
        return True
    rule = _join_rule(session, account.tenant_id)
    stays = (
        not account.joined_automatically
        or rule is None
        or may_join(rule, claims, client.groups_claim)
    )
    if not stays:
        delete_sessions_for(session, account.id)
    account.login_confirmed_at = utc_now() if stays else None
    # Memberships are for those who manage Things to change; here the provider decides.
    with actor_scope(OPERATOR):
        session.flush()
        groups = claim_values(claims, client.groups_claim) if stays else []
        sync_login_groups(session, account.id, groups)
    return stays


def resume_jobs(session: Session, account: UserAccount) -> None:
    """Have event jobs subscribe again that were left out while the account was paused.

    They subscribe only when WoTBot starts or a tenant changes, so ask for the
    latter. In a transaction of its own: the sign-in holds a shared lock on the
    tenant, as may others that wait for the same.
    """
    from wotbot.api_keys.models import ApiKey
    from wotbot.jobs.db import JobRecord

    keys = select(ApiKey.id).where(ApiKey.owner_user_id == account.id)
    waiting = session.scalar(
        select(JobRecord.id)
        .where(
            JobRecord.enabled.is_(True),
            JobRecord.trigger_kind == "event",
            or_(JobRecord.owner_user_id == account.id, JobRecord.owner_api_key_id.in_(keys)),
        )
        .limit(1)
    )
    session.commit()
    if waiting is not None:
        session.execute(
            update(Tenant).where(Tenant.id == account.tenant_id).values(reconcile_id=new_secret())
        )
        session.commit()


def match_account(
    session: Session,
    claims: dict[str, Any],
    tenant_id: str | None,
    client: OidcClient,
    attempt: LoginAttempt,
) -> UserAccount | None:
    issuer, subject = claims["iss"], claims["sub"]
    email = str(claims.get("email") or "").strip().lower()
    verified = claims.get("email_verified") is True or client.trust_email
    name = str(claims.get("name") or claims.get("preferred_username") or "").strip()[:128]
    admins = platform_admin_emails(get_settings())
    # The platform uses an unrestricted database context to read NULL-tenant
    # accounts. Always include the destination predicate, including for NULL.
    accounts = select(UserAccount).where(UserAccount.tenant_id == tenant_id).with_for_update()
    account = session.scalar(
        accounts.where(UserAccount.oidc_issuer == issuer, UserAccount.oidc_subject == subject)
    )
    if account is not None and account.oidc_provider != client.provider_id:
        return None
    if account is None and email and verified:
        account = session.scalar(
            accounts.where(UserAccount.email == email, UserAccount.oidc_subject.is_(None))
        )
        if account and account.updated_at > attempt.expires_at - LOGIN_ATTEMPT_TTL:
            return None
        if account is None and tenant_id is None and email in admins:
            account = create_user(session, email=email, role="platform_admin", display_name=name)
        rule = _join_rule(session, tenant_id) if account is None else None
        if rule and may_join(rule, claims, client.groups_claim):
            # Refused (UserConflictError) if the address already has an account.
            account = create_user(session, email=email, role="member", display_name=name)
            account.joined_automatically = True
        if account:
            account.oidc_provider, account.oidc_issuer, account.oidc_subject = (
                client.provider_id,
                issuer,
                subject,
            )
    if not account or (tenant_id is None) != (account.email in admins):
        return None
    if not account.display_name and name:
        account.display_name = name
    return account
