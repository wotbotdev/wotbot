from typing import Any

from pydantic import BaseModel, Field


class ExecuteRequest(BaseModel):
    # The chat, whose saved data the code can use. None for handlers of virtual
    # Things, which keep nothing between runs.
    session_id: str | None = None
    # The caller's own limit, if it is shorter than the service's.
    timeout_seconds: float | None = Field(default=None, gt=0)
    # How many levels of computed virtual Things the code may read through.
    nesting: int = Field(default=0, ge=0, le=16)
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


class SavedEntry(BaseModel):
    type: str
    saved_at: float
    # When the oldest data it was calculated from was fetched.
    data_from: float


class ExecuteResponse(BaseModel):
    ok: bool
    error: str | None = None
    stdout: str
    images: list[str]
    plotly: list[str]
    files: list[dict[str, Any]] = Field(default_factory=list)
    wot_calls: list[WotCall] = Field(default_factory=list)
    # Everything the chat has saved, also after a failed run.
    saved_data: dict[str, SavedEntry] = Field(default_factory=dict)
    saved_data_until: float | None = None
    # Data of this run that was too large or could not be saved.
    not_saved: list[str] = Field(default_factory=list)
