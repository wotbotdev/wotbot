from typing import Any

from wotbot.catalog.models import ThingDocument, ThingRecord
from wotbot.catalog.store import serialize_document
from wotbot.tenants.thing_ids import internal_thing_id


def serialize_thing(
    record: ThingRecord,
    *,
    include_document: bool = False,
    internal: bool = False,
) -> dict[str, Any]:
    """A Thing for an API response; ``internal`` names it as the services do."""
    thing: dict[str, Any] = {
        "id": internal_thing_id(record.id, record.tenant_id) if internal else record.id,
        "title": record.title,
        "description": record.description,
        "tags": record.tags,
        "origin": {
            "kind": record.origin_kind,
            **(
                {
                    "provider": record.origin_provider,
                    "external_id": record.origin_external_id,
                    **({"source_id": record.origin_source_id} if record.origin_source_id else {}),
                }
                if record.origin_kind == "discovery"
                else {}
            ),
        },
    }

    if include_document:
        thing["document"] = _internal_document(record) if internal else serialize_document(record)

    return thing


def _internal_document(record: ThingRecord) -> ThingDocument:
    from wotbot.discovery.providers.base import readdress_provider_actions

    internal_id = internal_thing_id(record.id, record.tenant_id)
    document = readdress_provider_actions(serialize_document(record), record.id, internal_id)
    return {**document, "id": internal_id}
