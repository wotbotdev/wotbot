from __future__ import annotations

from datetime import timedelta
from importlib.resources import files
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from wotbot.agent_api.models import AgentArtifactRecord
from wotbot.agent_api.store import TaskStore
from wotbot.agent_api.types import TaskState
from wotbot.catalog.service import ThingCatalogWriteService
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.time import utc_now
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


def test_panel_migrations_extend_the_agent_execution_schema() -> None:
    script = ScriptDirectory.from_config(_alembic_config())
    assert script.get_heads() == ["0020_remove_jobs"]
    assert script.get_revision("head").down_revision == "0019_retire_raw_mcp"
    assert script.get_revision("0019_retire_raw_mcp").down_revision == "0018_group_admins"
    assert script.get_revision("0018_group_admins").down_revision == "0017_session_checks"
    assert script.get_revision("0015_groups").down_revision == "0014_run_token_visibility"
    assert script.get_revision("0014_run_token_visibility").down_revision == (
        "0013_things_per_tenant"
    )
    assert script.get_revision("0013_things_per_tenant").down_revision == "0012_multi_tenancy"
    revisions = list(script.iterate_revisions("0008_agent_execution", "0007_add_thing_origin"))
    assert [revision.revision for revision in revisions] == ["0008_agent_execution"]


def _agent_owner() -> str:
    from wotbot.api_keys.store import create_api_key

    with get_session_factory()() as session:
        key, _ = create_api_key(session, "user", "migration test", ["agent:invoke"])
        return key.id


def _agent_request():
    return {"message": {"messageId": "shared-id", "parts": [{"text": "Hello"}]}}


def test_branch_head_can_be_restamped_without_changing_retained_agent_data() -> None:
    config = _alembic_config()
    store = TaskStore()
    owner = _agent_owner()
    task = store.admit(owner, _agent_request()).task
    artifact_id = str(uuid4())
    with get_session_factory()() as session:
        session.add(
            AgentArtifactRecord(
                id=artifact_id,
                task_id=task.id,
                owner=owner,
                name="Retained export",
                media_type="image/png",
                artifact_metadata={"kind": "image"},
                legacy_content=b"retained bytes",
                created_at=utc_now(),
                expires_at=utc_now() + timedelta(days=1),
            )
        )
        session.commit()
    # Seed with the current ORM, then reproduce the retained legacy schema.
    command.downgrade(config, "0008_agent_execution")
    with get_connection_pool().connection() as connection:
        connection.execute("UPDATE alembic_version SET version_num = '0011_agent_message_family'")
    # --purge permits adopting the squashed revision even though the old
    # feature-branch revision is no longer present in the migration graph.
    command.stamp(config, "0008_agent_execution", purge=True)
    init_db()
    init_db()
    command.check(config)
    assert store.get(owner, task.id) == task
    replay = store.admit(owner, _agent_request())
    assert not replay.execute and replay.task == task
    with get_session_factory()() as session:
        assert session.get(AgentArtifactRecord, artifact_id).legacy_content == b"retained bytes"


def test_agent_downgrade_preserves_retained_tasks() -> None:
    store = TaskStore()
    owner = _agent_owner()
    admitted = store.admit(owner, _agent_request())
    # Completed results and their retry identities still require this schema.
    admitted.task.status.state = TaskState.TASK_STATE_COMPLETED
    store.save(owner, admitted.task)
    with pytest.raises(RuntimeError, match="agent execution records remain"):
        command.downgrade(_alembic_config(), "0007_add_thing_origin")
    assert store.get(owner, admitted.task.id) == admitted.task
    assert not store.admit(owner, _agent_request()).execute
    command.check(_alembic_config())


def test_retiring_raw_mcp_drops_and_restores_subscription_leases() -> None:
    config = _alembic_config()
    command.downgrade(config, "0018_group_admins")
    try:
        assert "agent_subscriptions" in inspect(get_sqlalchemy_engine()).get_table_names()
        # The runtime role may use the restored table again.
        with get_session_factory()() as session:
            assert session.execute(text("SELECT count(*) FROM agent_subscriptions")).scalar() == 0
    finally:
        command.upgrade(config, "head")
    assert "agent_subscriptions" not in inspect(get_sqlalchemy_engine()).get_table_names()


_JOB_TABLES = {"jobs", "job_runs", "job_run_events", "virtual_record_things", "virtual_records"}


