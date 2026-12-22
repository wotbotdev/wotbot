from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    idle_timeout_seconds: int = 1800
    execution_timeout_seconds: int = 300
    max_sessions: int = 50
    log_level: str = "INFO"
    artifacts_dir: str = "/tmp/code-executor-artifacts"
    # Charts and images are referenced by links that outlive the agent turn
    # or A2A task that produced them, so they keep the same retention as
    # exported files rather than an hour.
    artifacts_ttl_seconds: int = 604800
    file_artifacts_ttl_seconds: int = Field(default=604800, gt=0)
    artifact_max_bytes: int = Field(default=64 * 1024 * 1024, gt=0)
    artifact_max_files_per_execution: int = Field(default=16, gt=0)
    artifact_max_execution_bytes: int = Field(default=256 * 1024 * 1024, gt=0)

    # Security
    internal_api_key: str = ""
    # Run each session as a Unix user of its own (see ``session_users``). Needs
    # root with a few capabilities, as deploy/compose.yaml grants. Without it
    # all sessions share one user, and code can reach the files of the others.
    isolate_sessions: bool = False

    # The WoTBot service, through which the sandbox's ``wot`` client reaches
    # devices with the per-execution token it is given (never a service token).
    wotbot_url: str = "http://localhost:8123"
