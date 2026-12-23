"""Operator-managed, process-lifetime inference configuration."""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, model_validator

from wotbot.core.settings import Settings
from wotbot.tenants.policy import current_policy


class Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: HttpUrl
    model: str = Field(min_length=1)
    api_key_env: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")

    @model_validator(mode="after")
    def endpoint_has_no_secrets(self):
        if (
            self.base_url.username
            or self.base_url.password
            or self.base_url.query
            or self.base_url.fragment
        ):
            raise ValueError("Provide credentials through api_key_env")
        return self

    def secret(self) -> str:
        value = os.getenv(self.api_key_env)
        if not value or not value.strip():
            raise ValueError(f"Missing inference credential {self.api_key_env}")
        return value


class LLM(Endpoint):
    max_context_tokens: int = Field(default=120000, gt=0)
    reasoning_effort: str = ""
    reasoning_levels: list[str] = Field(default_factory=list)
    reasoning_style: Literal["openai", "qwen", "openrouter"] = "openai"
    supports_vision: bool = False

    @model_validator(mode="after")
    def check_reasoning(self):
        if self.reasoning_effort and self.reasoning_effort not in self.reasoning_levels:
            raise ValueError("reasoning_effort must be in reasoning_levels")
        return self


class Embeddings(Endpoint):
    dimensions: int | None = Field(default=None, gt=0)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    llm: LLM
    embeddings: Embeddings


class Profiles(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profiles: dict[str, Profile]


@lru_cache
def profiles() -> dict[str, Profile]:
    path = os.getenv("WOTBOT_INFERENCE_PROFILES_FILE")
    if not path:
        return {}
    try:
        items = Profiles.model_validate(yaml.safe_load(Path(path).read_text())).profiles
    except (ValidationError, yaml.YAMLError):
        raise ValueError(
            "Invalid inference profiles file. Check profile fields and reasoning levels."
        ) from None
    for name, profile in items.items():
        if not name.strip() or name.strip() != name:
            raise ValueError("Inference profile names must be nonempty and trimmed")
        profile.llm.secret()
        profile.embeddings.secret()
    return items


def resolve(settings: Settings, name: str | None) -> Settings:
    if name is None:
        return settings
    profile = profiles().get(name)
    if profile is None:
        raise ValueError(f"Unknown inference profile '{name}'")
    llm, emb = profile.llm, profile.embeddings
    if emb.dimensions and emb.dimensions != settings.search_vector_dimensions:
        raise ValueError(f"Embedding dimension mismatch for profile '{name}'")
    return settings.model_copy(
        update={
            "openai_base_url": str(llm.base_url).rstrip("/"),
            "openai_api_key": llm.secret(),
            "openai_model": llm.model,
            "max_context_tokens": llm.max_context_tokens,
            "openai_model_supports_vision": llm.supports_vision,
            "reasoning_effort_enabled": bool(llm.reasoning_levels),
            "reasoning_effort_default": llm.reasoning_effort,
            "reasoning_effort_levels": ",".join(llm.reasoning_levels),
            "reasoning_effort_style": llm.reasoning_style,
            "openai_embedding_api_base_url": str(emb.base_url).rstrip("/"),
            "openai_embedding_api_key": emb.secret(),
            "openai_embedding_model": emb.model,
            "panel_visual_review_model": "",
        }
    )


def tenant_settings(settings: Settings) -> Settings:
    return resolve(settings, current_policy().profile)


def signature(settings: Settings) -> str:
    fields = (
        # None, as always: the index is rebuilt when this signature changes.
        settings.openai_embedding_api_base_url or None,
        settings.openai_embedding_model,
        settings.search_vector_dimensions,
    )
    return hashlib.sha256(repr(fields).encode()).hexdigest()
