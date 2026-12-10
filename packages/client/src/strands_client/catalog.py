# pyright: strict
from collections.abc import Mapping
from typing import Literal, cast

from fastmcp.client.client import CallToolResult
from mcp.types import Tool

from strands_client.connection import StrandsConnection

async def list_model_visible_tools(connection: StrandsConnection) -> list[Tool]:
    """The tools the server offers the model.

    The server marks each tool's audience in `_meta.ui.visibility`
    (https://gofastmcp.com/docs/apps/low-level.md#tool-visibility). A tool with no mark,
    or with `model` in its mark, is for the model. The rest are app-only.
    """
    visible: list[Tool] = []
    for tool in await connection.list_tools():
        ui: object = (tool.meta or {}).get("ui")
        audience: object = cast(Mapping[str, object], ui).get("visibility") if isinstance(ui, Mapping) else None
        if not isinstance(audience, list) or "model" in cast(list[object], audience):
            visible.append(tool)
    return visible


async def get_tags(
    connection: StrandsConnection,
    detail: Literal["brief", "full"] = "brief",
) -> CallToolResult:
    return await connection.call_tool("get_tags", {"detail": detail})


async def search(connection: StrandsConnection, query: str) -> CallToolResult:
    return await connection.call_tool("search", {"query": query})


async def get_schema(
    connection: StrandsConnection, tools: list[str]
) -> CallToolResult:
    return await connection.call_tool("get_schema", {"tools": tools})


async def execute(connection: StrandsConnection, code: str) -> CallToolResult:
    return await connection.call_tool("execute", {"code": code})
