from pathlib import Path

import pytest

from wotbot.core.config import get_settings
from wotbot.core.settings import Settings


def test_thing_event_outbox_settings_are_configurable(monkeypatch):
    monkeypatch.setenv("THING_EVENT_OUTBOX_BATCH_SIZE", "7")
    monkeypatch.setenv("THING_EVENT_OUTBOX_POLL_INTERVAL_SECONDS", "1.25")
    monkeypatch.setenv("SEARCH_VECTOR_DIMENSIONS", "4")

    get_settings.cache_clear()

    settings = get_settings()

    assert settings.thing_event_outbox_batch_size == 7
    assert settings.thing_event_outbox_poll_interval_seconds == 1.25
    assert settings.search_vector_dimensions == 4

    get_settings.cache_clear()


def test_openai_api_base_url_aliases_are_preserved(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_BASE_URL", "http://legacy-openai-compatible")

    settings = Settings(_env_file=None)

    assert settings.openai_base_url == "http://legacy-openai-compatible"
    assert settings.llm.openai_base_url == "http://legacy-openai-compatible"


def test_main_model_vision_capability_is_explicit(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL_SUPPORTS_VISION", "true")

    settings = Settings(_env_file=None)

    assert settings.openai_model_supports_vision is True
    assert settings.llm.supports_vision is True


def test_embedding_settings_fall_back_to_openai_settings(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://openai-compatible")
    monkeypatch.setenv("OPENAI_API_BASE_URL", "http://openai-compatible")
    monkeypatch.setenv("OPENAI_API_KEY", "llm-key")
    monkeypatch.setenv("OPENAI_EMBEDDING_API_BASE_URL", "")
    monkeypatch.setenv("OPENAI_EMBEDDING_API_KEY", "")

    get_settings.cache_clear()

    settings = get_settings()

    assert settings.openai_embedding_api_base_url == "http://openai-compatible"
    assert settings.openai_embedding_api_key == "llm-key"

    get_settings.cache_clear()


def test_runtime_security_validation_error_names_are_unchanged():
    settings = Settings(
        _env_file=None,
        wot_runtime_registry_token="",
        wot_runtime_api_token="",
    )

    with pytest.raises(RuntimeError, match="WOT_RUNTIME_REGISTRY_TOKEN, WOT_RUNTIME_API_TOKEN"):
        settings.validate_runtime_security_settings()


def test_openai_temperature_is_configurable(monkeypatch):
    monkeypatch.setenv("OPENAI_TEMPERATURE", "0")

    get_settings.cache_clear()

    settings = get_settings()

    assert settings.openai_temperature == 0

    get_settings.cache_clear()


def test_bootstrap_key_must_be_distinct_from_internal_credential():
    with pytest.raises(RuntimeError, match="must be different"):
        Settings(
            _env_file=None,
            init_admin_token="same",
            internal_api_key="same",
            wot_runtime_registry_token="runtime",
            wot_runtime_api_token="api",
        ).validate_runtime_security_settings()


def test_sign_in_requires_the_internal_api_key(monkeypatch):
    # Without it, requests that carry no session would act for the operator.
    for name in ("INTERNAL_API_KEY", "OIDC_ISSUER", "OIDC_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    tokens = {"wot_runtime_registry_token": "rt", "wot_runtime_api_token": "api"}
    signed_in = {
        "wotbot_auth_mode": "oidc",
        "oidc_issuer": "https://id.example.org",
        "oidc_client_id": "wotbot-ui",
    }

    Settings(
        _env_file=None, wotbot_auth_mode="development", **tokens
    ).validate_runtime_security_settings()
    Settings(
        _env_file=None, internal_api_key="k", **tokens, **signed_in
    ).validate_runtime_security_settings()
    with pytest.raises(RuntimeError, match="INTERNAL_API_KEY"):
        Settings(_env_file=None, **tokens, **signed_in).validate_runtime_security_settings()


def test_sign_in_refuses_the_published_example_secrets():
    secrets = {
        "internal_api_key": "k",
        "wot_runtime_registry_token": "rt",
        "wot_runtime_api_token": "api",
    }
    signed_in = {
        "wotbot_auth_mode": "oidc",
        "oidc_issuer": "https://id.example.org",
        "oidc_client_id": "wotbot-ui",
    }
    example = dict(
        line.split("=", 1)
        for line in (Path(__file__).parents[3] / ".env.example").read_text().splitlines()
        if "=change-me" in line and not line.startswith("#")
    )
    assert len(example) == 4
    for name, value in example.items():
        settings = {**secrets, name.lower(): value}
        with pytest.raises(RuntimeError, match=f"Replace: {name} "):
            Settings(_env_file=None, **settings, **signed_in).validate_runtime_security_settings()
        # A disposable local stack without sign-in still starts as shipped.
        Settings(
            _env_file=None, wotbot_auth_mode="development", **settings
        ).validate_runtime_security_settings()


def test_with_sign_in_a_missing_internal_key_refuses_requests_without_a_session():
    from fastapi import HTTPException
    from starlette.requests import Request

    from wotbot.core.api_dependencies import verify_internal_api_key

    def request_with(settings: Settings) -> Request:
        app = type("App", (), {"state": type("State", (), {"settings": settings})()})()
        return Request({"type": "http", "headers": [], "app": app})

    tokens = {"wot_runtime_registry_token": "rt", "wot_runtime_api_token": "api"}
    verify_internal_api_key(request_with(Settings(_env_file=None, **tokens)))
    signed_in = Settings(
        _env_file=None,
        wotbot_auth_mode="oidc",
        oidc_issuer="https://id.example.org",
        oidc_client_id="ui",
        **tokens,
    )
    with pytest.raises(HTTPException) as refused:
        verify_internal_api_key(request_with(signed_in))
    assert refused.value.status_code == 401


def test_default_auth_mode_requires_configured_provider(monkeypatch):
    for name in ("WOTBOT_AUTH_MODE", "OIDC_ISSUER", "OIDC_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(
        _env_file=None,
        wot_runtime_registry_token="rt",
        wot_runtime_api_token="api",
        internal_api_key="k",
    )
    assert settings.sign_in_enabled
    with pytest.raises(RuntimeError, match="platform OIDC provider"):
        settings.validate_runtime_security_settings()


def test_oidc_profile_validation_and_secret_rotation(monkeypatch, tmp_path):
    from wotbot.users.providers import provider_version, registry

    config = tmp_path / "providers.yaml"
    config.write_text("""providers:
  staff:
    issuer: https://login.example.org
    client_id: staff-ui
    client_secret_env: TEST_OIDC_SECRET
""")

    def load():
        return registry(
            Settings(
                _env_file=None,
                wotbot_auth_mode="oidc",
                oidc_issuer="",
                oidc_client_id="",
                wotbot_oidc_providers_file=str(config),
                wotbot_platform_oidc_provider="staff",
            )
        )["staff"]

    monkeypatch.delenv("TEST_OIDC_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="missing client secret"):
        load()
    monkeypatch.setenv("TEST_OIDC_SECRET", "first")
    version = provider_version(load())
    monkeypatch.setenv("TEST_OIDC_SECRET", "second")
    assert version != provider_version(load())
    config.write_text(config.read_text() + "    client_secret: do-not-log\n")
    with pytest.raises(RuntimeError) as error:
        load()
    assert "do-not-log" not in str(error.value)
