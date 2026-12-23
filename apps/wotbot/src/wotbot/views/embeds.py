"""Short-lived read-only frames for a signed-in user of a delegated host."""

import hashlib
import hmac
import re
import secrets
from functools import lru_cache

from fastapi import HTTPException
from pydantic import BaseModel
from redis import Redis, RedisError

from wotbot.core.config import get_settings
from wotbot.core.time import utc_now
from wotbot.panels.service import PanelService
from wotbot.views.tokens import signing_key

EMBED_PREFIX = "wbv_embed_"
_TOKEN = re.compile(r"wbv_embed_[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}")
_LIFETIME = 120


class Embed(BaseModel):
    tenant_id: str
    account_id: str
    panel_id: str
    version_id: str


@lru_cache
def _client(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True, socket_timeout=3, socket_connect_timeout=3)


def _key(settings, token: str) -> str | None:
    secret = signing_key(settings)
    if not secret or not settings.wotbot_delegation_file or not _TOKEN.fullmatch(token):
        return None
    # Keep bearer credentials out of Redis. Signing-key rotation invalidates frames too.
    return "wotbot:embed:" + hmac.new(secret, token.encode(), hashlib.sha256).hexdigest()


def read_embed(settings, token: str) -> Embed | None:
    key = _key(settings, token)
    if not key:
        return None
    try:
        value = _client(settings.redis_url).get(key)
        return Embed.model_validate_json(value) if value else None
    except (RedisError, ValueError):
        return None


def open_embed(session, user, panel_id: str, token: str | None, expiry: int) -> dict:
    settings = get_settings()
    panels = PanelService(session)
    panels.get_panel(panel_id)  # Check current ownership, including on renewal.
    now = int(utc_now().timestamp())
    if expiry <= now:
        raise HTTPException(401, "Sign in again")
    until = min(expiry, now + _LIFETIME)
    client = _client(settings.redis_url)
    try:
        if token is None:
            version_id = panels.latest_version_id(panel_id)
            if not version_id:
                raise HTTPException(404, "Panel version not found")
            grant = Embed(
                tenant_id=user.tenant_id,
                account_id=user.account_id,
                panel_id=panel_id,
                version_id=version_id,
            )
            token = f"{EMBED_PREFIX}{secrets.token_urlsafe(32)}.{secrets.token_urlsafe(32)}"
            key = _key(settings, token)
            if not key:
                raise HTTPException(503, "Embedded views unavailable")
            client.set(key, grant.model_dump_json(), exat=until)
        else:
            grant = read_embed(settings, token)
            if not grant or (grant.tenant_id, grant.account_id, grant.panel_id) != (
                user.tenant_id,
                user.account_id,
                panel_id,
            ):
                raise HTTPException(410, "Panel view expired")
            # Never recreate a grant that expired between the check and renewal.
            if not client.expireat(_key(settings, token), until):
                raise HTTPException(410, "Panel view expired")
    except RedisError:
        raise HTTPException(503, "Embedded views unavailable") from None
    return {"token": token, "expiresIn": until - now}
