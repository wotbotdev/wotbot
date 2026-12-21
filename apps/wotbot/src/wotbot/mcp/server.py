"""Ordinary MCP tools for assistant, intent, and direct tool execution."""

import asyncio
import base64
import json
import logging
from datetime import datetime

from jsonschema import Draft202012Validator
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    CallToolResult,
    ImageContent,
    ListToolsResult,
    ReadResourceResult,
    ResourceLink,
    TextContent,
    TextResourceContents,
    Tool,
)

from wotbot.agent.intents import INTENTS
from wotbot.agent.tool_access import TOOL_SCOPES, tool_allowed
from wotbot.agent_api.catalog import argument_schema, public_tools, validate_arguments
from wotbot.agent_api.downloads import ArtifactDownloadLinks
from wotbot.agent_api.errors import AgentError
from wotbot.agent_api.types import Operation, TaskQuery
from wotbot.auth.actor import actor_for
from wotbot.tenants.policy import current_policy, activate
from wotbot.tenants.binding import bind_principal_tenant
from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.cursors import decode_cursor, encode_cursor
from wotbot.mcp.descriptions import ASSISTANT_RESULT, SERVER_INSTRUCTIONS, raw_tool_description
from wotbot.mcp.runtime import MCPServerRuntime, request_user, tool_error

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
TASK_ID = {**ID, "description": "The taskId returned by an execution call or task.list."}
ARTIFACT_ID = {**ID, "description": "An artifactId from a task's artifacts or artifact.list."}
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
        "Reaching this limit leaves work running. Use task.get to wait again."
    ),
}
COMMON = {
    "requestId": REQUEST_ID,
    "contextId": {
        **CONTEXT_ID,
        "description": (
            "Omit to start a new conversation, or reuse a returned contextId for follow-up "
            "work in the same conversation. Raw contexts are separate from assistant/intents. "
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


def invocation_schema(arguments=None):
    fields = dict(COMMON)
    if arguments is None:
        fields.update(
            message={
                "type": "string",
                "minLength": 1,
                "description": "Natural-language request for WoTBot. Provide message, data, or both.",
            },
            data={
                "description": "JSON input or context for the request, supplied to the assistant."
            },
        )
        result = schema(fields, ["requestId"])
        result["anyOf"] = [{"required": ["message"]}, {"required": ["data"]}]
    else:
        arguments = dict(arguments)
        definitions = arguments.pop("$defs", {})
        # The original schema repeats the internal tool description, which can
        # advertise fields hidden from MCP. Capability guidance lives on Tool.
        arguments["description"] = "Inputs for this tool. Use {} when no inputs are required."
        fields["arguments"] = arguments
        result = schema(fields, ["requestId", "arguments"])
        if definitions:
            result["$defs"] = definitions
    return result


def profile_tools(profile):
    if profile == "assistant":
        tools = [
            Tool(
                name="ask_wotbot",
                description=(
                    "Delegate a request involving connected devices, APIs or datasets to WoTBot. "
                    "It selects the capabilities needed to discover, operate, analyze or automate "
                    "Things, and can create virtual Things and interactive panels. "
                    + ASSISTANT_RESULT
                ),
                input_schema=invocation_schema(),
            )
        ]
    elif profile == "intents":
        tools = [
            Tool(
                name="intent." + intent.id,
                description=intent.description
                + " Starts with this capability; WoTBot may use others needed to finish the request. "
                + ASSISTANT_RESULT,
                input_schema=invocation_schema(),
            )
            for intent in INTENTS.values()
        ]
    elif profile == "raw":
        tools = [
            Tool(
                name=name,
                description=raw_tool_description(name, tool),
                input_schema=invocation_schema(argument_schema(name)),
            )
            for name, tool in public_tools().items()
        ]
    else:
        raise ValueError("Unknown MCP profile")
    utilities = [
        (
            "task.get",
            (
                "Retrieve a task snapshot, optionally waiting for completion or a pause. "
                "Inspect status, messages, result, artifacts and pending. This does not start new work."
            ),
            schema({"taskId": TASK_ID, "waitSeconds": {**WAIT, "default": 0}}, ["taskId"]),
        ),
        (
            "task.list",
            (
                "List this API key's tasks, optionally by context. Assistant/intents include A2A "
                "tasks; raw lists only raw tasks. Returns tasks, total and nextCursor."
            ),
            schema({"contextId": CONTEXT_ID, "cursor": CURSOR}),
        ),
        (
            "task.resume",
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
            "task.cancel",
            (
                "Cancel a running or paused task and return its updated snapshot after cleanup. "
                "Completed actions are not undone. To stop an established raw subscription, "
                "use wot_remove_subscription on the raw profile."
            ),
            schema({"taskId": TASK_ID}, ["taskId"]),
        ),
        (
            "artifact.get",
            (
                "Retrieve this API key's artifact descriptor. Files include fresh temporary download "
                "links while retained; panels include a panelUrl for the WoTBot UI. Does not regenerate "
                "expired files. The resourceUri resolves to metadata, not file bytes."
            ),
            schema({"artifactId": ARTIFACT_ID}, ["artifactId"]),
        ),
        (
            "artifact.list",
            (
                "List this API key's artifact descriptors across profiles, optionally filtered by "
                "task or context. Returns artifacts and nextCursor; expired entries are marked."
            ),
            schema({"taskId": TASK_ID, "contextId": CONTEXT_ID, "cursor": CURSOR}),
        ),
    ]
    if profile == "raw":
        utilities.append(
            (
                "subscription.poll",
                (
                    "Read at most one event from an owned raw subscription and renew its one-hour "
                    "idle lease. Use the creation result's cursor for the first poll, then nextCursor "
                    "from each poll. Returns event (null on timeout) and nextCursor. A lost or expired "
                    "subscription must be created again."
                ),
                schema(
                    {
                        "contextId": {
                            **ID,
                            "description": "The contextId returned by the task that created the subscription.",
                        },
                        "subscriptionId": {
                            **ID,
                            "description": "The subscriptionId returned in that task's result.subscription.",
                        },
                        "cursor": {
                            "type": "string",
                            "description": (
                                "Use result.cursor from subscription creation for the first poll, "
                                "then the preceding poll's nextCursor, including after a timeout. "
                                "Omitting it starts at the current stream tail and skips earlier events."
                            ),
                        },
                        "timeoutMs": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 30000,
                            "default": 25000,
                            "description": "Maximum milliseconds to wait for the next event.",
                        },
                    },
                    ["contextId", "subscriptionId"],
                ),
            )
        )
    tools += [
        Tool(name=name, description=description, input_schema=definition)
        for name, description, definition in utilities
    ]
    return {tool.name: tool for tool in tools}


class MCPToolRuntime(MCPServerRuntime):
    def __init__(self, *, profile, get_runtime, **kwargs):
        self.profile = profile
        self.get_runtime = get_runtime
        self.tools = profile_tools(profile)
        super().__init__(
            path="/mcp/" + profile,
            title="WoTBot " + profile.capitalize(),
            instructions=SERVER_INSTRUCTIONS,
            **kwargs,
        )
        self.downloads = ArtifactDownloadLinks(self.settings, artifact_store=self.artifact_store)

    @property
    def runtime(self):
        runtime = self.get_runtime()
        if runtime is None:
            raise ValueError("Assistant is not ready")
        return runtime

    @property
    def family(self):
        return "raw" if self.profile == "raw" else "assistant"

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
        # The catalog is static per profile but already near one page on `raw`,
        # so it is paged by offset; the cursor is bound to the owner and profile
        # it was issued for.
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
        user = request_user()
        bind_principal_tenant(user)
        await activate()
        name, arguments = params.name, params.arguments or {}
        tool = self.tools.get(name)
        if tool is None:
            return tool_error("Unknown tool for this MCP profile")
        if not current_policy().permits_tool(name):
            return tool_error("Feature disabled for this tenant")
        if name in TOOL_SCOPES and not tool_allowed(name, actor_for(user)):
            return tool_error("This API key lacks the scopes for this tool; no operation ran")
        if list(Draft202012Validator(tool.input_schema).iter_errors(arguments)):
            return tool_error("Arguments do not match the published tool schema; no operation ran")
        try:
            if len(json.dumps(arguments)) > 1_000_000:
                raise ValueError("Request is too large")
            owner = user.api_key_id
            if name == "artifact.get":
                record = await self.artifact_store.get(arguments["artifactId"], owner=owner)
                descriptor = await self._artifact(owner, record)
                return await self._result(descriptor, [descriptor], records={record.id: record})
            if name == "artifact.list":
                purpose = json.dumps(
                    ["artifacts", arguments.get("taskId"), arguments.get("contextId")]
                )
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
                        descriptors.append(
                            {"artifactId": row.id, "name": row.name, "expired": True}
                        )
                return await self._result(
                    {
                        "artifacts": descriptors,
                        "nextCursor": self._next(page.items[-1], owner, purpose)
                        if page.has_more
                        else None,
                    }
                )
            runtime = self.runtime
            if name == "subscription.poll":
                result = await runtime.subscriptions.poll(
                    owner,
                    arguments["contextId"],
                    arguments["subscriptionId"],
                    cursor=arguments.get("cursor"),
                    timeout_ms=arguments.get("timeoutMs", 25000),
                )
                return await self._result(result)
            if name == "task.list":
                tasks, total, cursor = await asyncio.to_thread(
                    runtime.store.list,
                    owner,
                    TaskQuery(
                        context_id=arguments.get("contextId", ""),
                        page_token=arguments.get("cursor", ""),
                        family=self.family,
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
            if name == "task.cancel":
                task = await asyncio.shield(
                    runtime.cancel(owner, arguments["taskId"], family=self.family)
                )
            elif name == "task.get":
                task = await runtime.wait(
                    owner, arguments["taskId"], arguments.get("waitSeconds", 0), family=self.family
                )
            else:
                if name == "task.resume":
                    message = {
                        "messageId": arguments["requestId"],
                        "role": "ROLE_USER",
                        "taskId": arguments["taskId"],
                        "parts": [{"data": reply} for reply in arguments["replies"]],
                    }
                    operation = await asyncio.to_thread(
                        runtime.store.operation, owner, arguments["taskId"], family=self.family
                    )
                else:
                    message = {
                        "messageId": arguments["requestId"],
                        "role": "ROLE_USER",
                        "parts": [],
                    }
                    if arguments.get("contextId"):
                        message["contextId"] = arguments["contextId"]
                    if self.profile == "raw":
                        validate_arguments(name, arguments["arguments"])
                        operation = Operation(
                            kind="raw", name=name, arguments=arguments["arguments"]
                        )
                        message["parts"] = [
                            {"data": {"tool": name, "arguments": arguments["arguments"]}}
                        ]
                    else:
                        operation = (
                            Operation(kind="intent", name=name.removeprefix("intent."))
                            if self.profile == "intents"
                            else Operation()
                        )
                        if "message" in arguments:
                            message["parts"].append({"text": arguments["message"]})
                        if "data" in arguments:
                            message["parts"].append({"data": arguments["data"]})
                request = {"message": message, "origin": "mcp:" + self.profile}
                if operation.kind != "assistant":
                    request["operation"] = operation.json()
                admission = await asyncio.shield(runtime.admit(owner, request))
                task = await runtime.wait(
                    owner, admission.task.id, arguments.get("waitSeconds", 25), family=self.family
                )
            snapshots, records = await self._snapshots(owner, [task])
            snapshot = snapshots[0]
            return await self._result(
                snapshot,
                snapshot["artifacts"],
                records=records,
                error=snapshot["status"] in {"failed", "rejected"},
            )
        except (ValueError, AgentError, PermissionError) as error:
            return tool_error(str(error))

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
        result = task.metadata.get("wotbotResult")
        if isinstance(result, dict) and "artifacts" in result:
            result = {**result, "artifacts": artifacts}
        return {
            "taskId": task.id,
            "contextId": task.context_id,
            "status": task.status.state.value.removeprefix("TASK_STATE_").lower(),
            "messages": [m.json() for m in task.history],
            "statusMessage": message,
            "result": result,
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

    async def _read_resource(self, ctx, params):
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
