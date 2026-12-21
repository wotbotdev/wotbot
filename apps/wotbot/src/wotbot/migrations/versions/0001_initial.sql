-- The WoTBot 0.4.0 schema, applied by migration 0001_initial.
--
-- Generated once with pg_dump --schema-only --no-owner from a database migrated
-- by the 0.3 migrations, then kept in step with the models by hand.
-- __APP_ROLE__ stands for the row-level security role of this database and
-- __VECTOR_DIMENSIONS__ for SEARCH_VECTOR_DIMENSIONS.
-- `alembic check` (tests/integration/test_migrations.py) compares it with the
-- models; check constraints, policies and grants are not compared, so review
-- them when a model changes.

CREATE TABLE public.group_members (
    group_id text NOT NULL,
    user_id text NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    is_admin boolean DEFAULT false NOT NULL
);

CREATE FUNCTION public.wotbot_administers_group(of_tenant text, of_group text) RETURNS boolean
    LANGUAGE sql STABLE STRICT SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    BEGIN ATOMIC
 SELECT (EXISTS ( SELECT 1
            FROM public.group_members member
           WHERE ((member.tenant_id = wotbot_administers_group.of_tenant) AND (member.group_id = wotbot_administers_group.of_group) AND (member.user_id = current_setting('wotbot.user_id'::text, true)) AND member.is_admin))) AS "exists";
END;

CREATE TABLE public.things (
    id text NOT NULL,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    tags jsonb DEFAULT '[]'::jsonb NOT NULL,
    document jsonb NOT NULL,
    document_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    origin_kind text DEFAULT 'manual'::text NOT NULL,
    origin_provider text,
    origin_external_id text,
    origin_source_id text,
    tenant_id text DEFAULT 'default'::text NOT NULL,
    group_id text,
    CONSTRAINT ck_things_origin_shape CHECK ((((origin_kind = 'manual'::text) AND (origin_provider IS NULL) AND (origin_external_id IS NULL) AND (origin_source_id IS NULL)) OR ((origin_kind = 'discovery'::text) AND (origin_provider IS NOT NULL) AND (origin_external_id IS NOT NULL) AND (origin_source_id IS NOT NULL))))
);

CREATE FUNCTION public.wotbot_administers_thing(of_tenant text, of_thing text) RETURNS boolean
    LANGUAGE sql STABLE STRICT SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    BEGIN ATOMIC
 SELECT (EXISTS ( SELECT 1
            FROM (public.things thing
              JOIN public.group_members member ON (((member.tenant_id = thing.tenant_id) AND (member.group_id = thing.group_id))))
           WHERE ((thing.tenant_id = wotbot_administers_thing.of_tenant) AND (thing.id = wotbot_administers_thing.of_thing) AND (member.user_id = current_setting('wotbot.user_id'::text, true)) AND member.is_admin))) AS "exists";
END;

CREATE TABLE public.a2a_artifacts (
    id text NOT NULL,
    task_id text NOT NULL,
    owner text NOT NULL,
    executor_artifact_id text,
    panel_version_id text,
    name text NOT NULL,
    media_type text NOT NULL,
    metadata jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone
);

CREATE TABLE public.a2a_messages (
    owner text NOT NULL,
    message_id text NOT NULL,
    request_hash character varying(64) NOT NULL,
    task_id text NOT NULL
);

CREATE TABLE public.a2a_tasks (
    id text NOT NULL,
    context_id character varying NOT NULL,
    owner text NOT NULL,
    origin text DEFAULT 'a2a'::text NOT NULL,
    state text NOT NULL,
    payload jsonb NOT NULL,
    pending jsonb,
    updated_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL
);

CREATE TABLE public.api_keys (
    id text NOT NULL,
    key_prefix text NOT NULL,
    key_hash text NOT NULL,
    name text NOT NULL,
    scopes jsonb DEFAULT '[]'::jsonb NOT NULL,
    user_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone,
    last_used_at timestamp with time zone,
    is_active boolean DEFAULT true NOT NULL,
    tenant_id text,
    owner_user_id text,
    CONSTRAINT ck_api_keys_context CHECK ((((tenant_id IS NULL) AND (scopes = '["platform:manage"]'::jsonb)) OR ((tenant_id IS NOT NULL) AND (NOT (scopes @> '["platform:manage"]'::jsonb)))))
);

