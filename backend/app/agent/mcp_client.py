"""A small MCP client. Genie, the evals and the smoke test all use it."""

import json
from contextlib import asynccontextmanager

from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client


class TwiggyClient:
    def __init__(self, client: Client):
        self.client = client

    async def tools(self) -> list:
        return (await self.client.list_tools()).tools

    async def call(self, name: str, arguments: dict | None = None) -> tuple[bool, dict]:
        """Return (ok, data). On failure, data has code, message and hint."""
        result = await self.client.call_tool(name, arguments or {})
        text = result.content[0].text if result.content else "{}"
        try:
            data = json.loads(text)
        except json.JSONDecodeError:  # the SDK's own message, such as a wrong argument type
            data = {"code": "INVALID_INPUT", "message": text[:500], "hint": "Fix the arguments."}
        return not result.is_error, data


@asynccontextmanager
async def connect(url: str, token: str, mode: str = "auto"):
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        create_mcp_http_client(headers=headers) as http,
        Client(streamable_http_client(url, http_client=http), mode=mode) as client,
    ):
        yield TwiggyClient(client)