def test_removing_jobs_drops_their_tables_record_things_and_threads() -> None:
    config = _alembic_config()
    command.downgrade(config, "0019_retire_raw_mcp")
    try:
        with get_connection_pool().connection() as conn:
            conn.execute("""INSERT INTO threads (id, title, created_at, updated_at, kind, visible,
                job_id) VALUES ('job:kept-chat', 'Job', '', '', 'job', false, 'report'),
                ('kept-chat', 'Chat', '', '', 'chat', true, NULL)""")
            conn.execute("""INSERT INTO jobs (id, name, created_from_thread_id, job_thread_id,
                action, trigger_kind, trigger, output, created_at, updated_at)
                VALUES ('report', 'Report', 'kept-chat', 'job:kept-chat', '{"kind":"prompt"}',
                'time', '{"kind":"time"}', '{"kind":"narrative"}', now(), now())""")
            conn.execute("""INSERT INTO virtual_record_things (id, source_job_id, record_schema,
                title) VALUES ('virtual:records:report', 'report', '{}', 'Records')""")
            conn.execute("""INSERT INTO virtual_records (id, thing_id, schema_version,
                source_job_id, source_run_id, recorded_at, data)
                VALUES ('record', 'virtual:records:report', 1, 'report', 'run', now(), '{}')""")
            for thing, kind in (("virtual:records:report", "record"), ("kept-virtual", "computed")):
                conn.execute(
                    """INSERT INTO virtual_things (id, title, abstract_td, version)
                    VALUES (%s, 'Virtual', '{}', 3)""",
                    (thing,),
                )
                conn.execute(
                    """INSERT INTO virtual_thing_bindings
                    (id, thing_id, affordance_type, affordance_name, kind)
                    VALUES (%s, %s, 'property', 'value', %s)""",
                    (f"{thing}-binding", thing, kind),
                )
            conn.execute(
                """UPDATE tenants SET features = '{"automation": false, "panels": false}'
                WHERE id = 'default'"""
            )
            conn.execute("""INSERT INTO api_keys (id, key_prefix, key_hash, name, scopes, user_id,
                tenant_id) VALUES ('jobs-key', 'jobs', 'jobs-hash', 'Jobs',
                '["things:read", "jobs:manage"]', 'admin', 'default')""")
            conn.execute("TRUNCATE thing_event_outbox")
    finally:
        command.upgrade(config, "head")
    try:
        command.check(config)
        inspector = inspect(get_sqlalchemy_engine())
        assert _JOB_TABLES.isdisjoint(inspector.get_table_names())
        assert "job_id" not in {column["name"] for column in inspector.get_columns("threads")}
        with get_connection_pool().connection() as conn:
            assert [row["id"] for row in conn.execute("SELECT id FROM threads")] == ["kept-chat"]
            assert [row["id"] for row in conn.execute("SELECT id FROM virtual_things")] == [
                "kept-virtual"
            ]
            assert [
                row["thing_id"]
                for row in conn.execute("SELECT thing_id FROM virtual_thing_bindings")
            ] == ["kept-virtual"]
            # The servient and the search index hear of the deletion as of any other.
            events = conn.execute(
                "SELECT event_type, thing_id, event_hash, payload_json FROM thing_event_outbox"
            ).fetchall()
            assert [(e["event_type"], e["thing_id"], e["event_hash"]) for e in events] == [
                ("virtualThingDefinitionChanged", "virtual:records:report", "virtual-definition:3")
            ]
            payload = events[0]["payload_json"]
            assert payload["action"] == "delete" and payload["tenantId"] == "default"
            assert payload["internalId"] == "urn:wotbot:thing:default:virtual:records:report"
            assert conn.execute("SELECT features FROM tenants WHERE id = 'default'").fetchone() == {
                "features": {"panels": False}
            }
            assert conn.execute("SELECT scopes FROM api_keys WHERE id = 'jobs-key'").fetchone() == {
                "scopes": ["things:read"]
            }

        # The downgrade brings back the empty tables, usable by the runtime role.
        command.downgrade(config, "0019_retire_raw_mcp")
        with get_session_factory()() as session:
            for table in _JOB_TABLES:
                assert session.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0
        assert "job_id" in {
            column["name"] for column in inspect(get_sqlalchemy_engine()).get_columns("threads")
        }
    finally:
        command.upgrade(config, "head")
        with get_connection_pool().connection() as conn:
            conn.execute("DELETE FROM api_keys WHERE id = 'jobs-key'")
            conn.execute("TRUNCATE threads, virtual_things, thing_event_outbox CASCADE")
            conn.execute("UPDATE tenants SET features = '{}' WHERE id = 'default'")


def test_discovery_source_migration_downgrades_and_upgrades(
    integration_environment,
) -> None:
    config = _alembic_config()
    command.downgrade(config, "0006_virtual_thing_shared_state")
    inspector = inspect(get_sqlalchemy_engine())
    assert "discovery_sources" not in inspector.get_table_names()
    assert "origin_source_id" not in {column["name"] for column in inspector.get_columns("things")}

    command.upgrade(config, "head")
    inspector = inspect(get_sqlalchemy_engine())
    assert "discovery_sources" in inspector.get_table_names()
    assert "discovery_source_credentials" in inspector.get_table_names()
    assert "origin_source_id" in {column["name"] for column in inspector.get_columns("things")}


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


