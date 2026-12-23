"""OpenID Connect relying party: authorization code flow with PKCE.

Only what sign-in needs: provider discovery, the authorization URL, the code
exchange, ID token verification and refreshing them during a session. Access
tokens from the provider are not used; after sign-in wotbot issues its own
session token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus, urlencode, urlsplit

import httpx
import jwt

from wotbot.core.settings import Settings

# Asymmetric algorithms only: never "none", and no HMAC with the client secret.
_ALGORITHMS = (
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
    "EdDSA",
)
_CACHE_SECONDS = 3600
_CLOCK_SKEW_SECONDS = 60
_TIMEOUT_SECONDS = 10.0
# Someone's request waits for this one, and can go on without the answer.
_REFRESH_TIMEOUT_SECONDS = 5.0


class OidcError(RuntimeError):
    """The provider could not be used or returned something unacceptable."""


class InvalidIdTokenError(OidcError):
    """The ID token failed verification."""


class LoginEndedError(OidcError):
    """The provider no longer accepts this login: the person has to sign in again."""


@dataclass(frozen=True)
class Tokens:
    id_token: str | None
    refresh_token: str | None


@dataclass(frozen=True)
class Provider:
    # As the discovery document spells it: ID tokens carry exactly this.
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None
    token_auth_methods: tuple[str, ...]
    # None when the provider does not list them, which is allowed.
    scopes: frozenset[str] | None


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def _signing_keys(document):
    try:
        return jwt.PyJWKSet.from_dict(document).keys
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as exc:
        raise OidcError("Invalid signing keys") from exc


def _tokens(response: httpx.Response) -> Tokens:
    try:
        document = response.json()
        values = [document.get(name) for name in ("id_token", "refresh_token")]
    except (ValueError, AttributeError) as exc:
        raise OidcError("Invalid token response") from exc
    return Tokens(*(value if isinstance(value, str) and value else None for value in values))


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return parsed.scheme + "://" + parsed.netloc


class OidcClient:
    def __init__(
        self,
        settings: Settings,
        *,
        provider_id: str = "legacy",
        additional_origins: list[str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self.issuer = settings.oidc_issuer
        self.provider_id = provider_id
        self.trust_email = settings.oidc_trust_email
        self.groups_claim = settings.oidc_groups_claim
        self.origins = {_origin(raw) for raw in [self.issuer, *(additional_origins or [])]}
        self.client_id = settings.oidc_client_id
        self.client_secret = settings.oidc_client_secret
        self.scopes = settings.oidc_scopes
        self.ui_origin = settings.public_ui_origin.rstrip("/")
        self.callback_path = "/api/auth/callback"
        if provider_id != "legacy":
            self.callback_path += "/" + provider_id
        self.redirect_uri = self.ui_origin + self.callback_path
        self.internal_url = settings.oidc_internal_issuer_url.rstrip("/")
        self._http = httpx.Client(transport=transport, timeout=_TIMEOUT_SECONDS)
        self._lock = threading.Lock()
        self._provider: tuple[float, Provider] | None = None
        self._keys: tuple[float, dict[str, Any]] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.issuer and self.client_id)

    # -- provider metadata ---------------------------------------------------------

    def _backchannel(self, url: str) -> str:
        base = self.issuer.rstrip("/")
        if self.internal_url and url.startswith(base + "/"):
            return self.internal_url + url[len(base) :]
        return url

    def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = self._http.get(self._backchannel(url))
            response.raise_for_status()
            document = response.json()
            if not isinstance(document, dict):
                raise ValueError()
            return document
        except (httpx.HTTPError, ValueError) as exc:
            raise OidcError(f"Could not read {url}: {exc}") from exc

    def provider(self) -> Provider:
        with self._lock:
            if self._provider and time.monotonic() - self._provider[0] < _CACHE_SECONDS:
                return self._provider[1]
        document = self._get_json(self.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if document.get("issuer") != self.issuer:
            raise OidcError("The provider's discovery document names a different issuer")
        try:
            for key in (
                "authorization_endpoint",
                "token_endpoint",
                "jwks_uri",
                "end_session_endpoint",
            ):
                if key == "end_session_endpoint" and not document.get(key):
                    continue
                endpoint = document[key]
                if not isinstance(endpoint, str) or "\\" in endpoint:
                    raise OidcError("Unexpected provider endpoint")
                # Keycloak with dynamic backchannel URLs advertises the
                # configured internal issuer directly for server-side requests.
                internal = (
                    key in {"token_endpoint", "jwks_uri"}
                    and self.internal_url
                    and endpoint.startswith(self.internal_url + "/")
                )
                if not internal and _origin(endpoint) not in self.origins:
                    raise OidcError("Unexpected provider endpoint")
            provider = Provider(
                issuer=str(document["issuer"]),
                authorization_endpoint=document["authorization_endpoint"],
                token_endpoint=document["token_endpoint"],
                jwks_uri=document["jwks_uri"],
                end_session_endpoint=document.get("end_session_endpoint"),
                token_auth_methods=tuple(
                    document.get("token_endpoint_auth_methods_supported")
                    or ("client_secret_basic",)
                ),
                scopes=(
                    frozenset(map(str, document["scopes_supported"]))
                    if isinstance(document.get("scopes_supported"), list)
                    else None
                ),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise OidcError(f"The provider's discovery document lacks {exc}") from exc
        with self._lock:
            self._provider = (time.monotonic(), provider)
        return provider

    def test_connection(self) -> list[str]:
        """Read the metadata and keys anew; returns configured scopes the provider lacks."""
        with self._lock:
            self._provider = self._keys = None
        provider = self.provider()
        keys = self._get_json(provider.jwks_uri)
        if not any(k.public_key_use in (None, "sig") for k in _signing_keys(keys)):
            raise OidcError("No signing keys")
        if provider.scopes is None:
            return []
        return [scope for scope in self.scopes.split() if scope not in provider.scopes]

    def _signing_key(self, kid: str | None) -> jwt.PyJWK:
        for refresh in (False, True):
            with self._lock:
                cached = self._keys
            if refresh or cached is None or time.monotonic() - cached[0] >= _CACHE_SECONDS:
                cached = (time.monotonic(), self._get_json(self.provider().jwks_uri))
                with self._lock:
                    self._keys = cached
            keys = [key for key in _signing_keys(cached[1]) if key.public_key_use in (None, "sig")]
            if kid is not None:
                matching = [key for key in keys if key.key_id == kid]
            else:  # without a key ID only a single key is unambiguous
                matching = keys if len(keys) == 1 else []
            if matching:
                return matching[0]
        raise InvalidIdTokenError("No matching signing key from the provider")

    # -- flow ----------------------------------------------------------------------

    def authorization_url(
        self, *, state: str, nonce: str, verifier: str, ui_origin: str | None = None
    ) -> str:
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": (ui_origin or self.ui_origin) + self.callback_path,
            "scope": self.scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
        }
        endpoint = self.provider().authorization_endpoint
        separator = "&" if "?" in endpoint else "?"
        return endpoint + separator + urlencode(query)

    def exchange_code(self, code: str, verifier: str, *, ui_origin: str | None = None) -> Tokens:
        """Redeem the authorization code; the result always has an ID token."""
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": (ui_origin or self.ui_origin) + self.callback_path,
            "client_id": self.client_id,
            "code_verifier": verifier,
        }
        response = self._token_request(data)
        if response.status_code != 200:
            raise OidcError(f"The provider refused the code ({response.status_code})")
        tokens = _tokens(response)
        if tokens.id_token is None:
            raise OidcError("The provider returned no ID token")
        return tokens

    def refresh(self, refresh_token: str) -> Tokens:
        """Ask whether a login still stands; raises ``LoginEndedError`` if not.

        Any other error says nothing about the person. Providers may leave out
        the ID token, and the new refresh token if the old one stays valid.
        """
        response = self._token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
            },
            timeout=_REFRESH_TIMEOUT_SECONDS,
        )
        if response.status_code == 200:
            return _tokens(response)
        try:
            error = response.json().get("error")
        except (ValueError, AttributeError):
            error = None
        # RFC 6749 says invalid_grant; Dex says invalid_request about the token.
        if response.status_code == 400 and error in ("invalid_grant", "invalid_request"):
            raise LoginEndedError(f"The provider ended this login ({error})")
        raise OidcError(f"The provider did not refresh a login ({response.status_code}, {error!r})")

    def _token_request(
        self, data: dict[str, str], *, timeout: float = _TIMEOUT_SECONDS
    ) -> httpx.Response:
        provider = self.provider()
        auth = None
        if self.client_secret:
            if "client_secret_basic" in provider.token_auth_methods:
                # Form-encoded first (RFC 6749, section 2.3.1): the provider decodes them.
                auth = (quote_plus(self.client_id), quote_plus(self.client_secret))
            else:
                data["client_secret"] = self.client_secret
        try:
            return self._http.post(
                self._backchannel(provider.token_endpoint),
                data=data,
                auth=auth or httpx.USE_CLIENT_DEFAULT,
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise OidcError(f"The token request failed: {exc}") from exc

    def verify_id_token(self, id_token: str, *, nonce: str | None) -> dict[str, Any]:
        """The claims of a valid ID token; ``nonce`` is None for a refreshed one."""
        try:
            header = jwt.get_unverified_header(id_token)
            if header.get("alg") not in _ALGORITHMS:
                raise InvalidIdTokenError(f"Unacceptable signing algorithm {header.get('alg')!r}")
            key = self._signing_key(header.get("kid"))
            claims = jwt.decode(
                id_token,
                key=key,
                algorithms=[header["alg"]],
                audience=self.client_id,
                # Exact, as the provider names it (some end in "/").
                issuer=self.provider().issuer,
                leeway=_CLOCK_SKEW_SECONDS,
                options={"require": ["iss", "sub", "aud", "exp", "iat"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidIdTokenError(f"Invalid ID token: {exc}") from exc
        audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        if (len(audiences) > 1 or "azp" in claims) and claims.get("azp") != self.client_id:
            raise InvalidIdTokenError("Invalid ID token: azp does not name this client")
        if not isinstance(claims["sub"], str) or not claims["sub"].strip():
            raise InvalidIdTokenError("Invalid subject")
        if nonce is not None and not hmac.compare_digest(
            str(claims.get("nonce", "")).encode(), nonce.encode()
        ):
            raise InvalidIdTokenError("Invalid ID token: nonce mismatch")
        return claims

    def logout_url(self, *, ui_origin: str | None = None, routed: bool = False) -> str | None:
        """Where to end the provider session too, if it supports RP-initiated logout."""
        try:
            endpoint = self.provider().end_session_endpoint
        except OidcError:
            return None
        if not endpoint:
            return None
        target = (ui_origin or self.ui_origin) + ("/login?signedOut=1" if routed else "/login")
        query = urlencode({"client_id": self.client_id, "post_logout_redirect_uri": target})
        return endpoint + ("&" if "?" in endpoint else "?") + query
