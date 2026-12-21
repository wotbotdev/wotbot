from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx

from wotbot.auth.actor import current_actor
from wotbot.auth.run_tokens import RunTokens
from wotbot.core.settings import Settings
from wotbot.tenants.context import all_tenants_active, current_tenant_id

logger = logging.getLogger(__name__)

# A run token outlives every attempt of its execution by this much, in case
# revoking it fails; normally it is revoked as soon as the execution returns.
_RUN_TOKEN_GRACE_SECONDS = 30


class CodeExecutionUncertainError(RuntimeError):
    """The executor may have run the program before its response was lost."""

    def __init__(self) -> None:
        super().__init__(
            "The code execution outcome is unknown. The program may already have applied "
            "device actions; it was not automatically retried. Inspect current device state "
            "before deciding whether to run any part of the program again."
        )


def build_code_artifacts(images: list[str], plotly: list[str]) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []

    for index, filename in enumerate(images, start=1):
        if not isinstance(filename, str) or not filename:
            continue
        artifacts.append(
            {
                "ref": f"image_{index}",
                "kind": "image",
                "filename": filename,
            }
        )

    for index, filename in enumerate(plotly, start=1):
        if not isinstance(filename, str) or not filename:
            continue
        artifacts.append(
            {
                "ref": f"chart_{index}",
                "kind": "plotly",
                "filename": filename,
            }
        )

    return artifacts


def format_code_execution_result(data: dict[str, Any]) -> dict[str, object]:
    stdout = str(data.get("stdout", "")).rstrip()
    raw_images = data.get("images", [])
    raw_plotly = data.get("plotly", [])
    artifacts = build_code_artifacts(
        raw_images if isinstance(raw_images, list) else [],
        raw_plotly if isinstance(raw_plotly, list) else [],
    )
    wot_calls = data.get("wot_calls", [])

    for index, artifact in enumerate(data.get("files", []) or [], start=1):
        if isinstance(artifact, dict) and isinstance(artifact.get("id"), str):
            artifacts.append({**artifact, "ref": f"file_{index}", "kind": "file"})

    result: dict[str, object] = {}
    if "ok" in data:
        result["ok"] = data["ok"]
    if data.get("error"):
        result["error"] = data["error"]
    deadline = data.get("available_data_until")
    # A confirmed rollback returns the surviving inventory with a new deadline.
    if (
        data.get("available_data")
        and not data.get("execution_uncertain")
        and (data.get("ok") is True or (data.get("ok") is False and deadline is not None))
    ):
        result["available_data"] = data["available_data"]
        if deadline is not None:
            result["available_data_until"] = deadline
    if stdout:
        result["stdout"] = stdout
    if artifacts:
        result["artifacts"] = artifacts
    if wot_calls:
        result["wot_calls"] = wot_calls
    if not result:
        result["stdout"] = "(no output)"

    return result


