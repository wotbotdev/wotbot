"""The schema WoTBot 0.4.0 starts from, and what it refuses."""

from __future__ import annotations

from importlib.resources import files

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from wotbot.catalog.service import ThingCatalogWriteService
from wotbot.core.config import get_settings
from wotbot.core.database import (
    UnsupportedDatabaseError,
    _refuse_unknown_schema,
    get_connection_pool,
    get_session_factory,
    psycopg_conninfo,
)
from wotbot.discovery.source_models import SourceRecord
from wotbot.discovery.source_store import (
    count_source_dependents,
    delete_source,
    get_source,
    get_source_credential,
    insert_source,
    set_source_credential,
)

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def clear_agent_artifacts(integration_environment):
    # Task provenance is a soft reference, so the shared fixture's thread
    # truncation does not remove artifacts left by other integration modules.

    with get_connection_pool().connection() as connection:
        connection.execute("TRUNCATE a2a_artifacts, panels, panel_data CASCADE")


def _alembic_config() -> Config:
    return Config(str(files("wotbot") / "alembic.ini"))


def _source(source_id: str = "urn:wotbot:source:udata:test") -> SourceRecord:
    return SourceRecord(
        id=source_id,
        provider="udata",
        external_id="https://data.example",
        title="Example data",
        description="Example catalog",
        tags=["example"],
        config={"url": "https://data.example"},
        network_access="public",
        security_name="source_sc",
        security_scheme="apikey",
    )


def _resource_td(thing_id: str = "urn:test:resource") -> dict:
    return {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": thing_id,
        "title": "Resource",
        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
        "security": "nosec_sc",
    }


def test_alembic_metadata_has_no_pending_schema_drift(integration_environment) -> None:
    command.check(_alembic_config())


def test_the_schema_has_one_line_of_revisions() -> None:
    script = ScriptDirectory.from_config(_alembic_config())
    assert script.get_heads() == ["0002_login_claims_issued_at"]
    assert script.get_revision("0001_initial").down_revision is None


@pytest.mark.parametrize("stamped, refused", [("0020_remove_jobs", True), ("0001_initial", False)])
def test_databases_of_older_versions_are_refused(integration_environment, stamped, refused) -> None:
    with psycopg.connect(psycopg_conninfo(get_settings().registry_database_url)) as connection:
        # A temporary table shadows the real one for this connection only.
        connection.execute("CREATE TEMP TABLE alembic_version (version_num text)")
        connection.execute("INSERT INTO alembic_version VALUES (%s)", (stamped,))
        if refused:
            with pytest.raises(UnsupportedDatabaseError, match="0.3 or earlier"):
                _refuse_unknown_schema(connection, _alembic_config())
        else:
            _refuse_unknown_schema(connection, _alembic_config())
        connection.rollback()


def test_a_new_database_has_the_default_tenant(integration_environment) -> None:
    with get_connection_pool().connection() as connection:
        tenants = connection.execute("SELECT id, status FROM tenants").fetchall()
    assert {"id": "default", "status": "active"} in tenants


def test_source_registry_and_resource_origin_are_separate_and_idempotent(
    integration_environment,
) -> None:
    with get_session_factory()() as session:
        source = insert_source(session, _source())
        session.commit()
        assert session.scalar(text("SELECT count(*) FROM things")) == 0
        assert session.scalar(text("SELECT count(*) FROM thing_event_outbox")) == 0
        service = ThingCatalogWriteService(session)
        first, created = service.create_discovered(
            _resource_td(),
            provider="udata",
            external_id="roads",
            source_id=source.id,
        )
        second, created_again = service.create_discovered(
            _resource_td(),
            provider="udata",
            external_id="roads",
            source_id=source.id,
        )
        manual = service.create(
            {
                **_resource_td("urn:test:manual"),
                "origin": {"kind": "discovery", "source_id": "forged"},
                "source": "forged",
            }
        )

    assert created is True
    assert created_again is False
    assert first.id == second.id
    assert first.origin_source_id == source.id
    assert first.origin_provider == "udata"
    assert first.origin_external_id == "roads"
    assert "origin" not in first.document
    assert "source" not in first.document
    assert manual.origin_kind == "manual"


def test_source_identity_foreign_keys_and_credential_cleanup(
    integration_environment,
) -> None:
    with get_session_factory()() as session:
        source = insert_source(session, _source())
        set_source_credential(
            session,
            source_id=source.id,
            security_name="source_sc",
            scheme="apikey",
            credentials={"apiKey": "secret"},
        )
        session.commit()

        with pytest.raises(IntegrityError):
            insert_source(session, _source("urn:wotbot:source:udata:duplicate"))
        session.rollback()

        thing, _ = ThingCatalogWriteService(session).create_discovered(
            _resource_td(),
            provider="udata",
            external_id="roads",
            source_id=source.id,
        )
        assert count_source_dependents(session, source.id) == 1
        with pytest.raises(IntegrityError):
            delete_source(session, source.id)
            session.commit()
        session.rollback()

        ThingCatalogWriteService(session).delete(thing.id)
        assert delete_source(session, source.id) is True
        session.commit()
        assert get_source(session, source.id) is None
        assert (
            get_source_credential(
                session,
                source_id=source.id,
                security_name="source_sc",
            )
            is None
        )