def test_a2a_migration_preserves_existing_chat_panels_and_virtual_ownership(
    integration_environment,
) -> None:
    from wotbot.core.time import utc_now
    from wotbot.panels.service import PanelService
    from wotbot.threads.store import ThreadStore
    from wotbot.virtual_things.db import VirtualThing

    config = _alembic_config()
    store = ThreadStore()
    now = utc_now()
    # Seed the original fields at head so the virtual Thing model can use its
    # tenant default before the first downgrade to 0007.
    stamp = now.isoformat()
    with get_session_factory()() as session:
        session.execute(
            text(
                "INSERT INTO threads (id, title, created_at, updated_at, kind, visible)"
                " VALUES (:id, :title, :created_at, :updated_at, 'chat', true)"
            ),
            {
                "id": "preserved-chat",
                "title": "My conversation",
                "created_at": stamp,
                "updated_at": stamp,
            },
        )
        session.commit()
    chat_id = "preserved-chat"
    with get_session_factory()() as session:
        # Use the pre-migration shape: the current ORM also has attachment columns.
        panel = {"id": str(uuid4())}
        session.execute(
            text(
                "INSERT INTO panels (id,title,html,capabilities,source_thread_id) "
                "VALUES (:id,'Preserved','<p>Edited</p>','[]',:thread)"
            ),
            {"id": panel["id"], "thread": chat_id},
        )
        for number, markup in ((1, "<p>Original</p>"), (2, "<p>Edited</p>")):
            session.execute(
                text(
                    "INSERT INTO panel_versions (id,panel_id,version,source,title,html,capabilities) "
                    "VALUES (:id,:panel_id,:version,:source,'Preserved',:html,'[]')"
                ),
                {
                    "id": str(uuid4()),
                    "panel_id": panel["id"],
                    "version": number,
                    "source": "initial" if number == 1 else "manual",
                    "html": markup,
                },
            )
        session.add(
            VirtualThing(
                id="preserved-virtual",
                title="Virtual",
                owner_thread_id=chat_id,
                abstract_td={},
                shared_state={"value": 42},
            )
        )
        session.commit()
    command.downgrade(config, "0007_add_thing_origin")
    # The feature migration must preserve unrelated data in both directions,
    # and remain safe to apply again after a clean downgrade.
    for _ in range(2):
        command.upgrade(config, "head")
        command.check(config)
        preserved = store.get(chat_id)
        assert preserved["title"] == "My conversation" and preserved["kind"] == "chat"
        with get_session_factory()() as session:
            service = PanelService(session)
            versions = service.list_versions(panel["id"])["items"]
            assert [version["version"] for version in versions] == [2, 1]
            assert all(version["data"] == {} for version in versions)
            assert service.get_panel(panel["id"], include_html=True)["html"] == "<p>Edited</p>"
            virtual = session.get(VirtualThing, ("default", "preserved-virtual"))
            assert virtual.owner_thread_id == chat_id
            assert virtual.shared_state == {"value": 42}
        command.downgrade(config, "0007_add_thing_origin")
        inspector = inspect(get_sqlalchemy_engine())
        assert not {
            "a2a_tasks",
            "a2a_messages",
            "a2a_artifacts",
            "agent_subscriptions",
        }.intersection(inspector.get_table_names())
        assert not {"owner_api_key_id", "legacy_a2a_context_id"}.intersection(
            column["name"] for column in inspector.get_columns("threads")
        )
    command.upgrade(config, "head")


def test_offline_tenant_upgrade_binds_default_and_bootstrap_hash(monkeypatch):
    from io import StringIO

    from wotbot.api_keys.store import hash_api_key
    from wotbot.core.config import get_settings

    token = "offline-bootstrap-token"
    monkeypatch.setattr(get_settings(), "init_admin_token", token)
    config = _alembic_config()
    output = StringIO()
    config.output_buffer = output
    command.upgrade(config, "0011_panel_narrow_screenshot:head", sql=True)
    sql = output.getvalue()
    assert "Migrate mixed virtual Things before removing jobs" in sql
    assert "UPDATE api_keys SET tenant_id = 'default'" in sql
    assert f"key_hash IS DISTINCT FROM '{hash_api_key(token)}'" in sql
    assert token not in sql


