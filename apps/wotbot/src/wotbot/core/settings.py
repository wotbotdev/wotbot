import logging
import os
import socket
from dataclasses import dataclass
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DisableStreamingMode = bool | Literal["tool_calling"]
# How a resolved reasoning-effort level gets sent to the model:
# - "openai": the OpenAI/vLLM-standard ``reasoning_effort`` request field.
# - "qwen": Qwen's own ``enable_thinking`` chat-template flag via
#   ``extra_body``. Some vLLM/Qwen deployments don't reliably translate
#   ``reasoning_effort`` into ``enable_thinking`` themselves (see
#   https://github.com/vllm-project/vllm/issues/35574), so this talks to the
#   model natively instead. Qwen's switch is binary, not graduated: the
#   literal level "none" means thinking off, every other configured level
#   means on.
# - "openrouter": OpenRouter's own ``reasoning`` object via ``extra_body``.
#   Needed to see the reasoning at all: given a plain ``reasoning_effort``
#   OpenRouter bills the reasoning tokens and reports them in
#   ``output_token_details.reasoning``, but returns the ``reasoning`` field
#   empty. Only the object form makes it send the text back.
ReasoningEffortStyle = Literal["openai", "qwen", "openrouter"]


def _normalize_database_url(value: str) -> str:
    if value.startswith("postgresql+psycopg://"):
        return value.replace("postgresql+psycopg://", "postgresql://", 1)
    return value


def _fallback_value(value: str, fallback: str) -> str:
    return value or fallback


# How the secrets in .env.example start.
_EXAMPLE_SECRET = "change-me"


@dataclass(frozen=True, slots=True)
class LlmSettings:
    openai_api_key: str
    openai_model: str
    supports_vision: bool
    openai_temperature: float | None
    openai_disable_streaming: DisableStreamingMode
    openai_base_url: str


