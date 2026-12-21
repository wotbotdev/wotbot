from pathlib import Path

import pytest

from wotbot.core.settings import Settings
from wotbot.tenants.routing import routes


def configured(path: Path, content: str) -> Settings:
    path.write_text(content)
    return Settings(
        _env_file=None,
        wotbot_auth_mode="oidc",
        wotbot_tenant_routing_file=str(path),
        panel_host_template="{key}.sandbox.example.org",
        public_ui_origin="https://ui.example.org",
    )


@pytest.mark.parametrize(
    "config",
    [
        "domains: {ui.example.org: a}",
        "domains: {a.example.org: a, a.example.org: b}",
        "domains: {a.example.org: a, A.example.org:443: b}",
        "domains: {a.example.org: a}\nproxy_domains: [a.example.org]",
        "proxy_domains: [a.example.org, a.example.org]",
        "domains: {a.example.org: BadTenant}",
        "domains: {a.example.org/path: a}",
        "domains: {a.sandbox.example.org: a}",
        "domains: {a.panels.ui.example.org: a}",
        "domains: {'*.example.org': a}",
        "domains: {ui.example.org@remote.example.org: a}",
        "domains: {a.example.org:99999: a}",
        "unknown: true",
        "{}",
    ],
)
def test_invalid_routes_fail_startup(tmp_path, config):
    with pytest.raises(RuntimeError, match="tenant routing"):
        routes(configured(tmp_path / "routes.yaml", config))


def test_configured_origins(tmp_path):
    settings = configured(
        tmp_path / "routes.yaml",
        """
domains:
  A.example.org: alpha
  second.example.org: alpha
proxy_domains: [embedded.example.org]
""",
    )
    config = routes(settings)
    assert config
    assert config.login_url("alpha") == "https://a.example.org/"
    assert config.login_url("beta") is None
    assert config.resolve("https://ui.example.org", None).permits(None)
    fixed = config.resolve("https://a.example.org", "alpha")
    assert fixed.permits("alpha") and not fixed.permits("beta") and not fixed.permits(None)
    proxy = "https://embedded.example.org"
    assert config.resolve(proxy, "beta").tenant_id == "beta"
    for origin, value in [
        (proxy, None),
        (proxy, "bad,alpha"),
        (config.central, "alpha"),
        (fixed.origin, "beta"),
        ("https://unknown.example.org", "alpha"),
    ]:
        with pytest.raises(ValueError):
            config.resolve(origin, value)
    settings.wotbot_auth_mode = "development"
    assert routes(settings) is None
