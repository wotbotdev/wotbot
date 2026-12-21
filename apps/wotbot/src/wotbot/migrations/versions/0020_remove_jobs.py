"""Remove automation jobs and the record Things they wrote.

Scheduling moves to external tools that call WoTBot over MCP, A2A or the Thing
API. With it go:

* the ``jobs``, ``job_runs`` and ``job_run_events`` tables;
* record Things (``virtual_record_things``, ``virtual_records`` and definitions
  with only ``record`` bindings) and their concrete catalog entries. Mixed
  definitions must be migrated explicitly before upgrading;
* job threads and ``threads.job_id``;
* the ``automation`` tenant feature and the ``jobs:manage`` key scope, as far as
  they are stored.

A downgrade restores the tables, the column and the constraint, empty: what the
upgrade removed is gone.
"""

from alembic import op

revision = "0020_remove_jobs"
down_revision = "0019_retire_raw_mcp"
branch_labels = None
depends_on = None

_RECORD_THINGS = """
    EXISTS (
        SELECT 1 FROM virtual_thing_bindings AS binding
        WHERE binding.tenant_id = thing.tenant_id
            AND binding.thing_id = thing.id
            AND binding.kind = 'record'
    )
"""

_TENANT_CHECK = (
    "((tenant_id = current_setting('wotbot.tenant_id'::text, true)) "
    "OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))"
)

_TABLES = (
    "jobs",
    "job_runs",
    "job_run_events",
    "virtual_record_things",
    "virtual_records",
)


def upgrade() -> None:
    # Keep the preflight and deletion consistent even if an old writer is
    # still adding affordances during the upgrade.
    op.execute("LOCK TABLE virtual_things, virtual_thing_bindings IN SHARE ROW EXCLUSIVE MODE")
    op.execute(
        """
        DO $$
        DECLARE mixed json;
        BEGIN
            SELECT json_agg(affected) INTO mixed FROM (
                SELECT tenant_id, thing_id FROM virtual_thing_bindings
                GROUP BY tenant_id, thing_id
                HAVING bool_or(kind = 'record') AND bool_or(kind <> 'record')
                ORDER BY tenant_id, thing_id
            ) AS affected;
            IF mixed IS NOT NULL THEN
                RAISE EXCEPTION USING
                    MESSAGE = 'Migrate mixed virtual Things before removing jobs: ' || mixed::text,
                    HINT = 'On the old version, preserve non-record affordances and shared '
                           'state and remove record bindings before retrying.';
            END IF;
        END
        $$
        """
    )

    # The same event as VirtualThingStore.delete_thing, so the servient stops
    # exposing them and the indexer drops their chunks.
    op.execute(
        f"""
        INSERT INTO thing_event_outbox (event_type, thing_id, event_hash, payload_json)
        SELECT
            'virtualThingDefinitionChanged',
            thing.id,
            'virtual-definition:' || thing.version,
            jsonb_build_object(
                'eventType', 'virtualThingDefinitionChanged',
                'action', 'delete',
                'id', thing.id,
                'tenantId', thing.tenant_id,
                'internalId', 'urn:wotbot:thing:' || thing.tenant_id || ':' || thing.id,
                'hash', 'virtual-definition:' || thing.version,
                'version', thing.version,
                'occurredAt',
                to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
            )
        FROM virtual_things AS thing
        WHERE {_RECORD_THINGS}
        ORDER BY thing.tenant_id, thing.id
        """
    )
    # Remove the matching catalog TDs in this transaction even if the servient
    # misses the definition event. Emit the usual catalog remove event for each.
    op.execute(
        f"""
        WITH retired AS (
            DELETE FROM virtual_things AS thing WHERE {_RECORD_THINGS}
            RETURNING tenant_id, id
        ), removed AS (
            DELETE FROM things AS catalog USING retired
            WHERE catalog.tenant_id = retired.tenant_id AND catalog.id = retired.id
            RETURNING catalog.tenant_id, catalog.id
        )
        INSERT INTO thing_event_outbox (event_type, thing_id, event_hash, payload_json)
        SELECT 'remove', id, '',
            jsonb_build_object('eventType', 'remove', 'id', id, 'tenantId', tenant_id)
        FROM removed
        """
    )

    for table in reversed(_TABLES):
        op.drop_table(table)

    op.execute("DELETE FROM threads WHERE kind = 'job'")
    op.drop_constraint("ck_threads_kind", "threads", type_="check")
    op.create_check_constraint("ck_threads_kind", "threads", "kind IN ('chat', 'a2a', 'mcp_raw')")
    op.drop_column("threads", "job_id")

    op.execute(
        "UPDATE tenants SET features = features - 'automation' WHERE features ? 'automation'"
    )
    op.execute("UPDATE api_keys SET scopes = scopes - 'jobs:manage' WHERE scopes ? 'jobs:manage'")