def test_upgrade_from_0011_recognizes_bootstrap_key_without_platform_scope(monkeypatch, capsys):
    import json

    from wotbot.api_keys.store import hash_api_key
    from wotbot.auth.providers import get_api_key_user_from_token
    from wotbot.core.config import get_settings
    from wotbot.tenants.preflight import main as inventory

    config = _alembic_config()
    token = "release-bootstrap-token"
    monkeypatch.setattr(get_settings(), "init_admin_token", token)
    command.downgrade(config, "0011_panel_narrow_screenshot")
    try:
        # A key issued by the bootstrap account can have the same name and user ID.
        with get_connection_pool().connection() as conn:
            for key, raw in (("bootstrap", token), ("integration", "tenant-token")):
                conn.execute(
                    """INSERT INTO api_keys (id, key_prefix, key_hash, name, scopes, user_id)
                    VALUES (%s, %s, %s, 'Init Admin Token', '["agent:invoke","things:write"]', 'init-admin')""",
                    (key, raw[:12], hash_api_key(raw)),
                )
            conn.execute("""INSERT INTO threads
                (id, title, created_at, updated_at, kind, visible, owner_api_key_id)
                VALUES ('source', 'Agent', now()::text, now()::text, 'a2a', false, 'bootstrap'),
                ('other', 'Tool', now()::text, now()::text, 'mcp_raw', false, 'integration')""")
            conn.execute("""INSERT INTO jobs (id, name, created_from_thread_id, job_thread_id,
                action, trigger_kind, trigger, output, created_at, updated_at, next_run_at)
                VALUES ('legacy-job', 'Report', 'source', 'job:legacy', '{"kind":"prompt"}',
                'time', '{"kind":"time"}', '{"kind":"narrative"}', now(), now(), now()),
                ('other-job', 'Sync', 'other', 'job:other', '{"kind":"prompt"}',
                'time', '{"kind":"time"}', '{"kind":"narrative"}', now(), now(), now())""")
            conn.execute("""INSERT INTO things (id, title, document, document_hash)
                VALUES ('lamp', 'Lamp', '{}', 'hash')""")
            conn.execute("""INSERT INTO panels (id, title, html, capabilities, source_thread_id)
                VALUES ('report', 'Report', '<p>Report</p>', '[]', 'source')""")
        inventory()
        output = capsys.readouterr().out
    finally:
        command.upgrade(config, "0019_retire_raw_mcp")
    try:
        with get_connection_pool().connection() as conn:
            jobs = {
                row["id"]: row
                for row in conn.execute(
                    """SELECT id, enabled, requires_reassignment, owner_api_key_id, next_run_at,
                    queue_revision FROM jobs"""
                )
            }
    finally:
        command.upgrade(config, "head")

    report = json.loads(output)
    assert [row["id"] for row in report["keys_requiring_replacement"]] == ["bootstrap"]
    assert [row["id"] for row in report["jobs"]] == ["legacy-job"]
    assert [row["id"] for row in report["threads"]] == ["source"]
    assert report["panels"] == [{"id": "report", "owner_api_key_id": "bootstrap"}]
    assert token not in output and hash_api_key(token) not in output
    principal = get_api_key_user_from_token(token)
    assert principal.tenant_id is None and principal.scopes == ["platform:manage"]
    other = get_api_key_user_from_token("tenant-token")
    assert other.tenant_id == "default"
    assert other.scopes == ["agent:invoke", "things:write", "things:operate"]
    with get_connection_pool().connection() as conn:
        assert conn.execute(
            "SELECT tenant_id, owner_api_key_id FROM panels WHERE id='report'"
        ).fetchone() == {"tenant_id": "default", "owner_api_key_id": "bootstrap"}
        assert conn.execute(
            "SELECT tenant_id, user_id, level FROM thing_shares WHERE thing_id='lamp'"
        ).fetchall() == [{"tenant_id": "default", "user_id": None, "level": "view"}]
    # Until 0020 removed jobs, 0012 paused those of the bootstrap key.
    assert jobs["other-job"]["enabled"] and not jobs["other-job"]["requires_reassignment"]
    assert jobs["other-job"]["owner_api_key_id"] == "integration"
    assert {
        key: jobs["legacy-job"][key]
        for key in ("enabled", "requires_reassignment", "next_run_at", "queue_revision")
    } == {"enabled": False, "requires_reassignment": True, "next_run_at": None, "queue_revision": 1}


