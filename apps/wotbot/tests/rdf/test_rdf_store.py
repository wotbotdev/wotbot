from __future__ import annotations

import pytest

from wotbot.catalog.validation import validate_document
from wotbot.rdf.contexts import expand_cached_jsonld_contexts
from wotbot.rdf.iris import RDF_THING_GRAPH_PREFIX, thing_graph_iri
from wotbot.rdf.runtime import RdfStreamConfig
from wotbot.rdf.schema import AFFORDANCE_QUERY, summarize_schema
from wotbot.rdf.store import RdfStoreService, sparql_query_kind


def _jsonld_thing(thing_id: str, name: str) -> dict[str, object]:
    return {
        "@context": {
            "name": "http://schema.org/name",
            "kind": "http://example.com/kind",
        },
        "@id": thing_id,
        "id": thing_id,
        "name": name,
        "kind": "sensor",
    }


def _form(path: str, op: str) -> dict[str, object]:
    return {
        "href": f"urn:wotbot:virtual-things:{path}",
        "op": [op],
        "contentType": "application/json",
    }


def _minted_td() -> dict[str, object]:
    """A TD as WoTBot mints them for virtual Things."""
    return validate_document(
        {
            "@context": "https://www.w3.org/2022/wot/td/v1.1",
            "id": "urn:wotbot:virtual:room-1",
            "title": "Generated room observations",
            "description": "Computes room observations.",
            "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
            "security": "nosec_sc",
            "properties": {
                "latest_temperature": {
                    "type": "number",
                    "unit": "CEL",
                    "readOnly": True,
                    "forms": [_form("property", "readproperty")],
                }
            },
            "actions": {
                "query_history": {
                    "safe": True,
                    "input": {"type": "object"},
                    "forms": [_form("query_history", "invokeaction")],
                }
            },
        }
    )


def _values(response: dict[str, object], variable: str) -> list[str]:
    rows = response.get("rows")
    assert isinstance(rows, list)
    values: list[str] = []
    for row in rows:
        assert isinstance(row, dict)
        binding = row.get(variable)
        assert isinstance(binding, dict)
        value = binding.get("value")
        assert isinstance(value, str)
        values.append(value)
    return values


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_thing_graph_iri_encodes_thing_id():
    assert (
        thing_graph_iri("urn:wotbot:thing:acme:line 3 sensor")
        == f"{RDF_THING_GRAPH_PREFIX}urn%3Awotbot%3Athing%3Aacme%3Aline%203%20sensor"
    )


def test_sparql_query_kind_allows_only_read_queries():
    assert sparql_query_kind("PREFIX schema: <http://schema.org/> SELECT * WHERE { ?s ?p ?o }")
    assert (
        sparql_query_kind(
            """
            PREFIX brick: <https://brickschema.org/schema/Brick#>
            # A leading comment before the query form.
            SELECT * WHERE { ?s ?p ?o }
            """
        )
        == "SELECT"
    )
    assert sparql_query_kind("ASK WHERE { ?s ?p ?o }") == "ASK"
    assert (
        sparql_query_kind(
            "SELECT * WHERE { SERVICE <https://query.wikidata.org/sparql> { ?s ?p ?o } }"
        )
        == "SELECT"
    )

    with pytest.raises(ValueError, match="read-only"):
        sparql_query_kind("DELETE WHERE { ?s ?p ?o }")


@pytest.mark.anyio
async def test_rdf_store_rejects_service_queries(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))

    with pytest.raises(ValueError, match="SERVICE is not supported"):
        await store.query(
            query="SELECT * WHERE { SERVICE <https://example.com/sparql> { ?s ?p ?o } }",
            limit=10,
        )


@pytest.mark.anyio
async def test_rdf_store_ignores_service_text_in_strings(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))

    response = await store.query(
        query='SELECT ?label WHERE { BIND("SERVICE <x> { ?s ?p ?o }" AS ?label) }',
        limit=10,
    )

    assert _values(response, "label") == ["SERVICE <x> { ?s ?p ?o }"]


