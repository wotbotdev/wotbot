from typing import Any

from pydantic import BaseModel, Field


class ExecuteRequest(BaseModel):
    session_id: str
    code: str
    # Lets this execution's ``wot`` calls act for whoever runs it; without one
    # the code cannot reach devices.
    wot_token: str | None = None
    # The tenant whose artifacts this execution publishes.
    owner: str | None = None


class WotCall(BaseModel):
    type: str
    thing_id: str
    name: str
    ok: bool
    input: Any | None = None
    value: Any | None = None
    uri_variables: dict[str, Any] | None = None


class StoredRecord(BaseModel):
    data: dict[str, Any]
    raw_input: str | None = None
    confidence: float | None = None


class ExecuteResponse(BaseModel):
    ok: bool
    error: str | None = None
    stdout: str
    images: list[str]
    plotly: list[str]
    files: list[dict[str, Any]] = Field(default_factory=list)
    wot_calls: list[WotCall] = Field(default_factory=list)
    records: list[StoredRecord] = Field(default_factory=list)
    available_data: dict[str, str] = Field(default_factory=dict, max_length=12)
    available_data_until: float | None = None
    reports: list[str] = Field(default_factory=list)


class WebArtifactRequest(BaseModel):
    html: str
    owner: str | None = None


class WebArtifactResponse(BaseModel):
    filename: str


class UploadResponse(BaseModel):
    filename: str
    size_bytes: int