CREATE TABLE public.discovery_source_credentials (
    id text NOT NULL,
    source_id text NOT NULL,
    security_name text NOT NULL,
    scheme text NOT NULL,
    credentials jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.discovery_sources (
    id text NOT NULL,
    provider text NOT NULL,
    external_id text NOT NULL,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    tags jsonb DEFAULT '[]'::jsonb NOT NULL,
    config jsonb NOT NULL,
    network_access text DEFAULT 'public'::text NOT NULL,
    security_name text DEFAULT 'source_sc'::text NOT NULL,
    security_scheme text DEFAULT 'nosec'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.login_attempts (
    state_hash text NOT NULL,
    nonce text NOT NULL,
    code_verifier text NOT NULL,
    return_to text NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    tenant_id text,
    provider_id text NOT NULL,
    provider_version text NOT NULL,
    ui_origin text NOT NULL,
    probe boolean NOT NULL
);

CREATE TABLE public.panel_data (
    id text NOT NULL,
    artifact_id text NOT NULL,
    filename text NOT NULL,
    mime_type text NOT NULL,
    sha256 text NOT NULL,
    size_bytes integer NOT NULL,
    content text NOT NULL,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.panel_validation_reports (
    id text NOT NULL,
    thread_id text,
    title text NOT NULL,
    document_sha256 text NOT NULL,
    report jsonb NOT NULL,
    screenshot bytea,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    narrow_screenshot bytea,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.panel_versions (
    id text NOT NULL,
    panel_id text NOT NULL,
    version integer NOT NULL,
    source text DEFAULT 'manual'::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    html text NOT NULL,
    capabilities jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    data jsonb DEFAULT '{}'::jsonb NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.panels (
    id text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    html text NOT NULL,
    capabilities jsonb DEFAULT '[]'::jsonb NOT NULL,
    source_thread_id text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    data jsonb DEFAULT '{}'::jsonb NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL,
    owner_user_id text,
    owner_api_key_id text
);

CREATE TABLE public.platform_audit (
    id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    tenant_id text,
    action text NOT NULL,
    resource_id text,
    outcome text NOT NULL,
    request_id text NOT NULL
);

CREATE TABLE public.run_tokens (
    token_hash text NOT NULL,
    tenant_id text NOT NULL,
    scopes jsonb NOT NULL,
    user_id text,
    api_key_id text,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    thing_manager boolean DEFAULT false NOT NULL
);

CREATE TABLE public.search_index_chunks (
    chunk_id text NOT NULL,
    thing_id text NOT NULL,
    page_content text NOT NULL,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    embedding public.vector(__VECTOR_DIMENSIONS__) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.tenants (
    id text NOT NULL,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    prompt_extra text DEFAULT ''::text NOT NULL,
    branding jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    features jsonb DEFAULT '{}'::jsonb NOT NULL,
    inference_profile text,
    embedding_signature text,
    index_status text DEFAULT 'ready'::text NOT NULL,
    reconcile_id text,
    oidc_provider text,
    join_rule jsonb,
    CONSTRAINT ck_tenant_status CHECK (((status = ANY (ARRAY['active'::text, 'suspended'::text])) AND ((id <> 'default'::text) OR (status = 'active'::text))))
);

CREATE TABLE public.thing_credentials (
    id text NOT NULL,
    thing_id text NOT NULL,
    security_name text NOT NULL,
    scheme text NOT NULL,
    credentials jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.thing_event_outbox (
    id bigint NOT NULL,
    event_type text NOT NULL,
    thing_id text NOT NULL,
    event_hash text DEFAULT ''::text NOT NULL,
    payload_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    published_at timestamp with time zone,
    attempt_count integer DEFAULT 0 NOT NULL,
    last_error text DEFAULT ''::text NOT NULL
);

ALTER TABLE public.thing_event_outbox ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.thing_event_outbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.thing_shares (
    id bigint NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL,
    thing_id text NOT NULL,
    user_id text,
    level text NOT NULL,
    created_by text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    group_id text,
    CONSTRAINT ck_thing_shares_grantee CHECK (((user_id IS NULL) OR (group_id IS NULL))),
    CONSTRAINT ck_thing_shares_level CHECK ((level = ANY (ARRAY['view'::text, 'use'::text])))
);

ALTER TABLE public.thing_shares ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.thing_shares_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.threads (
    id character varying NOT NULL,
    title character varying NOT NULL,
    created_at character varying NOT NULL,
    updated_at character varying NOT NULL,
    kind character varying NOT NULL,
    owner_api_key_id character varying,
    tenant_id character varying DEFAULT 'default'::character varying NOT NULL,
    CONSTRAINT ck_threads_kind CHECK (((kind)::text = 'a2a'::text))
);

CREATE TABLE public.user_groups (
    id text NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL,
    name text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    login_group text,
    admin_login_group text,
    CONSTRAINT ck_user_groups_admin_login_group CHECK (((admin_login_group IS NULL) OR (login_group IS NOT NULL)))
);

CREATE TABLE public.user_sessions (
    id text NOT NULL,
    token_hash text NOT NULL,
    user_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    tenant_id text,
    provider_id text NOT NULL,
    provider_version text NOT NULL,
    ui_origin text NOT NULL,
    refresh_token bytea,
    checked_at timestamp with time zone,
    next_check_at timestamp with time zone,
    checking_until timestamp with time zone
);

CREATE TABLE public.users (
    id text NOT NULL,
    tenant_id text,
    email text NOT NULL,
    display_name text DEFAULT ''::text NOT NULL,
    role text NOT NULL,
    oidc_issuer text,
    oidc_subject text,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_login_at timestamp with time zone,
    oidc_provider text,
    joined_automatically boolean DEFAULT false NOT NULL,
    login_confirmed_at timestamp with time zone,
    CONSTRAINT ck_users_membership CHECK (((role = 'platform_admin'::text) = (tenant_id IS NULL))),
    CONSTRAINT ck_users_role CHECK ((role = ANY (ARRAY['member'::text, 'admin'::text, 'platform_admin'::text])))
);

CREATE TABLE public.virtual_thing_bindings (
    id text NOT NULL,
    thing_id text NOT NULL,
    affordance_type text NOT NULL,
    affordance_name text NOT NULL,
    kind text NOT NULL,
    handler_code text,
    config jsonb DEFAULT '{}'::jsonb NOT NULL,
    capabilities jsonb DEFAULT '[]'::jsonb NOT NULL,
    trigger jsonb,
    state jsonb,
    timeout_seconds integer DEFAULT 30 NOT NULL,
    cache_ttl_seconds integer DEFAULT 30 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

CREATE TABLE public.virtual_things (
    id text NOT NULL,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    owner_thread_id text,
    abstract_td jsonb NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    shared_state jsonb DEFAULT '{}'::jsonb NOT NULL,
    shared_state_version integer DEFAULT 1 NOT NULL,
    tenant_id text DEFAULT 'default'::text NOT NULL
);

ALTER TABLE ONLY public.a2a_artifacts
    ADD CONSTRAINT a2a_artifacts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.a2a_messages
    ADD CONSTRAINT a2a_messages_pkey PRIMARY KEY (owner, message_id);

ALTER TABLE ONLY public.a2a_tasks
    ADD CONSTRAINT a2a_tasks_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_key_hash_key UNIQUE (key_hash);

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.discovery_source_credentials
    ADD CONSTRAINT discovery_source_credentials_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.discovery_sources
    ADD CONSTRAINT discovery_sources_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.group_members
    ADD CONSTRAINT group_members_pkey PRIMARY KEY (group_id, user_id);

ALTER TABLE ONLY public.login_attempts
    ADD CONSTRAINT login_attempts_pkey PRIMARY KEY (state_hash);

ALTER TABLE ONLY public.panel_data
    ADD CONSTRAINT panel_data_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.panel_validation_reports
    ADD CONSTRAINT panel_validation_reports_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.panel_versions
    ADD CONSTRAINT panel_versions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.panels
    ADD CONSTRAINT panels_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.platform_audit
    ADD CONSTRAINT platform_audit_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.run_tokens
    ADD CONSTRAINT run_tokens_pkey PRIMARY KEY (token_hash);

ALTER TABLE ONLY public.search_index_chunks
    ADD CONSTRAINT search_index_chunks_pkey PRIMARY KEY (tenant_id, chunk_id);

ALTER TABLE ONLY public.tenants
    ADD CONSTRAINT tenants_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.thing_credentials
    ADD CONSTRAINT thing_credentials_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.thing_event_outbox
    ADD CONSTRAINT thing_event_outbox_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.thing_shares
    ADD CONSTRAINT thing_shares_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.things
    ADD CONSTRAINT things_pkey PRIMARY KEY (tenant_id, id);

ALTER TABLE ONLY public.threads
    ADD CONSTRAINT threads_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.discovery_sources
    ADD CONSTRAINT uq_discovery_source_identity UNIQUE (tenant_id, provider, external_id);

ALTER TABLE ONLY public.panel_versions
    ADD CONSTRAINT uq_panel_versions_panel_version UNIQUE (panel_id, version);

ALTER TABLE ONLY public.discovery_source_credentials
    ADD CONSTRAINT uq_source_security UNIQUE (source_id, security_name);

ALTER TABLE ONLY public.thing_credentials
    ADD CONSTRAINT uq_thing_security UNIQUE (tenant_id, thing_id, security_name);

ALTER TABLE ONLY public.user_groups
    ADD CONSTRAINT uq_user_groups_tenant_id_id UNIQUE (tenant_id, id);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT uq_users_tenant_email UNIQUE (tenant_id, email);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT uq_users_tenant_id_id UNIQUE (tenant_id, id);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT uq_users_tenant_identity UNIQUE (tenant_id, oidc_issuer, oidc_subject);

ALTER TABLE ONLY public.virtual_thing_bindings
    ADD CONSTRAINT uq_virtual_thing_binding_affordance UNIQUE (tenant_id, thing_id, affordance_type, affordance_name);

ALTER TABLE ONLY public.user_groups
    ADD CONSTRAINT user_groups_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_token_hash_key UNIQUE (token_hash);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.virtual_thing_bindings
    ADD CONSTRAINT virtual_thing_bindings_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.virtual_things
    ADD CONSTRAINT virtual_things_pkey PRIMARY KEY (tenant_id, id);

CREATE INDEX idx_a2a_artifacts_owner_media_created_id ON public.a2a_artifacts USING btree (owner, media_type, created_at, id);

CREATE INDEX idx_panels_owner_user ON public.panels USING btree (owner_user_id);

CREATE INDEX idx_search_index_chunks_thing_id ON public.search_index_chunks USING btree (thing_id);

CREATE INDEX idx_thing_event_outbox_pending ON public.thing_event_outbox USING btree (published_at, id);

CREATE INDEX idx_threads_updated_at ON public.threads USING btree (updated_at, created_at);

CREATE INDEX idx_virtual_thing_bindings_thing ON public.virtual_thing_bindings USING btree (thing_id);

CREATE INDEX ix_a2a_artifacts_expires_at ON public.a2a_artifacts USING btree (expires_at);

CREATE INDEX ix_a2a_artifacts_owner ON public.a2a_artifacts USING btree (owner);

CREATE INDEX ix_a2a_artifacts_panel_version_id ON public.a2a_artifacts USING btree (panel_version_id);

CREATE INDEX ix_a2a_artifacts_task_id ON public.a2a_artifacts USING btree (task_id);

CREATE INDEX ix_a2a_tasks_context_id ON public.a2a_tasks USING btree (context_id);

CREATE INDEX ix_a2a_tasks_expires_at ON public.a2a_tasks USING btree (expires_at);

CREATE INDEX ix_a2a_tasks_owner_updated ON public.a2a_tasks USING btree (owner, updated_at, id);

CREATE INDEX ix_api_keys_key_hash ON public.api_keys USING btree (key_hash);

CREATE INDEX ix_api_keys_owner_user_id ON public.api_keys USING btree (owner_user_id);

CREATE INDEX ix_api_keys_tenant_id ON public.api_keys USING btree (tenant_id);

CREATE INDEX ix_discovery_source_credentials_tenant_id ON public.discovery_source_credentials USING btree (tenant_id);

CREATE INDEX ix_discovery_sources_tenant_id ON public.discovery_sources USING btree (tenant_id);

CREATE INDEX ix_group_members_tenant_id ON public.group_members USING btree (tenant_id);

CREATE INDEX ix_group_members_user_id ON public.group_members USING btree (user_id);

CREATE INDEX ix_panel_data_tenant_id ON public.panel_data USING btree (tenant_id);

CREATE INDEX ix_panel_validation_reports_expires_at ON public.panel_validation_reports USING btree (expires_at);

CREATE INDEX ix_panel_validation_reports_tenant_id ON public.panel_validation_reports USING btree (tenant_id);

CREATE INDEX ix_panel_versions_panel_id ON public.panel_versions USING btree (panel_id);

CREATE INDEX ix_panel_versions_panel_id_created_at ON public.panel_versions USING btree (panel_id, created_at);

CREATE INDEX ix_panel_versions_tenant_id ON public.panel_versions USING btree (tenant_id);

CREATE INDEX ix_panels_tenant_id ON public.panels USING btree (tenant_id);

CREATE INDEX ix_platform_audit_created_at ON public.platform_audit USING btree (created_at);

CREATE INDEX ix_search_index_chunks_tenant_id ON public.search_index_chunks USING btree (tenant_id);

CREATE INDEX ix_thing_credentials_tenant_id ON public.thing_credentials USING btree (tenant_id);

CREATE INDEX ix_thing_shares_tenant_id ON public.thing_shares USING btree (tenant_id);

CREATE INDEX ix_things_group_id ON public.things USING btree (tenant_id, group_id);

CREATE INDEX ix_things_tenant_id ON public.things USING btree (tenant_id);

CREATE INDEX ix_threads_owner_api_key_id ON public.threads USING btree (owner_api_key_id);

CREATE INDEX ix_threads_tenant_id ON public.threads USING btree (tenant_id);

CREATE INDEX ix_user_groups_tenant_id ON public.user_groups USING btree (tenant_id);

CREATE INDEX ix_user_sessions_user_id ON public.user_sessions USING btree (user_id);

CREATE INDEX ix_users_tenant_id ON public.users USING btree (tenant_id);

CREATE INDEX ix_virtual_thing_bindings_tenant_id ON public.virtual_thing_bindings USING btree (tenant_id);

CREATE INDEX ix_virtual_things_tenant_id ON public.virtual_things USING btree (tenant_id);

CREATE UNIQUE INDEX uq_a2a_tasks_active_context ON public.a2a_tasks USING btree (context_id) WHERE (state = ANY (ARRAY['TASK_STATE_SUBMITTED'::text, 'TASK_STATE_WORKING'::text, 'TASK_STATE_INPUT_REQUIRED'::text, 'TASK_STATE_AUTH_REQUIRED'::text]));

CREATE UNIQUE INDEX uq_thing_shares_grantee ON public.thing_shares USING btree (tenant_id, thing_id, user_id, group_id) NULLS NOT DISTINCT;

CREATE UNIQUE INDEX uq_things_discovery_resource_origin ON public.things USING btree (origin_source_id, origin_provider, origin_external_id) WHERE (origin_kind = 'discovery'::text);

CREATE UNIQUE INDEX uq_user_groups_login_group ON public.user_groups USING btree (tenant_id, login_group);

CREATE UNIQUE INDEX uq_user_groups_name ON public.user_groups USING btree (tenant_id, lower(name));

CREATE UNIQUE INDEX uq_users_platform_email ON public.users USING btree (email) WHERE (tenant_id IS NULL);

CREATE UNIQUE INDEX uq_users_platform_identity ON public.users USING btree (oidc_issuer, oidc_subject) WHERE (tenant_id IS NULL);

ALTER TABLE ONLY public.a2a_artifacts
    ADD CONSTRAINT a2a_artifacts_panel_version_id_fkey FOREIGN KEY (panel_version_id) REFERENCES public.panel_versions(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.a2a_messages
    ADD CONSTRAINT a2a_messages_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.a2a_tasks(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.a2a_tasks
    ADD CONSTRAINT a2a_tasks_context_id_fkey FOREIGN KEY (context_id) REFERENCES public.threads(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.discovery_source_credentials
    ADD CONSTRAINT discovery_source_credentials_source_id_fkey FOREIGN KEY (source_id) REFERENCES public.discovery_sources(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT fk_api_keys_owner_user_id FOREIGN KEY (owner_user_id) REFERENCES public.users(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT fk_api_keys_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.discovery_source_credentials
    ADD CONSTRAINT fk_discovery_source_credentials_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.discovery_sources
    ADD CONSTRAINT fk_discovery_sources_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.group_members
    ADD CONSTRAINT fk_group_members_group FOREIGN KEY (tenant_id, group_id) REFERENCES public.user_groups(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.group_members
    ADD CONSTRAINT fk_group_members_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.group_members
    ADD CONSTRAINT fk_group_members_user FOREIGN KEY (tenant_id, user_id) REFERENCES public.users(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.panel_data
    ADD CONSTRAINT fk_panel_data_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.panel_validation_reports
    ADD CONSTRAINT fk_panel_validation_reports_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.panel_versions
    ADD CONSTRAINT fk_panel_versions_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.panels
    ADD CONSTRAINT fk_panels_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.run_tokens
    ADD CONSTRAINT fk_run_tokens_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.search_index_chunks
    ADD CONSTRAINT fk_search_index_chunks_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.thing_credentials
    ADD CONSTRAINT fk_thing_credentials_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.thing_credentials
    ADD CONSTRAINT fk_thing_credentials_thing FOREIGN KEY (tenant_id, thing_id) REFERENCES public.things(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.thing_shares
    ADD CONSTRAINT fk_thing_shares_group FOREIGN KEY (tenant_id, group_id) REFERENCES public.user_groups(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.thing_shares
    ADD CONSTRAINT fk_thing_shares_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.thing_shares
    ADD CONSTRAINT fk_thing_shares_thing FOREIGN KEY (tenant_id, thing_id) REFERENCES public.things(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.thing_shares
    ADD CONSTRAINT fk_thing_shares_user FOREIGN KEY (tenant_id, user_id) REFERENCES public.users(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.things
    ADD CONSTRAINT fk_things_group FOREIGN KEY (tenant_id, group_id) REFERENCES public.user_groups(tenant_id, id) ON DELETE SET NULL (group_id);

ALTER TABLE ONLY public.things
    ADD CONSTRAINT fk_things_origin_source FOREIGN KEY (origin_source_id) REFERENCES public.discovery_sources(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.things
    ADD CONSTRAINT fk_things_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.threads
    ADD CONSTRAINT fk_threads_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.user_groups
    ADD CONSTRAINT fk_user_groups_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT fk_user_sessions_user_id FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.users
    ADD CONSTRAINT fk_users_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.virtual_thing_bindings
    ADD CONSTRAINT fk_virtual_thing_bindings_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.virtual_thing_bindings
    ADD CONSTRAINT fk_virtual_thing_bindings_thing FOREIGN KEY (tenant_id, thing_id) REFERENCES public.virtual_things(tenant_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.virtual_things
    ADD CONSTRAINT fk_virtual_things_tenant_id FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.panel_validation_reports
    ADD CONSTRAINT panel_validation_reports_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.threads(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.panel_versions
    ADD CONSTRAINT panel_versions_panel_id_fkey FOREIGN KEY (panel_id) REFERENCES public.panels(id) ON DELETE CASCADE;

ALTER TABLE public.discovery_source_credentials ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.discovery_sources ENABLE ROW LEVEL SECURITY;

CREATE POLICY group_management ON public.group_members AS RESTRICTIVE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR (user_id = current_setting('wotbot.user_id'::text, true)) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_group(tenant_id, group_id)))) WITH CHECK (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY group_management ON public.user_groups AS RESTRICTIVE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_group(tenant_id, id)))) WITH CHECK (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY group_management_delete ON public.group_members AS RESTRICTIVE FOR DELETE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY group_management_delete ON public.user_groups AS RESTRICTIVE FOR DELETE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

ALTER TABLE public.group_members ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.panel_data ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.panel_validation_reports ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.panel_versions ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.panels ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.search_index_chunks ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON public.discovery_source_credentials TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.discovery_sources TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.group_members TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.panel_data TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.panel_validation_reports TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.panel_versions TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.panels TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.search_index_chunks TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.thing_credentials TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.thing_shares TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.things TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.user_groups TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.users TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.virtual_thing_bindings TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

CREATE POLICY tenant_isolation ON public.virtual_things TO __APP_ROLE__ USING (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text))) WITH CHECK (((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text)));

ALTER TABLE public.thing_credentials ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.thing_shares ENABLE ROW LEVEL SECURITY;

CREATE POLICY thing_sharing ON public.search_index_chunks AS RESTRICTIVE FOR SELECT TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR (EXISTS ( SELECT 1
   FROM public.things
  WHERE ((things.tenant_id = search_index_chunks.tenant_id) AND (things.id = search_index_chunks.thing_id))))));

CREATE POLICY thing_sharing ON public.thing_credentials AS RESTRICTIVE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_thing(tenant_id, thing_id)))) WITH CHECK (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_thing(tenant_id, thing_id))));

CREATE POLICY thing_sharing ON public.thing_shares AS RESTRICTIVE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((user_id IS NULL) AND (group_id IS NULL)) OR (user_id = current_setting('wotbot.user_id'::text, true)) OR (group_id IN ( SELECT member.group_id
   FROM public.group_members member
  WHERE (member.user_id = current_setting('wotbot.user_id'::text, true)))) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_thing(tenant_id, thing_id)))) WITH CHECK (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_thing(tenant_id, thing_id) AND (public.wotbot_administers_group(tenant_id, group_id) OR (EXISTS ( SELECT 1
   FROM public.group_members member
  WHERE ((member.user_id = thing_shares.user_id) AND public.wotbot_administers_group(member.tenant_id, member.group_id))))))));

CREATE POLICY thing_sharing ON public.things AS RESTRICTIVE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND (group_id IN ( SELECT member.group_id
   FROM public.group_members member
  WHERE ((member.user_id = current_setting('wotbot.user_id'::text, true)) AND member.is_admin)))) OR (EXISTS ( SELECT 1
   FROM public.thing_shares share
  WHERE ((share.tenant_id = things.tenant_id) AND (share.thing_id = things.id) AND (((share.user_id IS NULL) AND (share.group_id IS NULL)) OR (share.user_id = current_setting('wotbot.user_id'::text, true)) OR (share.group_id IN ( SELECT member.group_id
           FROM public.group_members member
          WHERE (member.user_id = current_setting('wotbot.user_id'::text, true)))))))))) WITH CHECK (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND (group_id IN ( SELECT member.group_id
   FROM public.group_members member
  WHERE ((member.user_id = current_setting('wotbot.user_id'::text, true)) AND member.is_admin))))));

