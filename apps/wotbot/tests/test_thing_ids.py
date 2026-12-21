"""The IDs by which services that work for every tenant know a Thing."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.routing import APIRoute

from wotbot.discovery.providers.base import provider_action_href, readdress_provider_actions
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.context import InvalidTenantIdError, TenantRequiredError
from wotbot.tenants.orm import tenant_key
from wotbot.tenants.thing_ids import (
    internal_thing_id,
    parse_internal_thing_id,
    plain_thing_id,
    without_internal_ids,
)


@pytest.mark.parametrize(
    "thing_id",
    ["urn:dev:lamp", "lamp", "https://example.org/things/1?x=:", "urn:wotbot:thing:beta:lamp"],
)
def test_internal_ids_can_be_taken_apart(thing_id: str) -> None:
    with tenant_scope("alpha"):
        internal = internal_thing_id(thing_id)
    assert internal == f"urn:wotbot:thing:alpha:{thing_id}"
    assert parse_internal_thing_id(internal) == ("alpha", thing_id)
    assert plain_thing_id(internal) == thing_id


@pytest.mark.parametrize(
    "value",
    [
        "urn:dev:lamp",
        "urn:wotbot:thing:",
        "urn:wotbot:thing:alpha",
        "urn:wotbot:thing:alpha:",
        "urn:wotbot:thing::lamp",
        "urn:wotbot:thing:Not a tenant:lamp",
    ],
)
def test_anything_else_is_not_an_internal_id(value: str) -> None:
    assert parse_internal_thing_id(value) is None
    assert plain_thing_id(value) == value


def test_a_thing_of_no_particular_tenant_is_refused() -> None:
    # Guessing would reach the default tenant's Thing, or whichever comes first.
    with all_tenants_scope():
        for lookup in (internal_thing_id, tenant_key):
            with pytest.raises(TenantRequiredError):
                lookup("urn:dev:lamp")
        assert internal_thing_id("lamp", "alpha") == "urn:wotbot:thing:alpha:lamp"
    with pytest.raises(InvalidTenantIdError):
        internal_thing_id("lamp", "alpha:beta")


def test_texts_name_things_as_their_tenant_does() -> None:
    message = "Thing 'urn:wotbot:thing:alpha:urn:dev:lamp' does not define 'on'"
    assert without_internal_ids(message, "alpha") == "Thing 'urn:dev:lamp' does not define 'on'"


def _routes(router) -> Iterator[APIRoute]:
    for route in router.routes:
        # Newer FastAPI versions keep an included router as one entry.
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _routes(included)
        elif isinstance(route, APIRoute):
            yield route


def test_every_route_about_a_thing_enters_its_tenant() -> None:
    # A route that takes the ID as it comes would serve the internal services
    # without a tenant, and look the Thing up among those of all tenants.
    from wotbot.api.main import app
    from wotbot.catalog.addressing import _thing_in_path

    routes = [route for route in _routes(app.router) if "{thing_id" in route.path]
    assert len(routes) > 20
    assert [
        (sorted(route.methods), route.path)
        for route in routes
        if all(needed.call is not _thing_in_path for needed in route.dependant.dependencies)
    ] == []


def test_only_provider_actions_of_the_thing_are_readdressed() -> None:
    other = provider_action_href("urn:dev:other", "get")
    document = {
        "id": "lamp",
        "actions": {
            "get": {
                "forms": [
                    {"href": provider_action_href("lamp", "get") + "{?page}", "op": "invokeaction"},
                    {"href": other},
                    {"href": "https://example.org/get"},
                    "odd",
                ]
            },
            "odd": {"forms": "none"},
            "none": None,
        },
    }
    readdressed = readdress_provider_actions(document, "lamp", "internal")
    assert readdressed["actions"]["get"]["forms"] == [
        {"href": provider_action_href("internal", "get") + "{?page}", "op": "invokeaction"},
        {"href": other},
        {"href": "https://example.org/get"},
        "odd",
    ]
    assert readdressed["actions"]["odd"] == {"forms": "none"}
    # The stored document is not touched.
    assert document["actions"]["get"]["forms"][0]["href"].startswith(
        provider_action_href("lamp", "get")
    )
    assert readdress_provider_actions({"id": "lamp"}, "lamp", "internal") == {"id": "lamp"}