def test_cached_context_expansion_rejects_unknown_remote_contexts():
    with pytest.raises(ValueError, match="Unsupported remote JSON-LD context"):
        expand_cached_jsonld_contexts(
            {
                "@context": "https://example.com/not-cached/context",
                "@id": "urn:thing:unknown-context",
            }
        )


@pytest.mark.anyio
async def test_rdf_store_loads_each_thing_into_its_own_named_graph(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))
    await store.upsert_thing("urn:thing:beta", _jsonld_thing("urn:thing:beta", "Beta"))

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            SELECT ?graph ?name WHERE {
                GRAPH ?graph { ?thing schema:name ?name }
            }
            ORDER BY ?name
        """,
        limit=100,
    )

    assert response["type"] == "select"
    assert _values(response, "name") == ["Alpha", "Beta"]
    assert _values(response, "graph") == [
        thing_graph_iri("urn:thing:alpha"),
        thing_graph_iri("urn:thing:beta"),
    ]


@pytest.mark.anyio
async def test_rdf_store_loads_minted_td_with_cached_wot_context(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    thing_id = "urn:wotbot:virtual:room-1"

    await store.upsert_thing(thing_id, _minted_td())

    response = await store.query(
        query="""
            PREFIX td: <https://www.w3.org/2019/wot/td#>
            PREFIX hctl: <https://www.w3.org/2019/wot/hypermedia#>
            SELECT ?title ?propertyName ?actionName ?href WHERE {
                ?thing td:title ?title ;
                    td:hasPropertyAffordance ?property ;
                    td:hasActionAffordance ?action .
                ?property td:name ?propertyName .
                ?action td:name ?actionName .
                ?property td:hasForm ?form .
                ?form hctl:hasTarget ?href .
            }
        """,
        limit=100,
    )

    rows = response.get("rows")
    assert isinstance(rows, list)
    assert rows
    assert _values(response, "title")[0] == "Generated room observations"
    assert "latest_temperature" in _values(response, "propertyName")
    assert "query_history" in _values(response, "actionName")
    assert "urn:wotbot:virtual-things:property" in _values(response, "href")


@pytest.mark.anyio
async def test_rdf_store_queries_named_graphs_through_default_union(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))
    await store.upsert_thing("urn:thing:beta", _jsonld_thing("urn:thing:beta", "Beta"))

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            SELECT ?name WHERE {
                ?thing schema:name ?name .
            }
            ORDER BY ?name
        """,
        limit=10,
        use_default_graph_as_union=True,
    )

    assert _values(response, "name") == ["Alpha", "Beta"]


@pytest.mark.anyio
async def test_rdf_store_select_reports_truncation(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))
    await store.upsert_thing("urn:thing:beta", _jsonld_thing("urn:thing:beta", "Beta"))
    await store.upsert_thing("urn:thing:gamma", _jsonld_thing("urn:thing:gamma", "Gamma"))

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            SELECT ?name WHERE { ?thing schema:name ?name . }
            ORDER BY ?name
        """,
        limit=2,
    )

    assert _values(response, "name") == ["Alpha", "Beta"]
    assert response["truncated"] is True


@pytest.mark.anyio
async def test_rdf_store_serializes_construct_results(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            CONSTRUCT { ?thing schema:name ?name } WHERE {
                ?thing schema:name ?name .
            }
        """,
        limit=10,
    )

    assert response["type"] == "construct"
    assert response["format"] == "application/n-triples"
    assert '"Alpha"' in response["rdf"]


@pytest.mark.anyio
async def test_rdf_store_limits_construct_results(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))
    await store.upsert_thing("urn:thing:beta", _jsonld_thing("urn:thing:beta", "Beta"))

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            CONSTRUCT { ?thing schema:name ?name } WHERE {
                ?thing schema:name ?name .
            }
            ORDER BY ?name
        """,
        limit=1,
    )

    assert response["type"] == "construct"
    assert response["rdf"].count("schema.org/name") == 1
    assert response["truncated"] is True


@pytest.mark.anyio
async def test_rdf_store_update_replaces_only_target_graph(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Old Alpha"))
    await store.upsert_thing("urn:thing:beta", _jsonld_thing("urn:thing:beta", "Beta"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "New Alpha"))

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            SELECT ?name WHERE {
                ?thing schema:name ?name .
            }
            ORDER BY ?name
        """,
        limit=10,
    )

    assert _values(response, "name") == ["Beta", "New Alpha"]