CREATE POLICY thing_sharing_delete ON public.thing_shares AS RESTRICTIVE FOR DELETE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_thing(tenant_id, thing_id))));

CREATE POLICY thing_sharing_delete ON public.things AS RESTRICTIVE FOR DELETE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND (group_id IN ( SELECT member.group_id
   FROM public.group_members member
  WHERE ((member.user_id = current_setting('wotbot.user_id'::text, true)) AND member.is_admin))))));

CREATE POLICY thing_sharing_update ON public.thing_shares AS RESTRICTIVE FOR UPDATE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND public.wotbot_administers_thing(tenant_id, thing_id))));

CREATE POLICY thing_sharing_update ON public.things AS RESTRICTIVE FOR UPDATE TO __APP_ROLE__ USING (((current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR (current_setting('wotbot.all_tenants'::text, true) = 'on'::text) OR ((current_setting('wotbot.thing_access'::text, true) = 'groups'::text) AND (group_id IN ( SELECT member.group_id
   FROM public.group_members member
  WHERE ((member.user_id = current_setting('wotbot.user_id'::text, true)) AND member.is_admin))))));

ALTER TABLE public.things ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.user_groups ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.virtual_thing_bindings ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.virtual_things ENABLE ROW LEVEL SECURITY;

GRANT USAGE ON SCHEMA public TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.group_members TO __APP_ROLE__;

REVOKE ALL ON FUNCTION public.wotbot_administers_group(of_tenant text, of_group text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.wotbot_administers_group(of_tenant text, of_group text) TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.things TO __APP_ROLE__;

REVOKE ALL ON FUNCTION public.wotbot_administers_thing(of_tenant text, of_thing text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.wotbot_administers_thing(of_tenant text, of_thing text) TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.a2a_artifacts TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.a2a_messages TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.a2a_tasks TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.api_keys TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.discovery_source_credentials TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.discovery_sources TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.login_attempts TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.panel_data TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.panel_validation_reports TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.panel_versions TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.panels TO __APP_ROLE__;

GRANT SELECT,INSERT ON TABLE public.platform_audit TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.run_tokens TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.search_index_chunks TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tenants TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.thing_credentials TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.thing_event_outbox TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.thing_shares TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.threads TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.user_groups TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.user_sessions TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.users TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.virtual_thing_bindings TO __APP_ROLE__;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.virtual_things TO __APP_ROLE__;


--
--
