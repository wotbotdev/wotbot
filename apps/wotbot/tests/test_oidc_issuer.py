"""ID tokens are checked against the issuer exactly as the provider names it."""

from __future__ import annotations

import base64
import json
import time
from urllib.parse import unquote_plus

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from wotbot.core.settings import Settings
from wotbot.users.oidc import InvalidIdTokenError, OidcClient

# Like Auth0: the issuer ends in a slash, and so does every token's iss.
ISSUER = "https://acme.example.org/"


def _client(key) -> OidcClient:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://acme.example.org/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": ISSUER + "authorize",
                    "token_endpoint": ISSUER + "oauth/token",
                    "jwks_uri": ISSUER + ".well-known/jwks.json",
                },
            )
        if url == ISSUER + ".well-known/jwks.json":
            jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
            jwk.update(kid="k1", use="sig", alg="RS256")
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(404)

    settings = Settings(
        _env_file=None, oidc_issuer=ISSUER, oidc_client_id="ui", oidc_client_secret="s"
    )
    return OidcClient(settings, transport=httpx.MockTransport(handler))


def _token(key, iss: str) -> str:
    now = int(time.time())
    claims = {"iss": iss, "aud": "ui", "sub": "u1", "iat": now, "exp": now + 300, "nonce": "n"}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def test_issuers_ending_in_a_slash_are_accepted_exactly():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = _client(key)

    assert client.verify_id_token(_token(key, ISSUER), nonce="n")["sub"] == "u1"
    with pytest.raises(InvalidIdTokenError):
        client.verify_id_token(_token(key, ISSUER.rstrip("/")), nonce="n")


def test_client_credentials_are_form_encoded_for_http_basic():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            sent.append(request.headers["Authorization"])
            return httpx.Response(200, json={"id_token": "token"})
        return httpx.Response(
            200,
            json={
                "issuer": ISSUER,
                "authorization_endpoint": ISSUER + "authorize",
                "token_endpoint": ISSUER + "oauth/token",
                "jwks_uri": ISSUER + ".well-known/jwks.json",
            },
        )

    settings = Settings(
        _env_file=None,
        oidc_issuer=ISSUER,
        oidc_client_id="https://wotbot.example.org",
        oidc_client_secret="50%25+a b:c~d",
    )
    client = OidcClient(settings, transport=httpx.MockTransport(handler))
    assert client.exchange_code("code", "verifier").id_token == "token"

    # As a provider reads it: split at the first colon, then form-decode.
    scheme, _, encoded = sent[0].partition(" ")
    user, _, secret = base64.b64decode(encoded).decode().partition(":")
    assert scheme == "Basic"
    assert (unquote_plus(user), unquote_plus(secret)) == (
        "https://wotbot.example.org",
        "50%25+a b:c~d",
    )


def test_dynamic_backchannel_is_limited_to_internal_issuer_and_server_endpoints():
    from wotbot.users.oidc import OidcError

    internal = "http://keycloak:8080/realms/host"
    document = {
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "authorize",
        "token_endpoint": internal + "/token",
        "jwks_uri": internal + "/certs",
    }
    settings = Settings(_env_file=None, oidc_issuer=ISSUER, oidc_internal_issuer_url=internal)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=document))
    assert (
        OidcClient(settings, transport=transport).provider().token_endpoint == internal + "/token"
    )
    for field, url in [
        ("authorization_endpoint", internal + "/auth"),
        ("end_session_endpoint", internal + "/logout"),
        ("jwks_uri", internal + "-other/certs"),
    ]:
        original = document.copy()
        document[field] = url
        with pytest.raises(OidcError):
            OidcClient(settings, transport=transport).provider()
        document = original
