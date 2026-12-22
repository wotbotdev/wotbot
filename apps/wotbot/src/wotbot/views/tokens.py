"""Signed view tokens: an API key and one of its artifacts (see ``views/service.py``)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json

VIEW_TOKEN_PREFIX = "wbv_"
# View tokens describe their view and reach its Things; nothing else accepts them.
VIEW_TOKEN_ROUTES = ("/api/views/", "/api/wot/runtime/")
_CONTEXT = b"wotbot view links v1"
_MAX_TOKEN = 1024


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def signing_key(settings) -> bytes | None:
    """The key view tokens are signed with, or None when view links are off.

    VIEW_SIGNING_KEY, or else one derived from INTERNAL_API_KEY. Changing it
    invalidates every view link at once.
    """
    secret = settings.view_signing_key or settings.internal_api_key
    if not secret:
        return None
    return hmac.new(secret.encode(), _CONTEXT, hashlib.sha256).digest()


def _signature(key: bytes, payload: str) -> str:
    return _b64(hmac.new(key, payload.encode(), hashlib.sha256).digest())


def issue_view_token(settings, *, owner: str, artifact_id: str) -> str | None:
    key = signing_key(settings)
    if key is None:
        return None
    payload = _b64(json.dumps([owner, artifact_id], separators=(",", ":")).encode())
    return f"{VIEW_TOKEN_PREFIX}{payload}.{_signature(key, payload)}"


def read_view_token(settings, token: str) -> tuple[str, str] | None:
    """The (owner, artifact ID) a genuine token names, or None."""
    key = signing_key(settings)
    if key is None or not token.startswith(VIEW_TOKEN_PREFIX) or len(token) > _MAX_TOKEN:
        return None
    payload, _, signature = token[len(VIEW_TOKEN_PREFIX) :].partition(".")
    if not hmac.compare_digest(signature, _signature(key, payload)):
        return None
    try:
        named = json.loads(_unb64(payload))
    except (ValueError, binascii.Error):
        return None
    if (
        not isinstance(named, list)
        or len(named) != 2
        or not all(isinstance(part, str) for part in named)
    ):
        return None
    return named[0], named[1]
