from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture(autouse=True)
def _auth_environment(monkeypatch):
    # Development is an explicit choice in tests too. OIDC suites supply their own issuers.
    monkeypatch.setenv("WOTBOT_AUTH_MODE", "development")
    monkeypatch.setenv("WOTBOT_OIDC_PROVIDERS_FILE", "")
    monkeypatch.setenv("WOTBOT_PLATFORM_OIDC_PROVIDER", "legacy")


class _NoopEnrichmentScheduler:
    """Stand-in that swallows scheduling so tests never make a real enrichment LLM call."""

    def schedule(self, thing_id: str, td: dict[str, Any], *, base_version: int) -> None:
        return None


@pytest.fixture(autouse=True)
def _disable_auto_enrichment(monkeypatch):
    """Globally disable best-effort auto-enrichment scheduling during tests.

    Activating a virtual Thing and minting a record Thing both schedule background
    enrichment via the module-global scheduler. Left live it would fire a real LLM call
    in any test that exercises those paths. Tests that target the scheduler itself
    construct ``VirtualThingEnrichmentScheduler`` instances directly and are unaffected.
    """
    from wotbot.virtual_things import enrichment

    monkeypatch.setattr(enrichment, "_scheduler", _NoopEnrichmentScheduler())


@pytest.fixture(autouse=True)
def _act_as_operator(monkeypatch):
    """Let tests that call agent tools directly act with full rights.

    In the service an agent run without a bound actor has no rights at all.
    Tests of that rule, and of who a run acts for, bind an actor explicitly or
    reset this to None.
    """
    from wotbot.auth import actor

    monkeypatch.setattr(actor, "_unbound", actor.OPERATOR)


@pytest.fixture
def no_tenant_guidance(monkeypatch):
    """Run agent nodes without loading the tenant's guidance from Postgres.

    Every user-facing model call reads the active tenant's ``prompt_extra``. Unit
    tests of the graph have no database, so modules that run nodes opt in with
    ``pytestmark = pytest.mark.usefixtures("no_tenant_guidance")``.
    """
    from wotbot.agent import nodes

    monkeypatch.setattr(nodes, "tenant_guidance", lambda: "")


@pytest.fixture
def offline_tenant_policy(monkeypatch):
    """Supply the default policy for tests with fake stores and no Postgres."""
    from wotbot.tenants import policy

    def load(tenant_id, factory=None):
        return policy.Policy(tenant_id)

    monkeypatch.setattr(policy, "load_policy", load)
    monkeypatch.setattr("wotbot.virtual_things.dispatcher.load_policy", load)
