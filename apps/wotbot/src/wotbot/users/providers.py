"""Operator-owned OIDC clients. Only profile IDs are stored on tenants."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from wotbot.core.config import get_settings
from wotbot.core.settings import Settings
from wotbot.users.oidc import OidcClient

ProviderId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    issuer: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    client_secret_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    client_secret_file: str | None = None
    scopes: str = "openid email profile"
    trust_email: bool = False
    # The ID token claim that lists a person's groups; nested ones as in a.b.
    groups_claim: str = Field(default="groups", min_length=1)
    internal_issuer_url: str = ""
    additional_origins: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check(self):
        if self.client_secret_env and self.client_secret_file:
            raise ValueError("Choose one client secret source")
        if "openid" not in self.scopes.split():
            raise ValueError("Missing openid scope")
        for index, raw in enumerate(
            [self.issuer, self.internal_issuer_url, *self.additional_origins]
        ):
            if not raw:
                continue
            url = urlsplit(raw)
            if (
                not url.hostname
                or (index > 1 and url.path not in ("", "/"))
                or url.username is not None
                or url.query
                or url.fragment
                or "\\" in raw
                or any(c.isspace() for c in raw)
                or not (
                    url.scheme == "https"
                    or (
                        url.scheme == "http"
                        and (index == 1 or url.hostname in ("localhost", "127.0.0.1", "::1"))
                    )
                )
            ):
                raise ValueError("Invalid issuer URL")
        return self

    def secret(self) -> str:
        if self.client_secret_env:
            value = os.getenv(self.client_secret_env)
        elif self.client_secret_file:
            value = Path(self.client_secret_file).read_text().rstrip("\r\n")
        else:
            return ""
        if not value:
            raise ValueError("Missing secret")
        return value


class ProviderFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providers: dict[ProviderId, Profile]


def _load(settings: Settings) -> dict[str, OidcClient]:
    if not settings.sign_in_enabled:
        return {}
    clients = {}
    try:
        if settings.oidc_issuer or settings.oidc_client_id:
            legacy = Profile(
                issuer=settings.oidc_issuer,
                client_id=settings.oidc_client_id,
                scopes=settings.oidc_scopes,
                trust_email=settings.oidc_trust_email,
                groups_claim=settings.oidc_groups_claim,
                internal_issuer_url=settings.oidc_internal_issuer_url,
                additional_origins=[
                    origin.strip()
                    for origin in settings.oidc_additional_origins.split(",")
                    if origin.strip()
                ],
            )
            clients["legacy"] = OidcClient(settings, additional_origins=legacy.additional_origins)
        if settings.wotbot_oidc_providers_file:
            data = yaml.safe_load(Path(settings.wotbot_oidc_providers_file).read_text())
            for name, profile in ProviderFile.model_validate(data).providers.items():
                if name == "legacy":
                    raise ValueError("Reserved provider name")
                config = settings.model_copy(
                    update={
                        "oidc_issuer": profile.issuer,
                        "oidc_client_id": profile.client_id,
                        "oidc_client_secret": profile.secret(),
                        "oidc_scopes": profile.scopes,
                        "oidc_trust_email": profile.trust_email,
                        "oidc_groups_claim": profile.groups_claim,
                        "oidc_internal_issuer_url": profile.internal_issuer_url,
                    }
                )
                clients[name] = OidcClient(
                    config, provider_id=name, additional_origins=profile.additional_origins
                )
    except (ValueError, OSError, yaml.YAMLError):
        # Validation errors can contain secret input.
        raise RuntimeError(
            "Invalid OIDC providers configuration or missing client secret"
        ) from None
    if settings.wotbot_platform_oidc_provider not in clients:
        raise RuntimeError(
            "Configure the platform OIDC provider or explicitly set WOTBOT_AUTH_MODE=development"
        )
    return clients


_lock = threading.Lock()
_cached: tuple[Settings, dict[str, OidcClient]] | None = None


def registry(settings: Settings | None = None) -> dict[str, OidcClient]:
    global _cached
    settings = settings or get_settings()
    with _lock:
        if _cached is None or _cached[0] is not settings:
            _cached = (settings, _load(settings))
        return _cached[1]


def provider_version(client: OidcClient) -> str:
    values = [
        client.provider_id,
        client.issuer,
        client.client_id,
        client.client_secret,
        client.scopes,
        client.trust_email,
        client.groups_claim,
        client.redirect_uri,
        client.internal_url,
        sorted(client.origins),
    ]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()
