"""Static discovery for host startup. Every call carries its own access token."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ListToolsResult
from starlette.routing import Route

from wotbot.auth.delegation import authenticate, read_workspace
from wotbot.mcp.runtime import MCPRootEndpoint, tool_error


class DelegatedMCP:
    path = "/mcp/delegated"

    def __init__(self, assistant, settings):
        self.assistant = assistant
        config = read_workspace(settings.wotbot_delegation_file)
        self.tools = {name: assistant.tools[name] for name in config.tools}
        server = Server(
            "wotbot-delegated",
            version="1",
            on_list_tools=self.list_tools,
            on_call_tool=self.call_tool,
        )
        self.app = server.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[
                    s.strip() for s in settings.mcp_allowed_hosts.split(",") if s.strip()
                ],
                allowed_origins=[],
            ),
        )

    def install(self, app):
        endpoint = MCPRootEndpoint(self.app, path=self.path)
        app.router.routes.append(Route(self.path, endpoint, methods=["POST", "GET", "DELETE"]))

    @asynccontextmanager
    async def lifespan(self):
        async with self.app.router.lifespan_context(self.app):
            yield

    async def list_tools(self, ctx, params):
        return ListToolsResult(tools=list(self.tools.values()))

    async def call_tool(self, ctx, params):
        if params.name not in self.tools or ctx.request is None:
            return tool_error("Tool unavailable")
        try:
            principal = await asyncio.to_thread(authenticate, ctx.request, agent=True)
        except HTTPException:
            return tool_error("Delegated access denied")
        return await self.assistant.call_as(principal, params)
