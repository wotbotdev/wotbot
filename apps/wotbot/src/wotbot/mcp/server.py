"""MCP tools for delegating requests to the WoTBot assistant and following their tasks."""

import asyncio
import base64
import hashlib
import json
import logging
from datetime import datetime

from jsonschema import Draft202012Validator
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    CallToolResult,
    ImageContent,
    ListResourcesResult,
    ListToolsResult,
    ReadResourceResult,
    Resource,
    ResourceLink,
    TextContent,
    TextResourceContents,
    Tool,
)

from wotbot.agent.intents import AGENT_DESCRIPTION
from wotbot.agent.tool_access import TOOL_SCOPES, tool_allowed
from wotbot.agent_api.downloads import ArtifactDownloadLinks
from wotbot.agent_api.errors import AgentError
from wotbot.agent_api.types import TaskQuery
from wotbot.auth.actor import actor_for
from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.cursors import decode_cursor, encode_cursor
from wotbot.mcp.descriptions import ASSISTANT_RESULT, SERVER_INSTRUCTIONS, WHEN_TO_ASK
from wotbot.mcp.panels import get_panel, search_panels
from wotbot.mcp.runtime import MCPServerRuntime, request_user, tool_error
from wotbot.mcp.view_shell import (
    APP_MIME_TYPE,
    EXTENSION_ID,
    VIEW_TOOLS,
    VIEW_URI,
    view_resource_meta,
    view_shell,
)
from wotbot.tenants.binding import bind_principal_tenant
from wotbot.tenants.policy import activate, current_policy

PAGE_SIZE = 50
ID = {"type": "string", "minLength": 1, "maxLength": 200}
REQUEST_ID = {
    **ID,
    "description": (
        "Caller-generated ID for this invocation or resume. Use a new ID for new work; "
        "reuse it only with the original inputs for an identical retry. Do not add a returned "
        "contextId to a retry that originally omitted it. Distinct from pending[].requestId."
    ),
}
CONTEXT_ID = {**ID, "description": "A contextId previously returned to this API key."}
TASK_ID = {**ID, "description": "The taskId returned by an execution call or task_list."}
ARTIFACT_ID = {**ID, "description": "An artifactId from a task's artifacts or artifact_list."}
CURSOR = {
    "type": "string",
    "maxLength": 2048,
    "description": (
        "Opaque nextCursor from the previous page of this tool with the same filters and "
        "profile. Omit for the first page."
    ),
}
WAIT = {
    "type": "number",
    "minimum": 0,
    "maximum": 30,
    "default": 25,
    "description": (
        "Maximum seconds to wait for completion or a pause; 0 returns immediately. "
        "Reaching this limit leaves work running. Use task_get to wait again."
    ),
}
COMMON = {
    "requestId": REQUEST_ID,
    "contextId": {
        **CONTEXT_ID,
        "description": (
            "Omit to start a new conversation, or reuse a returned contextId for follow-up "
            "work in the same conversation. "
            "A running or paused task must finish or be cancelled before new work in its context."
        ),
    },
    "waitSeconds": WAIT,
}


def schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def invocation_schema():
    fields = dict(COMMON)
    fields.update(
        message={
            "type": "string",
            "minLength": 1,
            "description": "Natural-language request for WoTBot. Provide message, data, or both.",
        },
        data={"description": "JSON input or context for the request, supplied to the assistant."},
    )
    # That one of message and data is needed is checked in the call. As a top-level
    # anyOf here, clients such as the AI agent of n8n cannot use the tool.
    return schema(fields, ["requestId"])


