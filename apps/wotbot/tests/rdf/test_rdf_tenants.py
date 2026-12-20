"""SPARQL queries limited to the Things of one tenant."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from wotbot.rdf import api as rdf_api
from wotbot.rdf.iris import thing_graph_iri
from wotbot.rdf.models import RdfQueryRequest
from wotbot.rdf.store import RdfStoreService

# The same Thing ID in two tenants.
LAMP = "urn:thing:lamp"
ALPHA = f"urn:wotbot:thing:alpha:{LAMP}"
BETA = f"urn:wotbot:thing:beta:{LAMP}"
BETA_GRAPH = thing_graph_iri(BETA)
NAME = "http://schema.org/name"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _thing(thing_id: str, name: str) -> dict[str, object]:
    return {
        "@context": {"name": NAME},
        "@id": thing_id,
        "id": thing_id,
        "name": name,
    }


@pytest.fixture
async def store(tmp_path) -> RdfStoreService:
    rdf = RdfStoreService(str(tmp_path / "rdf"))
    for tenant_id, name in (("alpha", "Alpha"), ("beta", "Beta")):
        event = {**_thing(LAMP, name), "eventType": "create", "tenantId": tenant_id}
        await rdf.process_event(event)
    return rdf


def _names(response: dict) -> list[str]:
    return sorted(row["name"]["value"] for row in response["rows"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "query",
    [
        f"SELECT ?name WHERE {{ ?s <{NAME}> ?name }}",
        f"SELECT ?name WHERE {{ GRAPH ?g {{ ?s <{NAME}> ?name }} }}",
        f"SELECT ?name FROM <{BETA_GRAPH}> WHERE {{ ?s <{NAME}> ?name }}",
        f"SELECT ?name FROM NAMED <{BETA_GRAPH}> WHERE {{ GRAPH ?g {{ ?s <{NAME}> ?name }} }}",
        (
            f"SELECT ?name WHERE {{ {{ GRAPH <{BETA_GRAPH}> {{ ?s <{NAME}> ?name }} }}"
            f" UNION {{ ?s <{NAME}> ?name }} }}"
        ),
    ],
    ids=["default-graph", "graph-variable", "from", "from-named", "graph-iri"],
)
async def test_restricted_queries_cannot_reach_other_things(store, query) -> None:
    response = await store.query(query=query, limit=10, thing_ids=[ALPHA])
    assert _names(response) == ["Alpha"]


@pytest.mark.anyio
async def test_ask_and_construct_are_restricted_too(store) -> None:
    ask = await store.query(
        query=f"ASK {{ GRAPH <{BETA_GRAPH}> {{ ?s ?p ?o }} }}", limit=10, thing_ids=[ALPHA]
    )
    assert ask["boolean"] is False

    construct = await store.query(
        query="CONSTRUCT { ?s ?p ?o } WHERE { GRAPH ?g { ?s ?p ?o } }",
        limit=50,
        thing_ids=[ALPHA],
    )
    assert "Alpha" in construct["rdf"]
    assert "Beta" not in construct["rdf"]
    # What is said about the Thing uses the ID that its tenant knows.
    assert f"<{LAMP}>" in construct["rdf"]
    assert ALPHA not in construct["rdf"]


@pytest.mark.anyio
async def test_a_tenant_without_things_sees_nothing(store) -> None:
    response = await store.query(
        query=f"SELECT ?name WHERE {{ GRAPH ?g {{ ?s <{NAME}> ?name }} }}",
        limit=10,
        thing_ids=[],
    )
    assert response["rows"] == []


@pytest.mark.anyio
async def test_queries_without_a_thing_list_stay_unrestricted(store) -> None:
    response = await store.query(query=f"SELECT ?name WHERE {{ ?s <{NAME}> ?name }}", limit=10)
    assert _names(response) == ["Alpha", "Beta"]


@pytest.mark.anyio
async def test_the_http_endpoint_passes_the_thing_list_through(store) -> None:
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(), rdf_store=store))
    )
    payload = RdfQueryRequest(
        query=f"SELECT ?name WHERE {{ ?s <{NAME}> ?name }}", limit=10, thing_ids=[BETA]
    )
    with patch("wotbot.rdf.api.verify_internal_api_key"):
        response = await rdf_api.query_rdf(request, payload)  # type: ignore[arg-type]
    assert _names(response) == ["Beta"]


@pytest.mark.anyio
async def test_removing_a_thing_keeps_the_other_tenants(store) -> None:
    await store.process_event({"eventType": "remove", "id": LAMP, "tenantId": "alpha"})
    response = await store.query(query=f"SELECT ?name WHERE {{ ?s <{NAME}> ?name }}", limit=10)
    assert _names(response) == ["Beta"]


@pytest.mark.anyio
async def test_relative_references_resolve_against_the_things_own_id(tmp_path) -> None:
    store = RdfStoreService(str(tmp_path / "relative"))
    thing = _thing("#part", "Part") | {"id": "https://example.org/lamp"}
    await store.process_event({**thing, "eventType": "create", "tenantId": "alpha"})
    response = await store.query(query="SELECT ?s WHERE { ?s ?p ?o }", limit=1)
    assert response["rows"][0]["s"]["value"] == "https://example.org/lamp#part"


@pytest.mark.anyio
async def test_a_store_from_before_graphs_named_their_tenant_is_rebuilt_once(tmp_path) -> None:
    store = RdfStoreService(str(tmp_path / "old"))
    assert not await store.outdated()  # nothing to rebuild on a new installation
    await store.upsert_thing(LAMP, _thing(LAMP, "Old"))
    things = [(ALPHA, _thing(LAMP, "Alpha")), (BETA, _thing(LAMP, "Beta"))]
    with patch("wotbot.rdf.api._load_all_things", return_value=things) as load:
        await rdf_api._rebuild_if_outdated(store)
        await rdf_api._rebuild_if_outdated(store)
    load.assert_called_once()
    response = await store.query(query=f"SELECT ?name WHERE {{ ?s <{NAME}> ?name }}", limit=10)
    assert _names(response) == ["Alpha", "Beta"]


@pytest.mark.anyio
async def test_an_interrupted_rebuild_starts_again(tmp_path) -> None:
    store = RdfStoreService(str(tmp_path / "old"))
    await store.upsert_thing(LAMP, _thing(LAMP, "Old"))

    class Interrupted:
        """The store, until its last graph has been written."""

        def __init__(self, inner) -> None:
            self._inner = inner

        def __getattr__(self, name):
            if name == "named_graphs":
                raise RuntimeError("killed")
            return getattr(self._inner, name)

    inner, store._store = store._store, Interrupted(store._store)
    with pytest.raises(RuntimeError, match="killed"):
        await store.reindex([(ALPHA, _thing(LAMP, "Alpha"))])
    store._store = inner
    assert await store.outdated()