def test_upgrade_keeps_owners_and_pauses_jobs_of_unknown_origin(capsys):
    import json

    from wotbot.tenants.preflight import main as inventory

    config = _alembic_config()
    command.downgrade(config, "0011_panel_narrow_screenshot")
    try:
        with get_connection_pool().connection() as conn:
            for key, scopes, active in (
                ("agent", ["agent:invoke"], True),
                ("editor", ["agent:invoke", "things:read", "things:write"], True),
                ("reader", ["things:read"], True),
                ("revoked", ["agent:invoke"], False),
                ("platform", ["platform:manage"], True),
            ):
                conn.execute(
                    """INSERT INTO api_keys
                    (id, key_prefix, key_hash, name, scopes, user_id, is_active)
                    VALUES (%s, %s, %s, %s, %s, 'admin', %s)""",
                    (key, key, key, key, json.dumps(scopes), active),
                )
            conn.execute("""INSERT INTO threads
                (id, title, created_at, updated_at, kind, visible, owner_api_key_id) VALUES
                ('of-agent', 'A', '', '', 'a2a', false, 'agent'),
                ('of-revoked', 'A', '', '', 'a2a', false, 'revoked'),
                ('chat', 'Chat', '', '', 'chat', true, NULL)""")
            # Agent conversations are deleted after a while, unlike what they made.
            for job, source in (
                ("by-agent", "of-agent"),
                ("by-job", "run-by-agent"),
                ("by-job-of-job", "run-by-job"),
                ("by-revoked", "of-revoked"),
                ("in-chat", "chat"),
                ("without-chat", "manual:without-chat"),
                ("unknown", "deleted"),
                ("by-unknown", "run-unknown"),
            ):
                conn.execute(
                    """INSERT INTO jobs (id, name, created_from_thread_id, job_thread_id, action,
                    trigger_kind, trigger, output, created_at, updated_at, next_run_at)
                    VALUES (%s, 'Report', %s, %s, '{"kind":"prompt"}', 'time', '{"kind":"time"}',
                    '{"kind":"narrative"}', now(), now(), now())""",
                    (job, source, f"run-{job}"),
                )
            for panel, source in (
                ("from-job", "run-by-job"),
                ("from-chat", "chat"),
                ("listed", "deleted"),
                ("changed", "deleted"),
                ("other", "deleted"),
            ):
                conn.execute(
                    """INSERT INTO panels (id, title, html, capabilities, source_thread_id)
                    VALUES (%s, 'Panel', '', '[]', %s)""",
                    (panel, source),
                )
            # The agent API still lists its first version, or one it changed later.
            for panel, version in (("listed", 1), ("changed", 2), ("from-chat", 1)):
                conn.execute(
                    """INSERT INTO panel_versions (id, panel_id, version, title, html, capabilities)
                    VALUES (%s, %s, %s, 'Panel', '', '[]')""",
                    (panel, panel, version),
                )
                conn.execute(
                    """INSERT INTO a2a_artifacts (id, task_id, owner, panel_version_id, name,
                    media_type, metadata, created_at)
                    VALUES (%s, 'task', 'agent', %s, 'Panel', 'text/html', '{}', now())""",
                    (panel, panel),
                )
        inventory()
        report = json.loads(capsys.readouterr().out)
    finally:
        command.upgrade(config, "0019_retire_raw_mcp")
    try:
        with get_connection_pool().connection() as conn:
            jobs = {
                row["id"]: (row["owner_api_key_id"], row["enabled"], row["requires_reassignment"])
                for row in conn.execute("SELECT * FROM jobs")
            }
    finally:
        command.upgrade(config, "head")

    def ids(section):
        return [row["id"] for row in report[section]]

    assert {row["id"]: row["missing"] for row in report["agent_keys_losing_tools"]} == {
        "agent": [
            "things:read",
            "things:operate",
            "things:write",
            "things:delete",
            "search:read",
            "sources:manage",
        ],
        "editor": ["things:delete", "search:read", "sources:manage"],
    }
    assert ids("jobs_of_agent_keys_losing_tools") == ["by-agent", "by-job", "by-job-of-job"]
    assert ids("jobs_of_revoked_keys") == ["by-revoked"]
    assert ids("jobs_paused_without_conversation") == ["by-unknown", "unknown"]
    assert ids("jobs") == ids("panels") == []

    with get_connection_pool().connection() as conn:
        panels = {
            row["id"]: row["owner_api_key_id"] for row in conn.execute("SELECT * FROM panels")
        }
        conn.execute("TRUNCATE api_keys, threads, panels, a2a_artifacts CASCADE")
    assert jobs == {
        "by-agent": ("agent", True, False),
        "by-job": ("agent", True, False),
        "by-job-of-job": ("agent", True, False),
        "by-revoked": ("revoked", True, False),
        "in-chat": (None, True, False),
        "without-chat": (None, True, False),
        "unknown": (None, False, True),
        "by-unknown": (None, False, True),
    }
    assert panels == {
        "from-job": "agent",
        "from-chat": None,
        "listed": "agent",
        "changed": None,
        "other": None,
    }


def test_platform_upgrade_preserves_history_and_pauses_jobs_of_platform_keys(capsys):
    import json

    from wotbot.api_keys.store import create_api_key
    from wotbot.auth.providers import get_agent_principal, get_api_key_user_from_token
    from wotbot.tenants.preflight import main as inventory
    from wotbot.users.store import create_user

    config = _alembic_config()
    with get_session_factory()() as session:
        mixed, raw = create_api_key(session, "legacy", "mixed", ["agent:invoke"])
    command.downgrade(config, "0011_panel_narrow_screenshot")
    try:
        with get_connection_pool().connection() as conn:
            conn.execute(
                "UPDATE api_keys SET scopes=%s::jsonb WHERE id=%s",
                (json.dumps(["platform:manage", "agent:invoke"]), mixed.id),
            )
            conn.execute(
                """INSERT INTO threads
                (id, title, created_at, updated_at, kind, visible, owner_api_key_id)
                VALUES ('mixed-source', 'Agent', now()::text, now()::text, 'a2a', false, %s)""",
                (mixed.id,),
            )
            conn.execute("""INSERT INTO jobs (id, name, created_from_thread_id, job_thread_id,
                action, trigger_kind, trigger, output, created_at, updated_at, next_run_at)
                VALUES ('migrated-job', 'Report', 'mixed-source', 'job:migrated',
                '{"kind":"prompt"}', 'time', '{"kind":"time"}', '{"kind":"narrative"}',
                now(), now(), now())""")
        inventory()
        report = capsys.readouterr().out
        assert "migrated-job" in report and mixed.id in report and raw not in report
    finally:
        command.upgrade(config, "0019_retire_raw_mcp")
    try:
        with get_connection_pool().connection() as conn:
            job = conn.execute(
                "SELECT enabled, requires_reassignment FROM jobs WHERE id='migrated-job'"
            ).fetchone()
    finally:
        command.upgrade(config, "head")
    # Until 0020 removed jobs, those of a platform key waited for an administrator.
    assert job == {"enabled": False, "requires_reassignment": True}
    with get_session_factory()() as session:
        create_user(session, email="owner@example.org", role="admin")
        session.commit()
        assert (
            session.scalar(text("SELECT owner_api_key_id FROM threads WHERE id='mixed-source'"))
            == mixed.id
        )
        assert not session.scalar(
            text("select has_table_privilege(current_user, 'platform_audit','DELETE')")
        )
    principal = get_api_key_user_from_token(raw)
    assert principal.tenant_id is None and principal.scopes == ["platform:manage"]
    assert get_agent_principal(mixed.id) is None


