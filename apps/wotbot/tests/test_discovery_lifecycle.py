"""A discovered Thing from registration to deletion, over HTTP and on Postgres.

Registering a source, onboarding what it offers, refreshing it when the source
changes, protecting what the provider owns, and invoking its actions.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import os
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.discovery_helpers import ExampleProvider
from tests.tenant_helpers import reset_tenants
from wotbot.api_keys.store import create_api_key
from wotbot.catalog.credentials.router import router as credentials_router
from wotbot.catalog.router import router as things_router
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.discovery.errors import (
    CredentialChallengeError,
    SourceAuthenticationError,
    SourceProtocolError,
    StaleCandidateError,
)
from wotbot.discovery.models import (
    CandidateDraft,
    DownloadRecord,
    OnboardingResult,
    ProviderConfigSpec,
    ProviderResponse,
    SourceDefinition,
)
from wotbot.discovery.providers.base import (
    provider_action_href,
    provider_download_action,
    provider_thing_id,
)
from wotbot.discovery.registry import PROVIDERS
from wotbot.discovery.routes import router as discovery_router
from wotbot.discovery.service import DiscoveryService
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres tenant tests",
)

_TENANT = "alpha"
_URL = "https://api.example"
_SCOPES = [
    "sources:manage",
    "things:read",
    "things:write",
    "things:delete",
    "credentials:read",
    "credentials:write",
]


class ApiProvider(ExampleProvider):
    """Offers the APIs in `catalog`; each becomes a Thing with one action per operation."""

    name = "api"
    config = ProviderConfigSpec(fields=frozenset({"url"}), url_fields=("url",))
    capabilities = ("search", "onboard", "refresh", "detect")
    auto_onboard_single_result = True

    def __init__(self) -> None:
        self.catalog: dict[str, list[str]] = {"pets": ["list"]}
        self.digest = "v1"
        self.fails: Exception | None = None
        self.calls: list[dict[str, Any]] = []
        self.detected: SourceDefinition | None = None
        self.body = b'{"ok":true}'

    def _check(self) -> None:
        if self.fails is not None:
            raise self.fails

    def _draft(self, source, external_id: str) -> CandidateDraft:
        return CandidateDraft(
            provider=self.name,
            source_id=source.id,
            external_id=external_id,
            kind="api",
            title=external_id.capitalize(),
            payload={"spec_digest": self.digest},
        )

    def _document(self, source, external_id: str) -> dict[str, Any]:
        thing_id = provider_thing_id(self.name, source.id, external_id)
        actions = {
            name: {
                "title": name,
                "wotbot:generatedBy": self.name,
                "forms": [
                    {
                        "href": provider_action_href(thing_id, name) + "{?petId,verbose}",
                        "op": ["invokeaction"],
                        "wotbot:providerOperation": "invoke",
                        "wotbot:httpMethod": "GET",
                        "wotbot:path": "/pets/{petId}",
                        "wotbot:pathVariables": ["petId"],
                        "wotbot:queryVariables": ["verbose"],
                    }
                ],
            }
            for name in self.catalog[external_id]
        }
        actions["export"] = provider_download_action(
            thing_id, action_name="export", title="Export", description="All of it"
        ) | {"wotbot:generatedBy": self.name}
        return {
            "@context": ["https://www.w3.org/2022/wot/td/v1.1"],
            "id": thing_id,
            "title": external_id.capitalize(),
            "securityDefinitions": {
                "nosec_sc": {"scheme": "nosec", "wotbot:generatedBy": self.name}
            },
            "security": ["nosec_sc"],
            "wotbot:generation": {"provider": self.name, "specificationDigest": self.digest},
            "actions": actions,
        }

    async def search(self, source, intent, limit, *, public_http=None):
        self._check()
        return [self._draft(source, name) for name in list(self.catalog)[:limit]]

    async def candidate(self, source, external_id, *, public_http=None):
        self._check()
        return self._draft(source, external_id)

    async def onboarding_document(self, source, candidate, *, runtime):
        self._check()
        return OnboardingResult(
            document=self._document(source, candidate.external_id), warnings=("One API skipped",)
        )

    async def refresh_document(self, source, current_document, *, runtime, external_id=""):
        self._check()
        return OnboardingResult(document=self._document(source, external_id))

    async def inspect_public(self, context):
        self._check()
        context.note("Found an API description")
        return self.detected

    async def invoke_api(self, source, **call):
        self._check()
        self.calls.append(call)
        return ProviderResponse(body=self.body, content_type="application/json")

    async def acquire(self, source, **call):
        self._check()
        self.calls.append(call)
        return DownloadRecord(endpoint=f"{_URL}/export", filename="pets.csv", size_bytes=3), 60


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, *, ex: int) -> None:
        self.values[key] = value

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def pipeline(self, transaction: bool = True) -> FakeRedis:
        return FakePipeline(self)


class FakePipeline(FakeRedis):
    def __init__(self, target: FakeRedis) -> None:
        self.values = target.values

    def set(self, key: str, value: str, *, ex: int) -> None:
        self.values[key] = value

    async def execute(self) -> None:
        return None


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class Api:
    """The API as an admin of the tenant, plus what the agent calls directly."""

    def __init__(self, client: TestClient, provider: ApiProvider, keys: dict[str, str]) -> None:
        self.client = client
        self.provider = provider
        self.keys = keys

    def __call__(self, method: str, path: str, body: Any = None, *, key: str = "admin"):
        headers = {"Authorization": f"Bearer {self.keys[key]}"}
        return self.client.request(method, path, json=body, headers=headers)

    def ok(self, method: str, path: str, body: Any = None) -> Any:
        response = self(method, path, body)
        assert response.status_code in {200, 201}, response.text
        return response.json()

    def register(self, **fields: Any) -> dict[str, Any]:
        body = {"provider": "api", "title": "Pets", "config": {"url": _URL}, **fields}
        return self.ok("POST", "/api/discovery/sources", body)

    def thing(self) -> tuple[str, str]:
        """Register the source, which onboards its only API: (thing ID, source ID)."""
        result = self.register()
        return result["onboarding"]["thing"]["id"], result["source"]["source_id"]

    def document(self, thing_id: str) -> dict[str, Any]:
        return copy.deepcopy(self.ok("GET", f"/api/things/{thing_id}")["document"])

    def put(self, thing_id: str, document: dict[str, Any]):
        return self("PUT", f"/api/things/{thing_id}", document)

    def preview(self, thing_id: str):
        return self("POST", f"/api/discovery/things/{thing_id}/refresh/preview")

    def refresh(self, thing_id: str, refresh_id: str, **kwargs):
        return self(
            "POST",
            f"/api/discovery/things/{thing_id}/refresh",
            {"refresh_id": refresh_id},
            **kwargs,
        )

    def agent(self, method: str, **arguments: Any) -> dict[str, Any]:
        with tenant_scope(_TENANT):
            return asyncio.run(getattr(DiscoveryService(get_settings()), method)(**arguments))


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("REGISTRY_DATABASE_URL", os.environ["WOTBOT_TEST_DATABASE_URL"])
    get_settings.cache_clear()
    _close_cached_handles()
    init_db()
    with get_connection_pool().connection() as connection:
        reset_tenants(connection)
        connection.commit()
    with get_session_factory()() as session:
        create_tenant(session, tenant_id=_TENANT, title=_TENANT)
        session.commit()
        keys = {
            name: create_api_key(
                session, user_id=name, name=name, scopes=scopes, tenant_id=_TENANT
            )[1]
            for name, scopes in (("admin", _SCOPES), ("other", _SCOPES), ("source", _SCOPES[:2]))
        }
    provider, redis = ApiProvider(), FakeRedis()
    monkeypatch.setattr("wotbot.discovery.store.client_for", lambda _url: redis)
    app = FastAPI()
    for router in (discovery_router, credentials_router, things_router):
        app.include_router(router)
    with patch.dict(PROVIDERS, {"api": provider}, clear=True):
        yield Api(TestClient(app), provider, keys)
    _close_cached_handles()
    get_settings.cache_clear()


# -- registering -----------------------------------------------------------------


def test_a_source_with_one_api_adds_its_thing(api) -> None:
    result = api.register()
    assert result["created"] is True
    assert result["onboarding"]["created"] is True
    assert result["onboarding"]["warnings"] == ["One API skipped"]
    assert result["source"]["dependent_thing_count"] == 1
    again = api.register()
    assert again["created"] is False
    assert again["onboarding"]["created"] is False
    assert again["onboarding"]["refresh_available"] is False
    api.provider.digest = "v2"
    assert api.register()["onboarding"]["refresh_available"] is True


@pytest.mark.parametrize(
    ("catalog", "status"),
    [({}, "no_supported_things"), ({"a": [], "b": []}, "selection_required")],
)
def test_other_sources_leave_the_choice_open(api, catalog, status) -> None:
    api.provider.catalog = catalog
    assert api.register()["onboarding"]["status"] == status
    assert api.ok("GET", "/api/things")["total"] == 0


def test_adding_the_thing_needs_the_right_to_write_things(api) -> None:
    body = {"provider": "api", "config": {"url": _URL}}
    response = api("POST", "/api/discovery/sources", body, key="source")
    assert response.status_code == 201, response.text
    assert response.json()["onboarding"]["status"] == "permission_required"
    assert api.ok("GET", "/api/things")["total"] == 0


def test_a_source_is_kept_when_its_thing_cannot_be_added(api) -> None:
    api.provider.fails = aiohttp.ClientError("secret upstream detail")
    result = api.register()
    assert result["onboarding"]["status"] == "onboarding_failed"
    assert "secret upstream detail" not in str(result)
    assert api.ok("GET", "/api/discovery/sources")["total"] == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"provider": "unknown"},
        {"config": {}},
        {"config": {"url": "ftp://api.example"}},
        {"config": {"url": "https://user:secret@api.example"}},
        {"config": {"url": _URL, "extra": 1}},
        {"security": {"scheme": "magic"}},
        {"security": {"scheme": "bearer", "token": "secret"}},
        {"security": {"scheme": "bearer", "name": "x" * 201}},
    ],
)
def test_invalid_sources_are_refused(api, fields) -> None:
    body = {"provider": "api", "config": {"url": _URL}, **fields}
    response = api("POST", "/api/discovery/sources", body)
    assert response.status_code == 422, response.text
    assert api.ok("GET", "/api/discovery/sources")["total"] == 0


def test_a_pasted_url_is_registered_if_a_provider_recognises_it(api) -> None:
    detect = "/api/discovery/sources/detect"
    unknown = api.ok("POST", detect, {"url": _URL})
    assert unknown["unsupported_source"] is True
    assert unknown["probe_evidence"] == ["Found an API description"]

    api.provider.detected = SourceDefinition(
        id=_URL, external_id=_URL, provider="api", title="Pets", config={"url": _URL}
    )
    found = api.ok("POST", detect, {"url": _URL})
    assert found["created"] is True
    assert found["onboarding"]["created"] is True

    assert api("POST", detect, {"url": "file:///etc/passwd"}).status_code == 422
    api.provider.detected = SourceDefinition(id="x", provider="other", title="Not its own")
    failed = api.ok("POST", detect, {"url": _URL})
    assert failed["probe_evidence"] == ["Source inspection failed or the endpoint is unavailable."]


def test_a_source_can_be_edited_but_not_become_another_one(api) -> None:
    _thing_id, source_id = api.thing()
    path = f"/api/discovery/sources/{source_id}"
    body = {"provider": "api", "title": "Renamed", "tags": ["a", "a", " "], "config": {"url": _URL}}
    assert api.ok("PUT", path, body)["source"]["title"] == "Renamed"
    source = api.ok("GET", path)
    assert (source["title"], source["tags"]) == ("Renamed", ["a"])
    response = api("PUT", path, {**body, "config": {"url": "https://other.example"}})
    assert response.status_code == 422
    assert "cannot be changed" in response.json()["detail"]
    assert api("PUT", "/api/discovery/sources/missing", body).status_code == 422
    assert api("GET", "/api/discovery/sources/missing").status_code == 404


def test_changing_how_a_source_signs_in_drops_its_credential(api) -> None:
    body = {"provider": "api", "config": {"url": _URL}, "security": {"scheme": "bearer"}}
    challenge = api("POST", "/api/discovery/sources", body)
    assert challenge.status_code == 428
    path = f"/api/discovery/sources/{challenge.json()['detail']['source_id']}"
    credential = {"scheme": "bearer", "credentials": {"token": "secret"}}
    api.ok("PUT", f"{path}/credentials/source_sc", credential)
    assert api.ok("GET", path)["credential_status"] == "configured"
    listed = api.ok("GET", f"{path}/credentials")
    assert len(listed["items"]) == 1 and "secret" not in str(listed)

    wrong = {"scheme": "basic", "credentials": {"username": "a", "password": "b"}}
    assert api("PUT", f"{path}/credentials/source_sc", wrong).status_code == 422
    empty = {"scheme": "bearer", "credentials": {}}
    assert api("PUT", f"{path}/credentials/source_sc", empty).status_code == 422

    api.ok("PUT", path, {**body, "security": {"scheme": "nosec"}})
    assert api.ok("GET", f"{path}/credentials")["items"] == []
    assert api("PUT", path, body).status_code == 428

    api.ok("PUT", f"{path}/credentials/source_sc", credential)
    api.ok("DELETE", f"{path}/credentials/source_sc")
    assert api.ok("GET", path)["credential_status"] == "required"


def test_a_rejected_credential_asks_for_a_new_one(api) -> None:
    body = {"provider": "api", "config": {"url": _URL}, "security": {"scheme": "bearer"}}
    source_id = api("POST", "/api/discovery/sources", body).json()["detail"]["source_id"]
    path = f"/api/discovery/sources/{source_id}"
    credential = {"scheme": "bearer", "credentials": {"token": "old"}}
    api.ok("PUT", f"{path}/credentials/source_sc", credential)
    api.provider.fails = SourceAuthenticationError("401 for token old")
    for method, target, payload in (
        ("POST", "/api/discovery/sources", body),
        ("GET", f"{path}/resources", None),
        ("POST", f"{path}/onboard", {"external_id": "pets"}),
    ):
        response = api(method, target, payload)
        assert response.status_code == 428, response.text
        assert response.json()["detail"]["status"] == "credential_rejected"
        assert "old" not in response.text
    with pytest.raises(CredentialChallengeError, match="rejected"):
        api.agent("discover", source_id=source_id, query="", limit=5, thread_id="t")


def test_a_source_is_deleted_only_when_no_thing_needs_it(api) -> None:
    thing_id, source_id = api.thing()
    path = f"/api/discovery/sources/{source_id}"
    assert api("DELETE", path).status_code == 409
    assert api("DELETE", f"/api/things/{thing_id}").status_code == 200
    assert api("DELETE", path).status_code == 204
    assert api("DELETE", path).status_code == 404


# -- choosing what to onboard ----------------------------------------------------


def test_the_agent_onboards_a_candidate_of_its_own_conversation(api) -> None:
    api.provider.catalog = {"pets": ["list"], "shops": ["open"]}
    source_id = api.register()["source"]["source_id"]
    offered = api.ok("GET", f"/api/discovery/sources/{source_id}/resources")
    assert offered["by_id"] is True
    assert [item["external_id"] for item in offered["items"]] == ["pets", "shops"]

    found = api.agent("discover", source_id=source_id, query="", limit=5, thread_id="mine")
    [_pets, shops] = found["items"]
    with pytest.raises(ValueError, match="different discovery scope"):
        api.agent("onboard", candidate_id=shops["candidate_id"], thread_id="another")

    api.provider.fails = StaleCandidateError("The API changed")
    stale = api.agent("onboard", candidate_id=shops["candidate_id"], thread_id="mine")
    assert stale["status"] == "stale_candidate"
    api.provider.fails = OSError("internal host name")
    down = api.agent("onboard", candidate_id=shops["candidate_id"], thread_id="mine")
    assert down["status"] == "source_unavailable" and "internal" not in str(down)

    api.provider.fails = None
    added = api.agent("onboard", candidate_id=shops["candidate_id"], thread_id="mine")
    assert (added["created"], added["thing"]["title"]) == (True, "Shops")
    assert added["thing"]["affordances"]["actions"]["names"] == ["open", "export"]


# -- refreshing ------------------------------------------------------------------


def test_a_refresh_replaces_what_the_provider_owns_and_keeps_the_rest(api) -> None:
    thing_id, _source_id = api.thing()
    document = api.document(thing_id)
    document["title"] = "Our pets"
    document["properties"] = {
        "note": {"type": "string", "forms": [{"href": "https://own.example"}]}
    }
    assert api.put(thing_id, document).status_code == 200

    api.provider.catalog = {"pets": ["create"]}
    api.provider.digest = "v2"
    preview = api.preview(thing_id)
    assert preview.status_code == 200, preview.text
    diff = preview.json()["diff"]
    assert (diff["added_actions"], diff["removed_actions"]) == (["create"], ["list"])
    assert diff["metadata_changed"] is True
    assert set(api.document(thing_id)["actions"]) == {"list", "export"}  # not applied yet

    refresh_id = preview.json()["refresh_id"]
    assert api.refresh(thing_id, refresh_id).json()["refreshed"] is True
    current = api.document(thing_id)
    assert set(current["actions"]) == {"create", "export"}
    assert current["title"] == "Our pets"
    assert "note" in current["properties"]
    assert api.refresh(thing_id, refresh_id).status_code == 409  # used once


def test_a_preview_is_void_once_anything_changed_or_for_anyone_else(api) -> None:
    thing_id, source_id = api.thing()
    refresh_id = api.preview(thing_id).json()["refresh_id"]
    assert api.refresh(thing_id, refresh_id, key="other").status_code == 409
    assert api.refresh("urn:another:thing", refresh_id).status_code == 409

    body = {"provider": "api", "title": "Renamed", "config": {"url": _URL}}
    api.ok("PUT", f"/api/discovery/sources/{source_id}", body)
    changed_source = api.refresh(thing_id, refresh_id)
    assert changed_source.status_code == 409
    assert "changed after" in changed_source.json()["detail"]

    refresh_id = api.preview(thing_id).json()["refresh_id"]
    assert api.put(thing_id, {**api.document(thing_id), "title": "Mine"}).status_code == 200
    assert api.refresh(thing_id, refresh_id).status_code == 409
    assert api.document(thing_id)["title"] == "Mine"


def test_a_refresh_needs_a_source_that_answers(api) -> None:
    thing_id, _source_id = api.thing()
    api.provider.fails = TimeoutError("internal host name")
    response = api.preview(thing_id)
    assert response.status_code == 502
    assert "internal" not in response.text
    api.provider.fails = SourceProtocolError("The source sent an unusable answer")
    assert api.preview(thing_id).status_code == 502
    api.provider.fails = None
    with patch.dict(PROVIDERS, clear=True):
        assert api.preview(thing_id).status_code == 502
    with patch.object(ApiProvider, "capabilities", ("search", "onboard")):
        assert api.preview(thing_id).status_code == 422
    manual = {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": "urn:manual",
        "title": "Manual",
        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
        "security": "nosec_sc",
    }
    api.ok("POST", "/api/things", manual)
    assert api.preview("urn:manual").status_code == 422


# -- protecting what the provider owns -------------------------------------------


def _other_target(document: dict[str, Any]) -> None:
    document["actions"]["list"]["forms"][0]["href"] = "https://attacker.example"


def _other_path(document: dict[str, Any]) -> None:
    document["actions"]["list"]["forms"][0]["wotbot:path"] = "/admin/{petId}"


def _no_action(document: dict[str, Any]) -> None:
    del document["actions"]["list"]


def _unmarked(document: dict[str, Any]) -> None:
    del document["actions"]["list"]["wotbot:generatedBy"]


def _other_generation(document: dict[str, Any]) -> None:
    document["wotbot:generation"]["specificationDigest"] = "forged"


def _claimed_link(document: dict[str, Any]) -> None:
    document["links"] = [{"href": "https://attacker.example", "wotbot:generatedBy": "api"}]


def _other_security(document: dict[str, Any]) -> None:
    document["securityDefinitions"]["extra_sc"] = {"scheme": "bearer"}


@pytest.mark.parametrize(
    "change",
    [
        _other_target,
        _other_path,
        _no_action,
        _unmarked,
        _other_generation,
        _claimed_link,
        _other_security,
    ],
)
def test_an_edit_cannot_change_what_the_provider_owns(api, change) -> None:
    thing_id, _source_id = api.thing()
    before = api.document(thing_id)
    document = copy.deepcopy(before)
    change(document)
    response = api.put(thing_id, document)
    assert response.status_code == 409, response.text
    assert "protected" in response.json()["detail"]
    assert api.document(thing_id) == before


def test_only_onboarding_makes_provider_backed_things(api) -> None:
    # Such a Thing would act with the credentials of the source.
    thing_id, _source_id = api.thing()
    copied = {**api.document(thing_id), "id": "urn:copy"}
    assert api("POST", "/api/things", copied).status_code == 422
    assert api.put("urn:copy", copied).status_code == 422
    assert api.ok("GET", "/api/things")["total"] == 1


# -- invoking --------------------------------------------------------------------


def _invoke(api: Api, thing_id: str, action: str, **arguments: Any) -> dict[str, Any]:
    return api.agent(
        "invoke_thing_action",
        thing_id=thing_id,
        action=action,
        **{"input_data": None, **arguments},
    )


def test_an_action_calls_the_api_with_declared_variables_only(api) -> None:
    thing_id, _source_id = api.thing()
    result = _invoke(api, thing_id, "list", uri_variables={"petId": "7", "verbose": True})
    assert base64.b64decode(result["body_base64"]) == b'{"ok":true}'
    [call] = api.provider.calls
    assert (call["method"], call["path"], call["external_id"]) == ("GET", "/pets/{petId}", "pets")
    assert call["uri_variables"] == {"petId": "7", "verbose": True}

    for variables in (
        {"admin": "1"},
        {"petId": None},
        {"petId": {"a": 1}},
        {"petId": float("nan")},
        {"petId": "x" * 4001},
    ):
        with pytest.raises(ValueError, match="URI variable"):
            _invoke(api, thing_id, "list", uri_variables=variables)
    with pytest.raises(ValueError, match="too large"):
        _invoke(api, thing_id, "list", input_data="x" * (512 * 1024))
    with pytest.raises(TypeError, match="no provider-backed action"):
        _invoke(api, thing_id, "missing")
    assert len(api.provider.calls) == 1


def test_a_failing_or_oversized_answer_is_an_unavailable_source(api) -> None:
    from wotbot.discovery.errors import SourceUnavailableError

    thing_id, _source_id = api.thing()
    api.provider.body = b"x" * (512 * 1024 + 1)
    with pytest.raises(SourceUnavailableError, match="oversized"):
        _invoke(api, thing_id, "list", uri_variables={"petId": "7"})
    api.provider.fails = OSError("internal host name")
    with pytest.raises(SourceUnavailableError) as raised:
        _invoke(api, thing_id, "list", uri_variables={"petId": "7"})
    assert "internal" not in str(raised.value)


def test_a_download_is_handed_out_as_a_temporary_link(api) -> None:
    thing_id, _source_id = api.thing()
    result = _invoke(api, thing_id, "export")
    assert result["download_url"].startswith("/api/discovery/downloads/")
    assert (result["filename"], result["size_bytes"]) == ("pets.csv", 3)
    assert result["expires_in_seconds"] == 60
    assert _URL not in str(result)
    with pytest.raises(ValueError, match="do not accept input"):
        _invoke(api, thing_id, "export", input_data={"a": 1})
    with pytest.raises(ValueError, match="do not accept URI variables|undeclared"):
        _invoke(api, thing_id, "export", uri_variables={"a": 1})
