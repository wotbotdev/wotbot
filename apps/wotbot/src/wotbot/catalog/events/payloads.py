from wotbot.catalog.models import ThingRecord
from wotbot.catalog.store import serialize_document
from wotbot.tenants import current_tenant_id

# Consumers that derive data from the event (search indexer, RDF store) run
# outside any request and use this field to write into the right tenant.
# It is not part of the Thing Description; normalize_thing_td_payload drops it.
TENANT_EVENT_KEY = "tenantId"


def build_change_event(event_type: str, record: ThingRecord) -> dict[str, object]:
    return {
        **serialize_document(record),
        "eventType": event_type,
        "hash": record.document_hash,
        TENANT_EVENT_KEY: record.tenant_id,
    }


def build_remove_event(thing_id: str, tenant_id: str | None = None) -> dict[str, str]:
    """``tenant_id`` is the removed Thing's tenant (by default the current one)."""
    return {
        "eventType": "remove",
        "id": thing_id,
        TENANT_EVENT_KEY: tenant_id or current_tenant_id(),
    }