def assistant_tools():
    tools = [
        Tool(
            name="ask_wotbot",
            description=f"{AGENT_DESCRIPTION} {WHEN_TO_ASK} {ASSISTANT_RESULT}",
            input_schema=invocation_schema(),
        )
    ]
    utilities = [
        (
            "task_get",
            (
                "Retrieve a task snapshot, optionally waiting for completion or a pause. "
                "Inspect status, messages, artifacts and pending. This does not start new work."
            ),
            schema({"taskId": TASK_ID, "waitSeconds": {**WAIT, "default": 0}}, ["taskId"]),
        ),
        (
            "task_list",
            (
                "List this API key's tasks, optionally by context, including A2A tasks. "
                "Returns tasks, total and nextCursor."
            ),
            schema({"contextId": CONTEXT_ID, "cursor": CURSOR}),
        ),
        (
            "task_resume",
            (
                "Continue an input_required or auth_required task using every entry in pending. "
                "Generate a new outer requestId for this resume; copy each pending requestId into "
                "replies and match its responseSchema. Provision credentials through the credential "
                "API, never in replies. Returns the updated task snapshot."
            ),
            schema(
                {
                    "taskId": TASK_ID,
                    "requestId": REQUEST_ID,
                    "waitSeconds": WAIT,
                    "replies": {
                        "type": "array",
                        "minItems": 1,
                        "description": "One reply per pending request, with no omissions or duplicates.",
                        "items": schema(
                            {
                                "requestId": {
                                    **ID,
                                    "description": "Copy pending[].requestId; do not generate this ID.",
                                },
                                "response": {
                                    "description": "JSON value matching that pending request's responseSchema.",
                                },
                            },
                            ["requestId", "response"],
                        ),
                    },
                },
                ["taskId", "requestId", "replies"],
            ),
        ),
        (
            "task_cancel",
            (
                "Cancel a running or paused task and return its updated snapshot after cleanup. "
                "Completed actions are not undone."
            ),
            schema({"taskId": TASK_ID}, ["taskId"]),
        ),
        (
            "panel_search",
            (
                "Find saved panels by title substring (case-insensitive) or exact Thing ID. "
                "Returns panel metadata, most recently updated first, and nextCursor."
            ),
            schema(
                {
                    "query": {"type": "string", "maxLength": 200},
                    "thingId": {**ID, "maxLength": 2048},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                    "cursor": CURSOR,
                }
            ),
        ),
        (
            "panel_get",
            (
                "Open a saved panel by ID. Returns current metadata and its panelUrl, which "
                "the user opens with their own WoTBot sign-in. To change it, send the panelId and request to ask_wotbot."
            ),
            schema({"panelId": ID}, ["panelId"]),
        ),
        (
            "artifact_get",
            (
                "Retrieve this API key's artifact descriptor. Files include fresh temporary download "
                "links while retained; panels include a panelUrl for the WoTBot UI. Does not regenerate "
                "expired files. The resourceUri resolves to metadata, not file bytes."
            ),
            schema({"artifactId": ARTIFACT_ID}, ["artifactId"]),
        ),
        (
            "artifact_list",
            (
                "List this API key's artifact descriptors, optionally filtered by "
                "task or context. Returns artifacts and nextCursor; expired entries are marked."
            ),
            schema({"taskId": TASK_ID, "contextId": CONTEXT_ID, "cursor": CURSOR}),
        ),
    ]
    tools += [
        Tool(name=name, description=description, input_schema=definition)
        for name, description, definition in utilities
    ]
    # MCP Apps hosts show the panels, charts and pictures of these results.
    tools = [
        tool.model_copy(update={"meta": {"ui": {"resourceUri": VIEW_URI}}})
        if tool.name in VIEW_TOOLS
        else tool
        for tool in tools
    ]
    return {tool.name: tool for tool in tools}


