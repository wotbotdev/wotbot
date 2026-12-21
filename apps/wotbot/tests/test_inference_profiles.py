"""Validate operator configuration without any network requests."""

import pytest
import yaml

from wotbot.core.settings import Settings
from wotbot.tenants.profiles import profiles, resolve, signature


@pytest.fixture
def config(tmp_path, monkeypatch):
    file = tmp_path / "profiles.yaml"
    monkeypatch.setenv("WOTBOT_INFERENCE_PROFILES_FILE", str(file))
    monkeypatch.setenv("TEAM_LLM_KEY", "llm-secret")
    monkeypatch.setenv("TEAM_EMBEDDING_KEY", "embed-secret")
    data = {
        "profiles": {
            "team": {
                "llm": {
                    "base_url": "https://chat.example/v1",
                    "api_key_env": "TEAM_LLM_KEY",
                    "model": "test-llm",
                    "max_context_tokens": 8192,
                    "reasoning_levels": ["low", "high"],
                    "reasoning_effort": "low",
                    "supports_vision": True,
                },
                "embeddings": {
                    "base_url": "https://embed.example/v1",
                    "api_key_env": "TEAM_EMBEDDING_KEY",
                    "model": "test-vector",
                },
            }
        }
    }

    def write():
        profiles.cache_clear()
        file.write_text(yaml.safe_dump(data))

    write()
    yield data["profiles"]["team"], write
    profiles.cache_clear()


def test_explicit_profile_resolves_each_credential_and_preserves_defaults(config):
    base = Settings()
    selected = resolve(base, "team")
    assert resolve(base, None) is base
    assert selected.OPENAI_API_BASE_URL == "https://chat.example/v1"
    assert selected.OPENAI_API_KEY == "llm-secret"
    assert selected.OPENAI_EMBEDDING_API_BASE_URL == "https://embed.example/v1"
    assert selected.OPENAI_EMBEDDING_API_KEY == "embed-secret"
    assert selected.reasoning_effort.default == "low"
    assert selected.openai_model_supports_vision
    assert selected.max_context_tokens == 8192
    assert signature(selected) != signature(base)
    assert "secret" not in repr(profiles())
    with pytest.raises(ValueError, match="Unknown inference"):
        resolve(base, "missing")


def test_no_fallback_with_missing_secrets_or_incompatible_vectors(config, monkeypatch):
    entry, write = config
    base = Settings()
    entry["embeddings"]["dimensions"] = base.SEARCH_VECTOR_DIMENSIONS + 1
    write()
    with pytest.raises(ValueError, match="dimension mismatch"):
        resolve(base, "team")
    monkeypatch.delenv("TEAM_EMBEDDING_KEY")
    write()
    with pytest.raises(ValueError, match="Missing inference credential"):
        profiles()


def test_inline_credentials_rejected_without_disclosure(config):
    entry, write = config
    entry["llm"]["api_key"] = "private-token"
    write()
    with pytest.raises(ValueError, match="Invalid inference") as error:
        profiles()
    assert "private-token" not in str(error.value)


def test_profile_reassignment_stops_an_existing_graph_before_inference(monkeypatch):
    import asyncio
    from unittest.mock import Mock
    from fastapi import HTTPException
    from wotbot.agent.nodes import make_router_node
    from wotbot.tenants import policy

    llm = Mock()
    router = make_router_node(llm, max_tokens=1024)
    changed = policy.Policy("default", profile="replacement")
    monkeypatch.setattr(policy, "load_policy", lambda *args: changed)
    with policy.policy_scope(policy.Policy("default", profile="original")):
        with pytest.raises(HTTPException) as stopped:
            asyncio.run(router({"messages": []}))
        assert stopped.value.status_code == 409
        llm.with_structured_output.return_value.ainvoke.assert_not_called()
        with pytest.raises(HTTPException) as retried:
            policy.refresh_sync()
        assert retried.value.status_code == 409
        assert policy.current_policy().profile == "original"
        assert asyncio.run(policy.activate()) == changed
