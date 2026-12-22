from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    execution_timeout_seconds: int = 300
    # Runs at the same time. Some are kept free for virtual Things, so that long
    # analyses cannot keep them from answering. A run that finds none free waits
    # this long, and is then refused.
    max_concurrent_runs: int = Field(default=8, ge=2)
    reserved_handler_runs: int = Field(default=2, ge=0)
    run_wait_seconds: float = Field(default=5, ge=0)
    # Per run, on top of the libraries all runs share.
    run_memory_mb: int = Field(default=512, gt=0)
    run_max_processes: int = Field(default=32, gt=0)
    # Data a chat keeps between runs, deleted this long after its last use.
    saved_data_max_bytes: int = Field(default=256 * 1024 * 1024, gt=0)
    saved_data_ttl_seconds: int = Field(default=604800, gt=0)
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
    # Run all code as a Unix user of its run of its own (see ``run_users``). Needs
    # root with a few capabilities, as deploy/compose.yaml grants. Without it
    # all runs share one user, and code can reach the files of the others.
    isolate_sessions: bool = False

    # The WoTBot service, through which the sandbox's ``wot`` client reaches
    # devices with the per-execution token it is given (never a service token).
    wotbot_url: str = "http://localhost:8123"

    @model_validator(mode="after")
    def _leaves_room_for_chats(self) -> Self:
        if self.reserved_handler_runs >= self.max_concurrent_runs:
            raise ValueError(
                f"RESERVED_HANDLER_RUNS ({self.reserved_handler_runs}) must be "
                f"smaller than MAX_CONCURRENT_RUNS ({self.max_concurrent_runs}), "
                "or no chat could run code"
            )
        return self
