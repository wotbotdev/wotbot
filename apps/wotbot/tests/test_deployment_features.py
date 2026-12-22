"""Features a deployment runs without, whatever its tenants' settings say."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from wotbot.agent.tool_access import features_note, tool_allowed
from wotbot.core.settings import Settings
from wotbot.tenants import policy
from wotbot.tenants.policy import DEPLOYMENT_SWITCHES, TOOL_FEATURES, Policy
from wotbot.threads import cleanup

pytestmark = pytest.mark.usefixtures("offline_tenant_policy")


@pytest.fixture
def without(monkeypatch):
    """Run the deployment without the named features."""

    def apply(*features):
        switches = {s: name not in features for name, s in DEPLOYMENT_SWITCHES.items()}
        monkeypatch.setattr(policy, "get_settings", lambda: SimpleNamespace(**switches))

    apply()
    return apply


def test_everything_is_on_by_default(without):
    assert all(Settings.model_fields[s].default is True for s in DEPLOYMENT_SWITCHES.values())
    assert policy.deployment_disabled() == frozenset()
    assert features_note() is None


@pytest.mark.parametrize("value, expected", [("1", True), ("0", False)])
def test_the_compose_switches_are_settings(monkeypatch, value, expected):
    for setting in DEPLOYMENT_SWITCHES.values():
        monkeypatch.setenv(setting.upper(), value)
    settings = Settings()
    assert {getattr(settings, s) for s in DEPLOYMENT_SWITCHES.values()} == {expected}


@pytest.mark.parametrize("feature", DEPLOYMENT_SWITCHES)
def test_a_missing_service_takes_only_its_own_tools(without, feature):
    everything = set().union(*TOOL_FEATURES.values())
    without(feature)
    refused = {name for name in everything if not Policy("alpha").permits_tool(name)}
    assert refused == TOOL_FEATURES[feature]
    assert tool_allowed("things_search")
    for name in TOOL_FEATURES[feature]:
        assert not tool_allowed(name)
    with pytest.raises(HTTPException) as refusal:
        Policy("alpha").require(feature)
    assert refusal.value.detail == "Feature not available in this deployment"


def test_the_model_learns_what_is_off(without):
    without("rdf")
    note = features_note()
    assert "things_sparql" in note
    assert "run_code" not in note


def test_conversations_end_without_an_executor(monkeypatch):
    def unreachable(settings):
        raise AssertionError("There is no executor to call")

    monkeypatch.setattr(cleanup, "CodeExecutorClient", unreachable)
    settings = SimpleNamespace(code_execution_enabled=False)
    asyncio.run(cleanup.close_code_sessions(settings, ["thread"]))