@pytest.mark.parametrize("client_id, expected", [("legacy-ui", "legacy"), ("", None)])
def test_upgrade_assigns_default_tenant_provider(monkeypatch, capsys, client_id, expected):
    import json

    from wotbot.core.config import get_settings
    from wotbot.tenants.preflight import main as inventory

    config = _alembic_config()
    monkeypatch.setattr(get_settings(), "oidc_issuer", "https://login.example.org")
    monkeypatch.setattr(get_settings(), "oidc_client_id", client_id)
    command.downgrade(config, "0011_panel_narrow_screenshot")
    try:
        inventory()
        report = json.loads(capsys.readouterr().out)
        assert report["authentication"]["default_tenant_provider"] == expected
    finally:
        command.upgrade(config, "head")
    with get_connection_pool().connection() as conn:
        assert conn.execute("SELECT oidc_provider FROM tenants WHERE id='default'").fetchone() == {
            "oidc_provider": expected
        }
    with pytest.raises(SystemExit, match="0011_panel_narrow_screenshot"):
        inventory()


def test_downgrade_protects_accounts_and_audit_history():
    from wotbot.users.store import create_user

    config = _alembic_config()
    with get_session_factory()() as session:
        create_user(session, email="owner@example.org", role="admin")
        session.commit()
    with pytest.raises(RuntimeError, match="user accounts"):
        command.downgrade(config, "0011_panel_narrow_screenshot")

    with get_connection_pool().connection() as conn:
        conn.execute("""INSERT INTO platform_audit (id, actor, action, outcome, request_id)
            VALUES ('event', 'operator', 'tenant.create', 'success', 'request')""")
    with pytest.raises(RuntimeError, match="audit history"):
        command.downgrade(config, "0011_panel_narrow_screenshot")
    command.check(config)


# Everything that refers to a Thing, in the order in which it can be inserted.
_ABOUT_A_THING = (
    """INSERT INTO things (tenant_id, id, title, document, document_hash)
       VALUES (%(tenant)s, %(id)s, %(tenant)s, '{}', 'hash')""",
    """INSERT INTO thing_credentials
       (tenant_id, id, thing_id, security_name, scheme, credentials)
       VALUES (%(tenant)s, %(tenant)s || '-credential', %(id)s, 'bearer_sc', 'bearer', '{}')""",
    """INSERT INTO thing_shares (tenant_id, thing_id, level)
       VALUES (%(tenant)s, %(id)s, 'view')""",
    """INSERT INTO virtual_things (tenant_id, id, title, abstract_td)
       VALUES (%(tenant)s, %(id)s, 'Virtual', '{}')""",
    """INSERT INTO virtual_thing_bindings
       (tenant_id, id, thing_id, affordance_type, affordance_name, kind)
       VALUES (%(tenant)s, %(tenant)s || '-binding', %(id)s, 'property', 'value', 'static')""",
)
_TABLES = (
    "things",
    "thing_credentials",
    "thing_shares",
    "virtual_things",
    "virtual_thing_bindings",
)


def _register(connection, tenant: str, thing_id: str) -> None:
    for statement in _ABOUT_A_THING:
        connection.execute(statement, {"tenant": tenant, "id": thing_id})