class MCPToolRuntime(MCPServerRuntime):
    # Names the endpoint and is bound into cursors.
    profile = "assistant"

    def __init__(self, *, get_runtime, **kwargs):
        self.get_runtime = get_runtime
        self.tools = assistant_tools()
        super().__init__(
            path="/mcp/" + self.profile,
            title="WoTBot Assistant",
            instructions=SERVER_INSTRUCTIONS,
            **kwargs,
        )
        self.downloads = ArtifactDownloadLinks(self.settings, artifact_store=self.artifact_store)
        self.server.extensions[EXTENSION_ID] = {}

    @property
    def runtime(self):
        runtime = self.get_runtime()
        if runtime is None:
            raise ValueError("Assistant is not ready")
        return runtime

    def _cursor(self, token, owner, purpose):
        if not token:
            return None
        try:
            payload = decode_cursor(token)
            if payload[:3] != [owner, self.profile, purpose]:
                raise ValueError()
            timestamp, identifier = payload[3:]
            if not isinstance(identifier, str) or len(identifier) > 200:
                raise ValueError()
            timestamp = datetime.fromisoformat(timestamp)
            if timestamp.tzinfo is None:
                raise ValueError()
            return timestamp, identifier
        except (ValueError, TypeError):
            raise ValueError("Invalid cursor for this query") from None

    def _next(self, row, owner, purpose):
        return encode_cursor([owner, self.profile, purpose, row.created_at.isoformat(), row.id])

    async def _list_tools(self, ctx, params):
        # The catalog is static and paged by offset; the cursor is bound to the
        # owner and profile it was issued for.
        user = request_user()
        bind_principal_tenant(user)
        await activate()
        owner = user.api_key_id
        catalog = self._visible_tools(user)
        offset = 0
        token = params.cursor if params else None
        if token:
            try:
                binding, offset = decode_cursor(token)
                if binding != [owner, self.profile]:
                    raise ValueError()
                if type(offset) is not int or not 0 <= offset <= len(catalog):
                    raise ValueError()
            except (ValueError, TypeError) as error:
                raise MCPError(INVALID_PARAMS, "Invalid tool-list cursor") from error
        tools = catalog[offset : offset + PAGE_SIZE]
        offset += len(tools)
        next_cursor = (
            encode_cursor([[owner, self.profile], offset]) if offset < len(catalog) else None
        )
        return ListToolsResult(
            tools=tools, next_cursor=next_cursor, cache_scope="private", ttl_ms=0
        )

    def _visible_tools(self, user):
        """The profile's tools, without the agent tools the key lacks scopes for."""
        actor = actor_for(user)
        return [
            tool
            for tool in self.tools.values()
            if current_policy().permits_tool(tool.name)
            and (tool.name not in TOOL_SCOPES or tool_allowed(tool.name, actor))
        ]

    async def _call_tool(self, ctx, params):
        return await self.call_as(request_user(), params)

    async def call_as(self, user, params):
        """Run an assistant tool for an authenticated agent principal."""
        if not user.api_key_id or "agent:invoke" not in (user.scopes or ()):
            return tool_error("Agent authentication required")
        bind_principal_tenant(user)
        await activate()
        name, arguments = params.name, params.arguments or {}
        tool = self.tools.get(name)
        if tool is None:
            return tool_error("Unknown tool for this MCP profile")
        if not current_policy().permits_tool(name):
            return tool_error("This feature is turned off here")
        if name in TOOL_SCOPES and not tool_allowed(name, actor_for(user)):
            return tool_error("This API key lacks the scopes for this tool; no operation ran")
        if list(Draft202012Validator(tool.input_schema).iter_errors(arguments)):
            return tool_error("Arguments do not match the published tool schema; no operation ran")
        try:
            if len(json.dumps(arguments)) > 1_000_000:
                raise ValueError("Request is too large")
            handlers = {
                "ask_wotbot": self._ask,
                "task_resume": self._task_resume,
                "task_get": self._task_get,
                "task_cancel": self._task_cancel,
                "task_list": self._task_list,
                "panel_get": self._panel_get,
                "panel_search": self._panel_search,
                "artifact_get": self._artifact_get,
                "artifact_list": self._artifact_list,
            }
            return await handlers[name](user, arguments)
        except (ValueError, AgentError, PermissionError) as error:
            return tool_error(str(error))

    async def _panel_get(self, user, arguments):
        panel = await asyncio.to_thread(
            get_panel, actor_for(user), arguments["panelId"], self.settings
        )
        return await self._result(panel)

    async def _panel_search(self, user, arguments):
        owner = user.api_key_id
        query = arguments.get("query", "").strip()
        thing_id = arguments.get("thingId")
        # Keep the cursor bounded even for long Thing identifiers.
        purpose = "panels:" + hashlib.sha256(json.dumps([query, thing_id]).encode()).hexdigest()
        panels, more = await asyncio.to_thread(
            search_panels,
            actor_for(user),
            query=query,
            thing_id=thing_id,
            before=self._cursor(arguments.get("cursor"), owner, purpose),
            limit=int(arguments.get("limit", 20)),
        )
        cursor = (
            encode_cursor(
                [
                    owner,
                    self.profile,
                    purpose,
                    panels[-1]["updatedAt"],
                    panels[-1]["panelId"],
                ]
            )
            if more
            else None
        )
        return await self._result({"panels": panels, "nextCursor": cursor})

    async def _artifact_get(self, user, arguments):
        owner = user.api_key_id
        record = await self.artifact_store.get(arguments["artifactId"], owner=owner)
        descriptor = await self._artifact(owner, record)
        return await self._result(descriptor, [descriptor], records={record.id: record})

    async def _artifact_list(self, user, arguments):
        owner = user.api_key_id
        purpose = json.dumps(["artifacts", arguments.get("taskId"), arguments.get("contextId")])
        page = await self.artifact_store.list_artifacts(
            owner=owner,
            task_id=arguments.get("taskId"),
            context_id=arguments.get("contextId"),
            before=self._cursor(arguments.get("cursor"), owner, purpose),
        )
        descriptors = []
        for row in page.items:
            try:
                descriptors.append(await self._artifact(owner, row))
            except ValueError:
                descriptors.append({"artifactId": row.id, "name": row.name, "expired": True})
        return await self._result(
            {
                "artifacts": descriptors,
                "nextCursor": self._next(page.items[-1], owner, purpose) if page.has_more else None,
            }
        )

    async def _task_list(self, user, arguments):
        owner = user.api_key_id
        tasks, total, cursor = await asyncio.to_thread(
            self.runtime.store.list,
            owner,
            TaskQuery(
                context_id=arguments.get("contextId", ""),
                page_token=arguments.get("cursor", ""),
            ),
        )
        snapshots, _ = await self._snapshots(owner, tasks)
        return await self._result(
            {
                "tasks": snapshots,
                "total": total,
                "nextCursor": cursor or None,
            }
        )

    async def _task_cancel(self, user, arguments):
        owner = user.api_key_id
        task = await asyncio.shield(self.runtime.cancel(owner, arguments["taskId"]))
        return await self._task_result(owner, task)

    async def _task_get(self, user, arguments):
        owner = user.api_key_id
        task = await self.runtime.wait(owner, arguments["taskId"], arguments.get("waitSeconds", 0))
        return await self._task_result(owner, task)

    async def _ask(self, user, arguments):
        if "message" not in arguments and "data" not in arguments:
            raise ValueError("Provide message, data, or both; no operation ran")
        message = {"messageId": arguments["requestId"], "role": "ROLE_USER", "parts": []}
        if arguments.get("contextId"):
            message["contextId"] = arguments["contextId"]
        if "message" in arguments:
            message["parts"].append({"text": arguments["message"]})
        if "data" in arguments:
            message["parts"].append({"data": arguments["data"]})
        return await self._send(user.api_key_id, message, arguments)

    async def _task_resume(self, user, arguments):
        message = {
            "messageId": arguments["requestId"],
            "role": "ROLE_USER",
            "taskId": arguments["taskId"],
            "parts": [{"data": reply} for reply in arguments["replies"]],
        }
        return await self._send(user.api_key_id, message, arguments)

    async def _send(self, owner, message, arguments):
        runtime = self.runtime
        request = {"message": message, "origin": "mcp:" + self.profile}
        admission = await asyncio.shield(runtime.admit(owner, request))
        task = await runtime.wait(owner, admission.task.id, arguments.get("waitSeconds", 25))
        return await self._task_result(owner, task)

    async def _task_result(self, owner, task):
        snapshots, records = await self._snapshots(owner, [task])
        snapshot = snapshots[0]
        return await self._result(
            snapshot,
            snapshot["artifacts"],
            records=records,
            error=snapshot["status"] in {"failed", "rejected"},
        )

    async def _artifact(self, owner, record):
        descriptor = await self.downloads.descriptor(owner, record)
        descriptor["resourceUri"] = "wotbot://artifacts/" + record.id
        if descriptor.get("descriptor"):
            descriptor["descriptor"] = {
                **descriptor["descriptor"],
                "mcpServerUrl": self.settings.registry_public_url.rstrip("/") + self.path,
            }
        return descriptor

    async def _snapshots(self, owner, tasks):
        records = await self.artifact_store.get_many(
            list({artifact.artifact_id for task in tasks for artifact in task.artifacts}),
            owner=owner,
        )
        return [await self._snapshot(owner, task, records) for task in tasks], records

    async def _snapshot(self, owner, task, records):
        artifacts = []
        for artifact in task.artifacts:
            try:
                artifacts.append(await self._artifact(owner, records.get(artifact.artifact_id)))
            except ValueError as error:
                artifacts.append({**artifact.json(), "error": str(error)})
        message = task.status.message.json() if task.status.message else None
        pending = []
        if task.status.message:
            for part in task.status.message.parts:
                if isinstance(part.data, dict) and part.data.get("kind") == "wotbot.input_requests":
                    pending = part.data["requests"]
        return {
            "taskId": task.id,
            "contextId": task.context_id,
            "status": task.status.state.value.removeprefix("TASK_STATE_").lower(),
            "messages": [m.json() for m in task.history],
            "statusMessage": message,
            "artifacts": artifacts,
            "pending": pending,
            "error": message
            if task.status.state.value in {"TASK_STATE_FAILED", "TASK_STATE_REJECTED"}
            else None,
        }

    async def _result(self, data, artifacts=(), *, records=None, error=False):
        content = [TextContent(type="text", text=json.dumps(data, ensure_ascii=False, default=str))]
        for artifact in artifacts:
            uri = artifact.get("resourceUri") or artifact.get("downloadUrl")
            if uri and not artifact.get("error"):
                content.append(
                    ResourceLink(
                        type="resource_link",
                        uri=uri,
                        name=artifact.get("name", "Artifact"),
                        mime_type="application/json",
                    )
                )
        preview_budget = 1024 * 1024
        for artifact in artifacts:
            record = (records or {}).get(artifact.get("artifactId"))
            picture = record.artifact_metadata.get("previewPng") if record else None
            if isinstance(picture, str) and not artifact.get("error"):
                # A chart's picture, for hosts that cannot show the chart itself.
                if len(picture) * 3 // 4 <= preview_budget:
                    content.append(ImageContent(type="image", data=picture, mime_type="image/png"))
                    preview_budget -= len(picture) * 3 // 4
                continue
            if not artifact.get("mimeType", "").startswith("image/") or artifact.get("error"):
                continue
            size = artifact.get("sizeBytes")
            if not isinstance(size, int) or size > preview_budget:
                continue
            try:
                record = (records or {}).get(artifact["artifactId"])
                if not record or not record.executor_artifact_id:
                    continue
                image_bytes = await CodeExecutorClient(self.settings).read_artifact(
                    record.executor_artifact_id, max_bytes=preview_budget
                )
                content.append(
                    ImageContent(
                        type="image",
                        data=base64.b64encode(image_bytes).decode(),
                        mime_type=artifact["mimeType"],
                    )
                )
                preview_budget -= len(image_bytes)
            except Exception:
                logging.getLogger(__name__).warning(
                    "Image preview unavailable artifact=%s", artifact.get("artifactId")
                )
                content.append(
                    TextContent(
                        type="text",
                        text="Image preview unavailable; use the artifact download link.",
                    )
                )
        return CallToolResult(content=content, structured_content=data, is_error=error)

    async def _list_resources(self, ctx, params):
        return ListResourcesResult(
            resources=[
                Resource(
                    uri=VIEW_URI,
                    name="wotbot-view",
                    title="WoTBot views",
                    description="Shows the panels, charts and pictures of a WoTBot result.",
                    mime_type=APP_MIME_TYPE,
                    meta=view_resource_meta(self.settings.public_ui_origin),
                )
            ],
            cache_scope="private",
            ttl_ms=0,
        )

    async def _read_resource(self, ctx, params):
        if str(params.uri) == VIEW_URI:
            return ReadResourceResult(
                contents=[
                    TextResourceContents(
                        uri=params.uri,
                        mime_type=APP_MIME_TYPE,
                        text=view_shell(self.settings.public_ui_origin),
                        meta=view_resource_meta(self.settings.public_ui_origin),
                    )
                ]
            )
        prefix = "wotbot://artifacts/"
        if str(params.uri).startswith(prefix):
            owner = request_user().api_key_id
            record = await self.artifact_store.get(str(params.uri)[len(prefix) :], owner=owner)
            descriptor = await self._artifact(owner, record)
            return ReadResourceResult(
                contents=[
                    TextResourceContents(
                        uri=params.uri, mime_type="application/json", text=json.dumps(descriptor)
                    )
                ],
                cache_scope="private",
                ttl_ms=0,
            )
        raise MCPError(INVALID_PARAMS, "Resource not found")