class CodeExecutorClient:
    def __init__(self, settings: Settings, *, run_tokens: RunTokens | None = None) -> None:
        self._settings = settings
        self._base_url = settings.code_executor_url.rstrip("/")
        self._run_tokens = run_tokens or RunTokens()

    def _headers(self) -> dict[str, str]:
        token = self._settings.internal_api_key
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _read_headers(self) -> dict[str, str]:
        """For reading an artifact: the executor serves only the tenant's own."""
        # Outside a tenant the name is empty, which owns nothing.
        return {**self._headers(), "X-Artifact-Owner": current_tenant_id()}

    @staticmethod
    def _owner() -> str | None:
        """The tenant that what the current run produces belongs to."""
        return None if all_tenants_active() else current_tenant_id() or None

    def _artifact_url(self, identifier: str, suffix: str) -> str:
        return f"{self._base_url}/artifacts/{quote(identifier, safe='')}/{suffix}"

    async def artifact_metadata(self, identifier: str) -> dict:
        async with httpx.AsyncClient(
            timeout=self._settings.code_executor_timeout_seconds
        ) as client:
            response = await client.get(
                self._artifact_url(identifier, "metadata"), headers=self._read_headers()
            )
            response.raise_for_status()
            descriptor = response.json()
        if not isinstance(descriptor, dict) or not descriptor.get("expires_at"):
            raise ValueError("Executor returned an unusable artifact descriptor")
        return {**descriptor, "id": identifier}

    @asynccontextmanager
    async def stream_artifact(self, identifier: str):
        """Keep the upstream response open until its consumer finishes or disconnects."""
        async with (
            httpx.AsyncClient(timeout=self._settings.code_executor_timeout_seconds) as client,
            client.stream(
                "GET", self._artifact_url(identifier, "content"), headers=self._read_headers()
            ) as response,
        ):
            yield response

    @asynccontextmanager
    async def stream_artifact_view(self, identifier: str):
        """An artifact as the chat shows it (Plotly figures rendered as HTML)."""
        async with (
            httpx.AsyncClient(timeout=self._settings.code_executor_timeout_seconds) as client,
            client.stream(
                "GET",
                f"{self._base_url}/artifacts/{quote(identifier, safe='')}",
                headers=self._read_headers(),
            ) as response,
        ):
            yield response

    async def artifact_owner(self, identifier: str) -> str | None:
        """The tenant an artifact belongs to; None if there is no such artifact.

        Only for callers that hold nothing but a random ID, as panel hosts do.
        """
        async with httpx.AsyncClient(
            timeout=self._settings.code_executor_timeout_seconds
        ) as client:
            response = await client.get(
                self._artifact_url(identifier, "owner"), headers=self._headers()
            )
        if response.status_code in (400, 404):
            return None
        response.raise_for_status()
        return response.json()["owner"]

    async def delete_session(self, session_id: str) -> None:
        """End a chat's code session; its variables and worker go away."""
        async with httpx.AsyncClient(
            timeout=self._settings.code_executor_timeout_seconds
        ) as client:
            response = await client.delete(
                f"{self._base_url}/sessions/{quote(session_id, safe='')}",
                headers=self._headers(),
            )
            response.raise_for_status()

    async def read_artifact(self, identifier: str, *, max_bytes: int) -> bytes:
        async with self.stream_artifact(identifier) as response:
            response.raise_for_status()
            content = bytearray()
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > max_bytes:
                    raise ValueError("Artifact exceeds content size limit")
                content.extend(chunk)
            return bytes(content)

    async def store_web_artifact(self, *, html: str) -> str:
        """Persist a generated HTML interface and return its artifact filename."""
        async with httpx.AsyncClient(
            timeout=self._settings.code_executor_timeout_seconds
        ) as client:
            response = await client.post(
                f"{self._base_url}/web-artifacts",
                json={"html": html, "owner": self._owner()},
                headers=self._headers(),
            )
            response.raise_for_status()
            body = response.json()
        filename = body.get("filename") if isinstance(body, dict) else None
        if not isinstance(filename, str) or not filename:
            raise RuntimeError("Code executor did not return a web artifact filename")
        return filename

    def _run_token_ttl(self, timeout: float) -> timedelta:
        """Long enough for every attempt of one execution, including backoff."""
        attempts = max(1, self._settings.code_executor_retry_attempts)
        base_backoff = max(0.0, self._settings.code_executor_retry_backoff_seconds)
        backoff = sum(base_backoff * (2**attempt) for attempt in range(attempts - 1))
        return timedelta(seconds=attempts * timeout + backoff + _RUN_TOKEN_GRACE_SECONDS)

    async def _issue_wot_token(self, timeout: float) -> str | None:
        """A token for the code's device calls, acting for the current actor.

        None when nobody is bound, or when the context spans every tenant:
        then the code's device calls fail instead of guessing whose they are.
        """
        actor = current_actor()
        if actor is None or all_tenants_active():
            return None
        return await asyncio.to_thread(
            self._run_tokens.issue, actor, current_tenant_id(), ttl=self._run_token_ttl(timeout)
        )

    async def execute(
        self,
        *,
        session_id: str,
        code: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        timeout = (
            self._settings.code_executor_timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        from wotbot.tenants.policy import refresh

        (await refresh()).require("code_execution")
        wot_token = await self._issue_wot_token(timeout)
        try:
            return await self._execute(
                session_id=session_id, code=code, timeout=timeout, wot_token=wot_token
            )
        finally:
            if wot_token is not None:
                with suppress(Exception):
                    await asyncio.to_thread(self._run_tokens.revoke, wot_token)

    async def _execute(
        self, *, session_id: str, code: str, timeout: float, wot_token: str | None
    ) -> dict[str, Any]:
        attempts = max(1, self._settings.code_executor_retry_attempts)
        base_backoff = max(0.0, self._settings.code_executor_retry_backoff_seconds)

        last_error: Exception | None = None
        async with httpx.AsyncClient(timeout=timeout) as client:
            for attempt in range(1, attempts + 1):
                try:
                    response = await client.post(
                        f"{self._base_url}/execute",
                        json={
                            "session_id": session_id,
                            "code": code,
                            "wot_token": wot_token,
                            "owner": self._owner(),
                        },
                        headers=self._headers(),
                    )
                    response.raise_for_status()
                    body = response.json()
                    if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
                        raise CodeExecutionUncertainError()
                    return body
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                    # These failures occur before sending a request. Read/write
                    # failures and HTTP errors can follow real device actions.
                    last_error = exc
                    if attempt >= attempts:
                        break
                    sleep_seconds = base_backoff * (2 ** (attempt - 1))
                    logger.warning(
                        "Code executor request failed (attempt %s/%s): %s; retrying in %.2fs",
                        attempt,
                        attempts,
                        exc,
                        sleep_seconds,
                    )
                    if sleep_seconds > 0:
                        await asyncio.sleep(sleep_seconds)
                except (httpx.TransportError, httpx.DecodingError) as exc:
                    raise CodeExecutionUncertainError() from exc
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code >= 500 or exc.response.status_code == 408:
                        raise CodeExecutionUncertainError() from exc
                    raise
                except ValueError as exc:
                    # A malformed response says nothing about whether execution
                    # happened; never turn it into an empty successful result.
                    raise CodeExecutionUncertainError() from exc

        if last_error is not None:
            raise last_error
        raise RuntimeError("Code executor request failed without an explicit exception")
