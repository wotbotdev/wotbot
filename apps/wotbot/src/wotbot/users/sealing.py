"""Encrypts a session's refresh token with a key only the signed-in person has.

The key is derived from the session token. The database stores just the hash of
that token, so neither the database nor a backup of it is enough to use the
refresh token.
"""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_NONCE_BYTES = 12


class SealError(ValueError):
    """The value was sealed for another session, or it was changed."""


def _cipher(session_token: str) -> AESGCM:
    # The session token is 256 random bits, so it needs no slow password hash.
    key = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"wotbot refresh token")
    return AESGCM(key.derive(session_token.encode("utf-8")))


def seal(value: str, *, session_token: str, session_id: str) -> bytes:
    nonce = os.urandom(_NONCE_BYTES)
    return nonce + _cipher(session_token).encrypt(
        nonce, value.encode("utf-8"), session_id.encode("utf-8")
    )


def unseal(sealed: bytes, *, session_token: str, session_id: str) -> str:
    nonce, encrypted = sealed[:_NONCE_BYTES], sealed[_NONCE_BYTES:]
    try:
        value = _cipher(session_token).decrypt(nonce, encrypted, session_id.encode("utf-8"))
    except (InvalidTag, ValueError) as exc:
        raise SealError("Cannot unseal this refresh token") from exc
    return value.decode("utf-8")
