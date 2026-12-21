from urllib.parse import quote, unquote

from wotbot.tenants.thing_ids import parse_internal_thing_id

RDF_THING_GRAPH_PREFIX = "urn:wotbot:rdf:thing:"


def thing_graph_iri(internal_id: str) -> str:
    """Return the named graph IRI used to store one tenant's Thing Description."""
    return f"{RDF_THING_GRAPH_PREFIX}{quote(internal_id, safe='')}"


def is_thing_graph_iri(iri: str) -> bool:
    """Whether a graph belongs to a Thing of a tenant (older ones lack the tenant)."""
    if not iri.startswith(RDF_THING_GRAPH_PREFIX):
        return False
    return parse_internal_thing_id(unquote(iri.removeprefix(RDF_THING_GRAPH_PREFIX))) is not None