def _for_app_role(statement: str) -> None:
    """Run a statement with the role of the existing policies in place of ``%I``.

    The database may have been restored under another name than the role's.
    """
    quoted = statement.replace("'", "''")
    op.execute(
        f"""
        DO $$
        DECLARE app_role name;
        BEGIN
            SELECT role.rolname INTO STRICT app_role FROM pg_policy AS policy
            JOIN pg_roles AS role ON role.oid = ANY (policy.polroles)
            WHERE policy.polrelid = to_regclass('things')
                AND policy.polname = 'tenant_isolation';
            EXECUTE format('{quoted}', app_role);
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE threads ADD COLUMN job_id varchar")
    op.drop_constraint("ck_threads_kind", "threads", type_="check")
    op.create_check_constraint(
        "ck_threads_kind", "threads", "kind IN ('chat', 'job', 'a2a', 'mcp_raw')"
    )

    # The schema of 0019, as pg_dump prints it.
    op.execute(
        """
        CREATE TABLE jobs (
            id text NOT NULL,
            name text NOT NULL,
            created_from_thread_id text NOT NULL,
            job_thread_id text NOT NULL,
            action_kind text DEFAULT 'prompt'::text NOT NULL,
            interaction_mode text DEFAULT 'autonomous'::text NOT NULL,
            output_kind text DEFAULT 'narrative'::text NOT NULL,
            action jsonb NOT NULL,
            trigger jsonb NOT NULL,
            output jsonb NOT NULL,
            enabled boolean DEFAULT true NOT NULL,
            trigger_kind text NOT NULL,
            next_run_at timestamp with time zone,
            subscription_id text,
            resource_health jsonb,
            created_at timestamp with time zone NOT NULL,
            updated_at timestamp with time zone NOT NULL,
            last_run_id text,
            last_run_at timestamp with time zone,
            last_run_status text,
            last_error text,
            last_response text,
            run_count integer DEFAULT 0 NOT NULL,
            active_run_id text,
            active_run_started_at timestamp with time zone,
            active_run_source text,
            waiting_question text,
            tenant_id text DEFAULT 'default'::text NOT NULL,
            owner_user_id text,
            owner_api_key_id text,
            queue_revision integer DEFAULT 0 NOT NULL,
            requires_reassignment boolean DEFAULT false NOT NULL,
            CONSTRAINT jobs_pkey PRIMARY KEY (id),
            CONSTRAINT jobs_job_thread_id_key UNIQUE (job_thread_id),
            CONSTRAINT fk_jobs_tenant_id FOREIGN KEY (tenant_id)
                REFERENCES tenants(id) ON DELETE RESTRICT,
            CONSTRAINT ck_jobs_action_json_kind CHECK (((action ->> 'kind'::text) = action_kind)),
            CONSTRAINT ck_jobs_action_kind
                CHECK ((action_kind = ANY (ARRAY['prompt'::text, 'analysis'::text]))),
            CONSTRAINT ck_jobs_active_run_source CHECK (((active_run_source IS NULL)
                OR (active_run_source = ANY (ARRAY['manual'::text, 'time'::text, 'event'::text])))),
            CONSTRAINT ck_jobs_interaction_mode CHECK ((interaction_mode
                = ANY (ARRAY['autonomous'::text, 'required_checkin'::text]))),
            CONSTRAINT ck_jobs_last_run_status CHECK (((last_run_status IS NULL)
                OR (last_run_status = ANY (ARRAY['running'::text, 'succeeded'::text,
                'failed'::text, 'waiting_for_input'::text, 'cancelled'::text, 'skipped'::text])))),
            CONSTRAINT ck_jobs_output_json_kind CHECK (((output ->> 'kind'::text) = output_kind)),
            CONSTRAINT ck_jobs_output_kind
                CHECK ((output_kind = ANY (ARRAY['narrative'::text, 'structured_record'::text]))),
            CONSTRAINT ck_jobs_reassignment CHECK (((NOT requires_reassignment) OR (NOT enabled))),
            CONSTRAINT ck_jobs_trigger_json_kind
                CHECK (((trigger ->> 'kind'::text) = trigger_kind)),
            CONSTRAINT ck_jobs_trigger_kind
                CHECK ((trigger_kind = ANY (ARRAY['time'::text, 'event'::text])))
        );
        CREATE INDEX idx_jobs_created_from_thread ON jobs USING btree (created_from_thread_id);
        CREATE INDEX idx_jobs_due ON jobs USING btree (trigger_kind, enabled, next_run_at);
        CREATE INDEX idx_jobs_owner_user ON jobs USING btree (owner_user_id);
        CREATE INDEX idx_jobs_subscription ON jobs USING btree (subscription_id, enabled);
        CREATE INDEX ix_jobs_tenant_id ON jobs USING btree (tenant_id);

        CREATE TABLE job_runs (
            id text NOT NULL,
            job_id text NOT NULL,
            job_thread_id text NOT NULL,
            source text NOT NULL,
            status text NOT NULL,
            trigger_payload jsonb DEFAULT '{}'::jsonb NOT NULL,
            result jsonb,
            error text,
            response_text text,
            started_at timestamp with time zone NOT NULL,
            finished_at timestamp with time zone,
            created_at timestamp with time zone NOT NULL,
            tenant_id text DEFAULT 'default'::text NOT NULL,
            CONSTRAINT job_runs_pkey PRIMARY KEY (id),
            CONSTRAINT job_runs_job_id_fkey FOREIGN KEY (job_id)
                REFERENCES jobs(id) ON DELETE CASCADE,
            CONSTRAINT fk_job_runs_tenant_id FOREIGN KEY (tenant_id)
                REFERENCES tenants(id) ON DELETE RESTRICT,
            CONSTRAINT ck_job_runs_source
                CHECK ((source = ANY (ARRAY['manual'::text, 'time'::text, 'event'::text]))),
            CONSTRAINT ck_job_runs_status CHECK ((status = ANY (ARRAY['running'::text,
                'succeeded'::text, 'failed'::text, 'waiting_for_input'::text,
                'cancelled'::text, 'skipped'::text])))
        );
        CREATE INDEX idx_job_runs_job_started ON job_runs USING btree (job_id, started_at);
        CREATE INDEX ix_job_runs_tenant_id ON job_runs USING btree (tenant_id);

        CREATE TABLE job_run_events (
            id bigint GENERATED BY DEFAULT AS IDENTITY NOT NULL,
            job_id text NOT NULL,
            run_id text NOT NULL,
            event_type text NOT NULL,
            message text,
            payload jsonb,
            created_at timestamp with time zone NOT NULL,
            tenant_id text DEFAULT 'default'::text NOT NULL,
            CONSTRAINT job_run_events_pkey PRIMARY KEY (id),
            CONSTRAINT job_run_events_job_id_fkey FOREIGN KEY (job_id)
                REFERENCES jobs(id) ON DELETE CASCADE,
            CONSTRAINT job_run_events_run_id_fkey FOREIGN KEY (run_id)
                REFERENCES job_runs(id) ON DELETE CASCADE,
            CONSTRAINT fk_job_run_events_tenant_id FOREIGN KEY (tenant_id)
                REFERENCES tenants(id) ON DELETE RESTRICT,
            CONSTRAINT ck_job_run_events_type CHECK ((event_type = ANY (ARRAY['run_started'::text,
                'user_reply'::text, 'waiting_for_input'::text, 'assistant_message'::text,
                'record_submitted'::text, 'run_succeeded'::text, 'run_failed'::text,
                'run_cancelled'::text, 'run_skipped'::text])))
        );
        CREATE INDEX idx_job_run_events_job_created
            ON job_run_events USING btree (job_id, created_at, id);
        CREATE INDEX idx_job_run_events_run_created
            ON job_run_events USING btree (run_id, created_at, id);
        CREATE INDEX ix_job_run_events_tenant_id ON job_run_events USING btree (tenant_id);

        CREATE TABLE virtual_record_things (
            id text NOT NULL,
            source_job_id text NOT NULL,
            schema_version integer DEFAULT 1 NOT NULL,
            record_schema jsonb NOT NULL,
            title text NOT NULL,
            description text DEFAULT ''::text NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            tenant_id text DEFAULT 'default'::text NOT NULL,
            CONSTRAINT virtual_record_things_pkey PRIMARY KEY (tenant_id, id),
            CONSTRAINT virtual_record_things_source_job_id_fkey FOREIGN KEY (source_job_id)
                REFERENCES jobs(id) ON DELETE CASCADE,
            CONSTRAINT fk_virtual_record_things_tenant_id FOREIGN KEY (tenant_id)
                REFERENCES tenants(id) ON DELETE RESTRICT
        );
        CREATE INDEX ix_virtual_record_things_tenant_id
            ON virtual_record_things USING btree (tenant_id);

        CREATE TABLE virtual_records (
            id text NOT NULL,
            thing_id text NOT NULL,
            schema_version integer NOT NULL,
            source_job_id text NOT NULL,
            source_run_id text NOT NULL,
            recorded_at timestamp with time zone NOT NULL,
            data jsonb NOT NULL,
            raw_input text,
            confidence double precision,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            tenant_id text DEFAULT 'default'::text NOT NULL,
            CONSTRAINT virtual_records_pkey PRIMARY KEY (id),
            CONSTRAINT uq_virtual_records_run UNIQUE (tenant_id, thing_id, source_run_id),
            CONSTRAINT fk_virtual_records_thing FOREIGN KEY (tenant_id, thing_id)
                REFERENCES virtual_record_things(tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT virtual_records_source_job_id_fkey FOREIGN KEY (source_job_id)
                REFERENCES jobs(id) ON DELETE CASCADE,
            CONSTRAINT fk_virtual_records_tenant_id FOREIGN KEY (tenant_id)
                REFERENCES tenants(id) ON DELETE RESTRICT
        );
        CREATE INDEX idx_virtual_records_source_run ON virtual_records USING btree (source_run_id);
        CREATE INDEX idx_virtual_records_thing_recorded
            ON virtual_records USING btree (thing_id, recorded_at);
        CREATE INDEX ix_virtual_records_tenant_id ON virtual_records USING btree (tenant_id);
        """
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        _for_app_role(
            f"CREATE POLICY tenant_isolation ON {table} TO %I "
            f"USING ({_TENANT_CHECK}) WITH CHECK ({_TENANT_CHECK})"
        )
        _for_app_role(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO %I")