def _rows(connection) -> dict[str, list]:
    return {
        table: sorted(str(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall())
        for table in _TABLES
    }


@pytest.fixture
def two_tenants():
    """Empty Thing tables and a second tenant, as the owner of the tables sees them."""
    import psycopg

    from wotbot.core.config import get_settings
    from wotbot.core.database import psycopg_conninfo

    conninfo = psycopg_conninfo(get_settings().DATABASE_URL)
    with psycopg.connect(conninfo, autocommit=True) as connection:

        def clear() -> None:
            connection.execute(f"TRUNCATE {', '.join(_TABLES)} CASCADE")
            connection.execute("DELETE FROM tenants WHERE id = 'beta'")

        clear()
        connection.execute("INSERT INTO tenants (id, title) VALUES ('beta', 'Beta')")
        try:
            yield connection
        finally:
            clear()


def test_job_removal_requires_explicit_migration_of_mixed_definitions(two_tenants) -> None:
    config = _alembic_config()
    command.downgrade(config, "0019_retire_raw_mcp")
    conn = two_tenants
    try:
        _register(conn, "default", "virtual:records:mixed")
        conn.execute("""UPDATE virtual_things SET shared_state = '{"count": 42}'""")
        conn.execute("""UPDATE virtual_thing_bindings
            SET kind = 'computed', handler_code = 'return 42'""")
        conn.execute("""INSERT INTO virtual_thing_bindings
            (id, thing_id, affordance_type, affordance_name, kind)
            VALUES ('records', 'virtual:records:mixed', 'property', 'latest', 'record')""")
        before = _rows(conn)
        with pytest.raises(
            DBAPIError, match="Migrate mixed virtual Things.*default.*virtual:records:mixed"
        ):
            command.upgrade(config, "head")
        assert _rows(conn) == before
        assert conn.execute("SELECT count(*) FROM thing_event_outbox").fetchone() == (0,)
    finally:
        conn.execute("DELETE FROM virtual_thing_bindings WHERE id = 'records'")
        command.upgrade(config, "head")
    assert conn.execute("SELECT shared_state FROM virtual_things").fetchone() == ({"count": 42},)


def test_job_removal_deletes_only_the_retired_tenants_catalog_entry(two_tenants) -> None:
    config = _alembic_config()
    command.downgrade(config, "0019_retire_raw_mcp")
    conn = two_tenants
    thing_id = "virtual:records:report"
    try:
        _register(conn, "beta", thing_id)
        retained = _rows(conn)
        _register(conn, "default", thing_id)
        conn.execute(
            "UPDATE virtual_thing_bindings SET kind = 'record' WHERE tenant_id = 'default'"
        )
    finally:
        command.upgrade(config, "head")
    # No servient or outbox consumer is running during this upgrade.
    assert _rows(conn) == retained
    assert conn.execute(
        "SELECT payload_json FROM thing_event_outbox WHERE event_type = 'remove'"
    ).fetchall() == [({"eventType": "remove", "tenantId": "default", "id": thing_id},)]


def test_things_per_tenant_keeps_existing_data_both_ways(two_tenants) -> None:
    from psycopg.errors import UniqueViolation

    config = _alembic_config()
    command.downgrade(config, "0012_multi_tenancy")
    try:
        _register(two_tenants, "default", "urn:test:lamp")
        _register(two_tenants, "beta", "urn:test:sensor")
        before = _rows(two_tenants)
        with pytest.raises(UniqueViolation):
            _register(two_tenants, "beta", "urn:test:lamp")
        command.upgrade(config, "0013_things_per_tenant")
        assert _rows(two_tenants) == before
        command.downgrade(config, "0012_multi_tenancy")
        assert _rows(two_tenants) == before
    finally:
        command.upgrade(config, "head")
    command.check(config)


def test_two_tenants_can_share_an_id_after_the_upgrade(two_tenants) -> None:
    _register(two_tenants, "default", "urn:test:lamp")
    _register(two_tenants, "beta", "urn:test:lamp")
    for table in ("things", "virtual_things"):
        two_tenants.execute(f"DELETE FROM {table} WHERE tenant_id = 'default'")
    left = {
        table: [row[0] for row in two_tenants.execute(f"SELECT tenant_id FROM {table}").fetchall()]
        for table in ("thing_shares", "virtual_thing_bindings")
    }
    assert left == {table: ["beta"] for table in left}


def test_downgrade_names_the_ids_that_tenants_share(two_tenants) -> None:
    config = _alembic_config()
    _register(two_tenants, "default", "urn:test:lamp")
    _register(two_tenants, "beta", "urn:test:lamp")
    before = _rows(two_tenants)

    with pytest.raises(RuntimeError, match="in things.*urn:test:lamp"):
        command.downgrade(config, "0012_multi_tenancy")

    # Refused as a whole: nothing was lost and the schema is still the new one.
    assert _rows(two_tenants) == before
    command.check(config)


def test_groups_migration_keeps_existing_shares_both_ways(two_tenants) -> None:
    config = _alembic_config()
    command.downgrade(config, "0014_run_token_visibility")
    try:
        _register(two_tenants, "default", "urn:test:lamp")
        _register(two_tenants, "beta", "urn:test:lamp")
        before = _rows(two_tenants)
        command.upgrade(config, "head")
        command.check(config)
        shares = two_tenants.execute(
            "SELECT tenant_id, user_id, group_id, level FROM thing_shares ORDER BY tenant_id"
        ).fetchall()
        assert shares == [("beta", None, None, "view"), ("default", None, None, "view")]
        command.downgrade(config, "0014_run_token_visibility")
        assert _rows(two_tenants) == before
    finally:
        command.upgrade(config, "head")


def test_downgrade_never_turns_a_group_share_into_one_for_everyone(two_tenants) -> None:
    config = _alembic_config()
    _register(two_tenants, "beta", "urn:test:lamp")
    two_tenants.execute("INSERT INTO user_groups (tenant_id, id, name) VALUES ('beta', 'g', 'Lab')")
    two_tenants.execute("UPDATE thing_shares SET group_id = 'g'")
    before = _rows(two_tenants)

    with pytest.raises(RuntimeError, match=r"to everyone.*Lab \(beta\)"):
        command.downgrade(config, "0014_run_token_visibility")
    assert _rows(two_tenants) == before
    command.check(config)

    two_tenants.execute("DELETE FROM user_groups")
    assert two_tenants.execute("SELECT count(*) FROM thing_shares").fetchone() == (0,)
    command.downgrade(config, "0014_run_token_visibility")
    command.upgrade(config, "head")


def test_login_groups_migration_changes_nothing_by_itself(two_tenants) -> None:
    config = _alembic_config()
    two_tenants.execute("DELETE FROM users")
    command.downgrade(config, "0015_groups")
    try:
        two_tenants.execute(
            "INSERT INTO users (tenant_id, id, email, role) VALUES ('beta', 'u', 'u@x.org', 'admin')"
        )
        two_tenants.execute(
            "INSERT INTO user_groups (tenant_id, id, name) VALUES ('beta', 'g', 'Lab')"
        )
        two_tenants.execute(
            "INSERT INTO group_members (tenant_id, group_id, user_id) VALUES ('beta', 'g', 'u')"
        )
        command.upgrade(config, "head")
        command.check(config)
        # Still invited people only, and a group that is filled by hand.
        row = two_tenants.execute(
            "SELECT t.join_rule, u.joined_automatically, g.login_group, m.user_id FROM tenants t "
            "JOIN users u ON u.tenant_id = t.id JOIN user_groups g ON g.tenant_id = t.id "
            "JOIN group_members m ON m.group_id = g.id WHERE t.id = 'beta'"
        ).fetchone()
        assert row == (None, False, None, "u")
        command.downgrade(config, "0015_groups")
        assert two_tenants.execute("SELECT count(*) FROM group_members").fetchone() == (1,)
    finally:
        command.upgrade(config, "head")
        two_tenants.execute("DELETE FROM user_groups")
        two_tenants.execute("DELETE FROM users")


def test_session_checks_migration_keeps_sessions_and_starts_the_clock(two_tenants) -> None:
    config = _alembic_config()
    two_tenants.execute("DELETE FROM users")
    command.downgrade(config, "0016_login_groups")
    try:
        two_tenants.execute(
            "INSERT INTO users (tenant_id, id, email, role, joined_automatically, last_login_at) "
            "VALUES ('beta', 'u', 'u@x.org', 'member', true, now() - interval '3 days'), "
            "('beta', 'v', 'v@x.org', 'member', false, NULL)"
        )
        two_tenants.execute(
            "INSERT INTO user_sessions (id, token_hash, user_id, tenant_id, provider_id, "
            "provider_version, ui_origin, expires_at) "
            "VALUES ('s', 'h', 'u', 'beta', 'p', '1', 'o', now() + interval '1 hour')"
        )
        command.upgrade(config, "head")
        command.check(config)
        # Nobody's keys pause because of the upgrade, and nobody is signed out.
        rows = two_tenants.execute(
            "SELECT id, login_confirmed_at IS NOT DISTINCT FROM last_login_at FROM users ORDER BY id"
        ).fetchall()
        assert rows == [("u", True), ("v", True)]
        assert two_tenants.execute(
            "SELECT refresh_token, checked_at, next_check_at FROM user_sessions"
        ).fetchall() == [(None, None, None)]
        command.downgrade(config, "0016_login_groups")
        assert two_tenants.execute("SELECT count(*) FROM user_sessions").fetchone() == (1,)
    finally:
        command.upgrade(config, "head")
        two_tenants.execute("DELETE FROM users")


def test_group_admins_migration_keeps_things_and_drops_lost_credentials(two_tenants) -> None:
    config = _alembic_config()
    two_tenants.execute("DELETE FROM users")
    command.downgrade(config, "0017_session_checks")
    try:
        _register(two_tenants, "beta", "urn:test:lamp")
        # Left behind by a Thing that is gone, as older versions could.
        two_tenants.execute(
            "INSERT INTO thing_credentials (id, tenant_id, thing_id, security_name, scheme, "
            "credentials) VALUES ('lost', 'beta', 'urn:test:gone', 'basic_sc', 'basic', '{}')"
        )
        two_tenants.execute(
            "INSERT INTO user_groups (tenant_id, id, name) VALUES ('beta', 'g', 'Lab')"
        )
        command.upgrade(config, "head")
        command.check(config)
        assert two_tenants.execute(
            "SELECT thing_id FROM thing_credentials ORDER BY 1"
        ).fetchall() == [("urn:test:lamp",)]
        assert two_tenants.execute("SELECT group_id FROM things").fetchall() == [(None,)]
        before = _rows(two_tenants)
        two_tenants.execute("UPDATE things SET group_id = 'g'")
        command.downgrade(config, "0017_session_checks")
        assert two_tenants.execute("SELECT count(*) FROM things").fetchone() == (1,)
        assert two_tenants.execute(
            "SELECT count(*) FROM pg_proc WHERE proname LIKE 'wotbot_administers_%'"
        ).fetchone() == (0,)
        command.upgrade(config, "head")
        assert _rows(two_tenants) == before
    finally:
        command.upgrade(config, "head")
        two_tenants.execute("DELETE FROM user_groups")