@pytest.mark.anyio
async def test_rdf_store_delete_removes_only_target_graph(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha"))
    await store.upsert_thing("urn:thing:beta", _jsonld_thing("urn:thing:beta", "Beta"))

    await store.delete_thing("urn:thing:alpha")

    response = await store.query(
        query="""
            PREFIX schema: <http://schema.org/>
            SELECT ?name WHERE {
                ?thing schema:name ?name .
            }
        """,
        limit=10,
    )

    assert _values(response, "name") == ["Beta"]


@pytest.mark.anyio
async def test_rdf_store_process_event_handles_create_update_and_remove(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))

    await store.process_event(
        {
            **_jsonld_thing("urn:thing:alpha", "Alpha"),
            "eventType": "create",
            "hash": "abc",
        }
    )
    await store.process_event(
        {
            **_jsonld_thing("urn:thing:alpha", "Alpha Updated"),
            "eventType": "update",
            "hash": "def",
        }
    )

    updated = await store.query(
        query="PREFIX schema: <http://schema.org/> SELECT ?name WHERE { ?thing schema:name ?name }",
        limit=10,
    )
    assert _values(updated, "name") == ["Alpha Updated"]

    await store.process_event({"id": "urn:thing:alpha", "eventType": "remove"})
    removed = await store.query(
        query="PREFIX schema: <http://schema.org/> SELECT ?name WHERE { ?thing schema:name ?name }",
        limit=10,
    )
    assert removed["rows"] == []


@pytest.mark.anyio
async def test_rdf_store_reindex_reports_invalid_things_without_blocking_valid_ones(tmp_path):
    store = RdfStoreService(str(tmp_path / "rdf"))
    result = await store.reindex(
        [
            ("urn:thing:alpha", _jsonld_thing("urn:thing:alpha", "Alpha")),
            (
                "urn:thing:bad",
                {
                    "@context": "https://example.com/not-cached/context",
                    "@id": "urn:thing:bad",
                },
            ),
        ]
    )

    assert result.indexed == 1
    assert result.failed == 1
    assert result.errors[0]["thing_id"] == "urn:thing:bad"

    response = await store.query(
        query="PREFIX schema: <http://schema.org/> SELECT ?name WHERE { ?thing schema:name ?name }",
        limit=10,
    )
    assert _values(response, "name") == ["Alpha"]


def test_rdf_stream_config_reads_settings_values():
    class Settings:
        THING_EVENTS_STREAM = "thing_events"
        RDF_EVENTS_GROUP = "rdf_group"
        RDF_EVENTS_CONSUMER = "consumer_a"
        RDF_EVENTS_BATCH_SIZE = 25
        RDF_EVENTS_POLL_BLOCK_MS = 3000
        RDF_EVENTS_CLAIM_IDLE_MS = 45000
        RDF_EVENTS_RETRY_SECONDS = 7

    assert RdfStreamConfig.from_settings(Settings()) == RdfStreamConfig(
        stream="thing_events",
        group="rdf_group",
        consumer="consumer_a",
        batch_size=25,
        poll_block_ms=3000,
        claim_idle_ms=45000,
        retry_seconds=7,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("language", [None, "en"])
async def test_the_query_given_to_the_model_finds_things_by_property(tmp_path, language):
    document = _minted_td()
    if language:
        # Virtual Things declare one, which tags their names.
        document["@context"] = [document["@context"], {"@language": language}]
    store = RdfStoreService(str(tmp_path / "rdf"))
    await store.upsert_thing("urn:wotbot:virtual:room-1", document)

    note = summarize_schema(class_rows=[], predicate_rows=[], limit=1)["note"]
    assert AFFORDANCE_QUERY in note
    found = await store.query(
        query=AFFORDANCE_QUERY.replace("<name>", "latest_temperature"), limit=10
    )
    assert _values(found, "thing") == ["urn:wotbot:virtual:room-1"]
    missing = await store.query(query=AFFORDANCE_QUERY.replace("<name>", "other"), limit=10)
    assert missing["rows"] == []
