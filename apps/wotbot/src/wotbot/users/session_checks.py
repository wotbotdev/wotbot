"""Asks the sign-in provider, while someone works, whether they still may.

A session holds the provider's refresh token. When a request arrives and the
last answer is older than ``CHECK_EVERY``, that request redeems the token:

* The provider accepts: the session goes on, and what the login says about
  groups and the tenant's join rule is taken over, as at a sign-in.
* The provider refuses, or the join rule is no longer met: the session ends.
* No answer: the session goes on for ``KEEP_WITHOUT_ANSWER`` after the last
  one. Then requests are refused until the provider answers again.

A refresh token may be good for one use only, so one request asks and leaves a
claim in the row. The others go on meanwhile, or wait if the last answer is too
old. No database connection is held while the provider is asked.

Sessions without a refresh token are not checked and simply expire.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from wotbot.core.time import utc_now
from wotbot.tenants.context import all_tenants_scope, tenant_scope
from wotbot.users.login import LoginError, apply_login, destination, resume_jobs
from wotbot.users.models import UserAccount, UserSession
from wotbot.users.oidc import InvalidIdTokenError, LoginEndedError, OidcClient, OidcError
from wotbot.users.providers import registry
from wotbot.users.sealing import SealError, seal, unseal
from wotbot.users.store import CHECK_EVERY

logger = logging.getLogger(__name__)

KEEP_WITHOUT_ANSWER = timedelta(hours=1)
RETRY_AFTER = timedelta(minutes=1)
# Longer than the provider's timeouts together. After that the claim is void,
# so a process that died while asking does not block the session.
_CLAIM_FOR = timedelta(seconds=30)
_POLL_SECONDS = 0.1

Factory = sessionmaker[Session]


def is_confirmed(stored: UserSession, now: datetime | None = None) -> bool:
    """Whether the provider's last answer is recent enough to rely on."""
    if stored.refresh_token is None or stored.checked_at is None:
        return True
    return stored.checked_at > (now or utc_now()) - KEEP_WITHOUT_ANSWER


def needs_check(stored: UserSession) -> bool:
    return (
        stored.refresh_token is not None
        and stored.next_check_at is not None
        and stored.next_check_at <= utc_now()
    )


def check_session(sessions: Factory, token: str, stored: UserSession) -> bool:
    """Whether the session goes on; asks the provider unless another request does.

    Blocks, so call it from a worker thread. What an answer changes is in the
    database afterwards: read the account again.
    """
    sealed = _claim(sessions, stored.id)
    if sealed is not None:
        _ask(sessions, token, stored, sealed)
    elif is_confirmed(stored):
        return True
    return _answer(sessions, stored.id)


def _claim(sessions: Factory, session_id: str) -> bytes | None:
    """The refresh token, for the one request that may redeem it now."""
    now = utc_now()
    with sessions() as session:
        sealed = session.scalar(
            update(UserSession)
            .where(
                UserSession.id == session_id,
                UserSession.next_check_at <= now,
                or_(UserSession.checking_until.is_(None), UserSession.checking_until <= now),
            )
            .values(checking_until=now + _CLAIM_FOR)
            .returning(UserSession.refresh_token)
        )
        session.commit()
    return sealed


def _answer(sessions: Factory, session_id: str) -> bool:
    """Wait until nobody is asking any more; whether the session then goes on."""
    while True:
        with sessions() as session:
            stored = session.get(UserSession, session_id)
        if stored is None:
            return False
        now = utc_now()
        if stored.checking_until is None or stored.checking_until <= now:
            return is_confirmed(stored, now)
        time.sleep(_POLL_SECONDS)


def _ask(sessions: Factory, token: str, stored: UserSession, sealed: bytes) -> None:
    client = registry().get(stored.provider_id)
    refresh_token = None
    try:
        if client is None:
            raise LoginEndedError("The sign-in provider is no longer configured")
        refresh_token = unseal(sealed, session_token=token, session_id=stored.id)
        tokens = client.refresh(refresh_token)
        refresh_token = tokens.refresh_token or refresh_token
        claims = client.verify_id_token(tokens.id_token, nonce=None) if tokens.id_token else None
        _accept(sessions, stored, claims, client)
    except (LoginEndedError, InvalidIdTokenError, LoginError, SealError) as exc:
        logger.info("Session of user %s ended: %s", stored.user_id, exc)
        _end(sessions, stored.id)
    except OidcError as exc:
        logger.warning("Could not check a session with %s: %s", stored.provider_id, exc)
        _finish(sessions, token, stored.id, refresh_token, answered=False)
    except Exception:
        # Not the provider's fault, but the token may be spent: keep the new one.
        _finish(sessions, token, stored.id, refresh_token, answered=False)
        raise
    else:
        _finish(sessions, token, stored.id, refresh_token, answered=True)


def _accept(
    sessions: Factory, stored: UserSession, claims: dict | None, client: OidcClient
) -> None:
    """Take over what the provider says now; raises if the person may not stay."""
    tenant_id = stored.tenant_id
    with tenant_scope(tenant_id) if tenant_id else all_tenants_scope(), sessions() as session:
        # Locked as at a sign-in: no change of provider, rule or account meanwhile.
        if destination(session, tenant_id, lock=True) is not client:
            raise LoginError(403, "The sign-in provider changed.")
        account = session.scalar(
            select(UserAccount).where(UserAccount.id == stored.user_id).with_for_update()
        )
        if account is None or not account.is_active:
            raise LoginError(403, "There is no active account for this login.")
        if claims is None:
            return  # still signed in there, but nothing about groups or the rule
        if (claims["iss"], claims["sub"]) != (account.oidc_issuer, account.oidc_subject):
            raise LoginError(403, "The provider answered for someone else.")
        was_paused = account.is_paused
        stays = apply_login(session, account, claims, client)
        session.commit()  # also when they may not stay: that ends all their sessions
        if not stays:
            raise LoginError(403, "This login does not meet the tenant's rule for joining.")
        if was_paused:
            resume_jobs(session, account)


def _finish(
    sessions: Factory, token: str, session_id: str, refresh_token: str | None, *, answered: bool
) -> None:
    now = utc_now()
    values: dict = {
        "checking_until": None,
        "next_check_at": now + (CHECK_EVERY if answered else RETRY_AFTER),
    }
    if answered:
        values["checked_at"] = now
    if refresh_token is not None:
        values["refresh_token"] = seal(refresh_token, session_token=token, session_id=session_id)
    with sessions() as session:
        session.execute(update(UserSession).where(UserSession.id == session_id).values(**values))
        session.commit()


def _end(sessions: Factory, session_id: str) -> None:
    with sessions() as session:
        session.execute(delete(UserSession).where(UserSession.id == session_id))
        session.commit()