@dataclass(frozen=True, slots=True)
class ReasoningEffortSettings:
    enabled: bool
    levels: tuple[str, ...]
    default: str | None
    style: ReasoningEffortStyle


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    # LLM
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    openai_temperature: float | None = Field(default=None, ge=0, le=2)
    openai_disable_streaming: DisableStreamingMode = "tool_calling"
    openai_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_BASE_URL", "OPENAI_API_BASE_URL"),
    )
    # OpenAI-compatible endpoints do not expose a portable capability query.
    # Operators declare image-input support once; panel visual review then
    # sends its screenshots to the main model instead of a separate review model.
    openai_model_supports_vision: bool = False
    openai_embedding_api_base_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "OPENAI_EMBEDDING_API_BASE_URL",
            "OPENAI_API_BASE_URL",
            "OPENAI_BASE_URL",
        ),
    )
    openai_embedding_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_EMBEDDING_API_KEY", "OPENAI_API_KEY"),
    )
    openai_embedding_model: str = "mxbai-embed-large"

    # Model defaults can be overridden by the tenant inference profile.
    reasoning_effort_enabled: bool = False
    reasoning_effort_levels: str = "low,medium,high"
    reasoning_effort_default: str = ""
    reasoning_effort_style: ReasoningEffortStyle = "openai"

    # Agent
    max_iterations: int = 20
    recursion_limit: int = 50
    max_context_tokens: int = 120000
    parallel_tool_calls: bool = False
    # Trusted deployment-specific guidance appended to every user-facing agent
    # system prompt. Kept static for the lifetime of the process so provider
    # prompt-prefix caching remains effective.
    agent_system_prompt_extra: str = ""
    # When enabled, action branches (control/analysis/virtual_things/discovery) may
    # hand off to one another via the route_to tool instead of ending. Off by
    # default: the compiled graph is identical to the single-branch graph.
    agent_handoff_enabled: bool = False
    agent_state_database_url: str = ""

    # Registry and security
    internal_api_key: str = ""
    # What the code executor accepts; INTERNAL_API_KEY if empty.
    code_executor_api_key: str = ""
    init_admin_token: str = ""
    wot_runtime_registry_token: str = ""
    registry_database_url: str = "postgresql://wotbot:wotbot@localhost:5432/wotbot"
    registry_public_url: str = "http://localhost:8000"

    wotbot_auth_mode: Literal["oidc", "development"] = "oidc"
    wotbot_tenant_routing_file: str = ""
    wotbot_delegation_file: str = ""
    panel_host_template: str = ""
    wotbot_oidc_providers_file: str = ""
    wotbot_platform_oidc_provider: str = "legacy"
    # Compatibility configuration for the original deployment-wide provider.
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid email profile"
    # The ID token claim that lists a person's groups, for groups linked to the
    # login and for join rules. Nested claims are written as a.b.
    oidc_groups_claim: str = "groups"
    # Where wotbot reaches the provider when the public issuer URL does not
    # resolve inside the deployment (for example in Docker). Back-channel
    # requests to URLs under OIDC_ISSUER go here instead; tokens must still
    # name OIDC_ISSUER.
    oidc_internal_issuer_url: str = ""
    oidc_additional_origins: str = ""
    # Count the provider's email claim as verified without email_verified
    # (Microsoft Entra ID never sends it). Only for providers whose directory
    # controls its users' addresses.
    oidc_trust_email: bool = False
    # Comma-separated emails that sign in as platform admins.
    platform_admin_emails: str = ""
    session_ttl_hours: int = Field(default=12, ge=1, le=720)

    # Inbound agents reach the existing assistant stack over A2A and MCP.
    a2a_enabled: bool = False
    mcp_enabled: bool = True
    public_ui_origin: str = "http://localhost:3000"
    mcp_allowed_hosts: str = ""
    mcp_allowed_origins: str = ""
    a2a_task_retention_days: int = Field(default=30, ge=1)
    a2a_artifact_retention_days: int = Field(default=7, ge=1)
    a2a_download_url_ttl_seconds: int = Field(default=3600, ge=1, le=86400)
    a2a_max_artifact_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    # Signs the view links of agent results (panels, charts, images). Empty:
    # derived from INTERNAL_API_KEY. Changing it invalidates every view link.
    view_signing_key: str = ""

    # External discovery candidates and downloads are short-lived capabilities.
    discovery_candidate_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    discovery_download_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    discovery_refresh_ttl_seconds: int = Field(default=600, ge=60, le=3600)

    # Features with a container of their own. A deployment that leaves one out
    # turns the feature off here (see DEPLOYMENT_SWITCHES in tenants/policy.py).
    code_execution_enabled: bool = True
    panels_enabled: bool = True
    virtual_things_enabled: bool = True
    rdf_enabled: bool = True

    # Code Executor
    code_executor_url: str = "http://localhost:8888"
    panel_validator_url: str = "http://localhost:8919"
    # Advisory only. Uses the configured endpoint/key in the caller, never Chromium.
    panel_visual_review_enabled: bool = True
    panel_visual_review_model: str = ""
    # Repairs after the initial panel attempt, per panel and user turn.
    panel_max_repairs: int = Field(default=2, ge=0)
    code_executor_timeout_seconds: int = 330
    code_executor_retry_attempts: int = 3
    code_executor_retry_backoff_seconds: float = 1.0

    # Search and Thing indexing
    search_vector_dimensions: int = Field(default=1024, gt=0)
    # How long one search waits for the embedding server, retries included.
    # Indexing runs in the background and waits longer.
    search_query_timeout_seconds: float = Field(default=15, gt=0)
    thing_events_stream: str = "thing_events"
    thing_event_outbox_batch_size: int = Field(default=20, gt=0)
    thing_event_outbox_poll_interval_seconds: float = Field(default=0.5, gt=0)
    search_indexer_events_group: str = "thing_search_indexer"
    search_indexer_events_consumer: str = Field(
        default_factory=lambda: f"{socket.gethostname()}-{os.getpid()}"
    )
    search_indexer_poll_block_ms: int = 5000
    search_indexer_batch_size: int = 20
    search_indexer_claim_idle_ms: int = 60000
    search_indexer_retry_seconds: float = 5
    rdf_service_url: str = "http://rdf-service:8124"
    rdf_store_path: str = "/data/rdf"
    rdf_events_group: str = "thing_rdf_indexer"
    rdf_events_consumer: str = Field(
        default_factory=lambda: f"{socket.gethostname()}-{os.getpid()}"
    )
    rdf_events_batch_size: int = 20
    rdf_events_poll_block_ms: int = 5000
    rdf_events_claim_idle_ms: int = 60000
    rdf_events_retry_seconds: float = 5
    rdf_query_timeout_seconds: int = 20
    thing_enrichment_config_path: str = ""
    thing_enrichment_max_repair_attempts: int = Field(default=2, ge=0, le=5)

    # WoT runtime
    redis_url: str = "redis://valkey:6379"
    wot_runtime_url: str = "http://wot-runtime:3003"
    wot_runtime_api_token: str = ""
    wot_runtime_stream: str = "wot_runtime_events"
    wot_runtime_timeout_seconds: int = 15
    wot_runtime_subscription_timeout_seconds: int = 5
    wot_runtime_action_timeout_seconds: int = 135
    virtual_servient_registry_token: str = ""

    # Logging
    log_level: str = "INFO"

    @field_validator("registry_database_url")
    @classmethod
    def _normalize_registry_database_url(cls, value: str) -> str:
        return _normalize_database_url(value)

    @field_validator("openai_temperature", mode="before")
    @classmethod
    def _empty_temperature_uses_provider_default(cls, value: object) -> object:
        if value == "":
            return None
        return value

    @field_validator("openai_disable_streaming", mode="before")
    @classmethod
    def _normalize_disable_streaming(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "tool_calling":
                return normalized
            if normalized == "true":
                return True
            if normalized == "false":
                return False
        return value

    @model_validator(mode="after")
    def _validate_reasoning_effort_default(self) -> "Settings":
        default = self.reasoning_effort_default.strip()
        if default and default not in self._reasoning_effort_level_tuple():
            logging.getLogger(__name__).warning(
                "REASONING_EFFORT_DEFAULT=%r is not in REASONING_EFFORT_LEVELS=%r; "
                "ignoring the default.",
                default,
                self.reasoning_effort_levels,
            )
            self.reasoning_effort_default = ""
        return self

    @model_validator(mode="after")
    def _apply_fallback_settings(self) -> "Settings":
        self.openai_embedding_api_base_url = _fallback_value(
            self.openai_embedding_api_base_url,
            self.openai_base_url,
        )
        self.openai_embedding_api_key = _fallback_value(
            self.openai_embedding_api_key,
            self.openai_api_key,
        )
        return self

    def validate_runtime_security_settings(self) -> None:
        missing: list[str] = []
        if not self.wot_runtime_registry_token:
            missing.append("WOT_RUNTIME_REGISTRY_TOKEN")
        if not self.wot_runtime_api_token:
            missing.append("WOT_RUNTIME_API_TOKEN")

        if missing:
            missing_values = ", ".join(missing)
            raise RuntimeError(
                "WoT runtime integration requires shared auth token(s). "
                f"Missing required setting(s): {missing_values}."
            )
        if self.init_admin_token and self.internal_api_key == self.init_admin_token:
            raise RuntimeError("INIT_ADMIN_TOKEN and INTERNAL_API_KEY must be different")
        published = [
            name.upper()
            for name in (
                "internal_api_key",
                "init_admin_token",
                "wot_runtime_registry_token",
                "wot_runtime_api_token",
                "virtual_servient_registry_token",
                "code_executor_api_key",
                "view_signing_key",
            )
            if getattr(self, name).startswith(_EXAMPLE_SECRET)
        ]
        if self.sign_in_enabled and published:
            # Everyone can read these. Code that the agent runs reaches this service,
            # which hands every device credential to whoever has the runtime's token.
            raise RuntimeError(
                "Sign-in requires secrets of your own, not the ones from .env.example. "
                f"Replace: {', '.join(published)} (for example with `openssl rand -hex 32`)."
            )
        if self.sign_in_enabled and not self.internal_api_key:
            # Requests without a session pass the internal key check; with no
            # key they would act for the operator.
            raise RuntimeError(
                "Sign-in requires INTERNAL_API_KEY, the secret the UI "
                "server uses for its own requests."
            )

        if self.sign_in_enabled:
            from wotbot.tenants.routing import routes
            from wotbot.users.providers import registry

            routes(self)
            registry(self)

    @property
    def sign_in_enabled(self) -> bool:
        """Whether people sign in (OIDC); otherwise the UI acts for everyone."""
        return self.wotbot_auth_mode == "oidc"

    @property
    def llm(self) -> LlmSettings:
        return LlmSettings(
            openai_api_key=self.openai_api_key,
            openai_model=self.openai_model,
            supports_vision=self.openai_model_supports_vision,
            openai_temperature=self.openai_temperature,
            openai_disable_streaming=self.openai_disable_streaming,
            openai_base_url=self.openai_base_url,
        )

    def _reasoning_effort_level_tuple(self) -> tuple[str, ...]:
        return tuple(
            level for raw in self.reasoning_effort_levels.split(",") if (level := raw.strip())
        )

    @property
    def reasoning_effort(self) -> ReasoningEffortSettings:
        return ReasoningEffortSettings(
            enabled=self.reasoning_effort_enabled,
            levels=self._reasoning_effort_level_tuple(),
            default=self.reasoning_effort_default.strip() or None,
            style=self.reasoning_effort_style,
        )
