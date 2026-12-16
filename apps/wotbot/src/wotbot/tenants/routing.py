"""Operator-owned browser origins. A route can restrict a session, never grant access."""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from wotbot.core.config import get_settings
from wotbot.core.settings import Settings
from wotbot.tenants.context import validate_tenant_id

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(node.value) != len(mapping):
            raise ValueError("Duplicate routing key")
        return mapping


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domains: dict[str, str] = Field(default_factory=dict)
    proxy_domains: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class BrowserRoute:
    origin: str
    tenant_id: str | None = None

    def permits(self, tenant_id: str | None) -> bool:
        return self.tenant_id is None or self.tenant_id == tenant_id


@dataclass(frozen=True)
class Routes:
    central: str
    domains: dict[str, str]
    proxy_domains: list[str]

    def login_url(self, tenant_id: str) -> str | None:
        return next(
            (origin + "/" for origin, value in self.domains.items() if value == tenant_id), None
        )

    def resolve(self, origin: str, selected: str | None) -> BrowserRoute:
        if origin == self.central and selected is None:
            return BrowserRoute(origin)
        if selected and (self.domains.get(origin) == selected or origin in self.proxy_domains):
            return BrowserRoute(origin, validate_tenant_id(selected))
        raise ValueError("Invalid UI route")


def _origin(host: str, scheme: str, panel_template: str) -> str:
    # Only explicit DNS names and optional ports. HTTP is for local Dex tests.
    host = host.lower()
    name, sep, port = host.partition(":")
    if len(name) > 253 or not all(_LABEL.fullmatch(label) for label in name.split(".")):
        raise ValueError("Expected a DNS name")
    if sep and (not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535):
        raise ValueError("Invalid port")
    if scheme != "https" and not (
        scheme == "http" and (name in {"localhost", "127.0.0.1"} or name.endswith(".localhost"))
    ):
        raise ValueError("Use HTTPS for public hosts")
    suffix = panel_template.removeprefix("{key}").split(":")[0].lower()
    if (suffix and name.endswith(suffix)) or re.match(r"^[a-z0-9-]+\.panels\.", name):
        raise ValueError("Panel domains cannot be UI domains")
    if port == ("443" if scheme == "https" else "80"):
        host = name
    return f"{scheme}://{host}"


@lru_cache(maxsize=8)
def _load(path: str, public_origin: str, panel_template: str) -> Routes:
    try:
        config = _Config.model_validate(yaml.load(Path(path).read_text(), Loader=_UniqueLoader))
        public = urlsplit(public_origin)
        central = _origin(public.netloc, public.scheme, panel_template)
        if central != public_origin.rstrip("/"):
            raise ValueError("Invalid PUBLIC_UI_ORIGIN")
        domains = {
            _origin(host, public.scheme, panel_template): validate_tenant_id(tenant)
            for host, tenant in config.domains.items()
        }
        proxies = [_origin(host, public.scheme, panel_template) for host in config.proxy_domains]
        count = len(config.domains) + len(proxies)
        if not count or len({central, *domains, *proxies}) != count + 1:
            raise ValueError("Missing or duplicate routing domains")
        return Routes(central, domains, proxies)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise RuntimeError(f"Invalid tenant routing configuration: {exc}") from exc


def routes(settings: Settings | None = None) -> Routes | None:
    settings = settings or get_settings()
    if not settings.sign_in_enabled or not settings.wotbot_tenant_routing_file:
        return None
    return _load(
        settings.wotbot_tenant_routing_file, settings.public_ui_origin, settings.panel_host_template
    )


def browser_route(request: Request, *, token: str | None = None) -> BrowserRoute:
    settings = get_settings()
    config = routes(settings)
    origin = request.headers.get("x-wotbot-ui-origin", "")
    tenant = request.headers.get("x-wotbot-ui-tenant")
    if config is None and not origin and tenant is None:
        return BrowserRoute(settings.public_ui_origin.rstrip("/"))
    if config is not None:
        # Login and callback already authenticate the UI server. Browser requests
        # carry a bearer session instead, so verify the UI's assertion separately.
        if token is not None:
            message = f"{origin}\n{tenant or ''}\n{token}".encode()
            expected = hmac.new(
                settings.internal_api_key.encode(), message, hashlib.sha256
            ).hexdigest()
            signature = request.headers.get("x-wotbot-ui-signature", "")
            if not settings.internal_api_key or not hmac.compare_digest(
                expected.encode(), signature.encode()
            ):
                raise HTTPException(403, "Invalid UI signature")
        try:
            return config.resolve(origin, tenant)
        except ValueError:
            pass
    raise HTTPException(403, "Invalid UI route")
