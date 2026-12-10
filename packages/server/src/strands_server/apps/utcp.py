# pyright: strict
"""Strands UTCP workspace: Universal Tool Calling Protocol adapter workspace."""

from fastmcp.apps.app import FastMCPApp
from prefab_ui.app import PrefabApp

from strands_server.apps.recipes import (
    ColumnSpec,
    ListSpec,
    list_workspace,
    register_detail_backend,
    register_list_backend,
)

GENERATED_TOOLS: frozenset[str] = frozenset()

COLUMNS = (
    ColumnSpec("name", "Tool"),
    ColumnSpec("suite", "Suite"),
    ColumnSpec("tags", "Tags"),
    ColumnSpec("description", "Description"),
)

app = FastMCPApp("strands-utcp")

utcp_tools_list = register_list_backend(
    app,
    name="utcp_tools_list",
    spec=ListSpec(
        tool="search",
        data_path=("rows",),
        columns=COLUMNS,
        paging="none",
        static_args={"query": "strands_utcp"},
    ),
)
utcp_tool_detail = register_detail_backend(
    app,
    name="utcp_tool_detail",
    tool="search",
    id_param="query",
    static_args={"query": "strands_utcp"},
)


def workspace() -> PrefabApp:
    return list_workspace(
        title="Strands UTCP (Universal Tool Calling Protocol) Workspace",
        list_backend=utcp_tools_list,
        columns=COLUMNS,
        detail_backend=utcp_tool_detail,
        detail_fields=(("text", "Details"),),
        notes=(
            "Backed by native UtcpToolAdapter & UtcpAgentTool from universal-tool-calling-protocol/strands-utcp.",
        ),
    )


@app.ui("utcp_workspace", description="Open the Strands UTCP (Universal Tool Calling Protocol) workspace.")
def utcp_workspace() -> PrefabApp:
    return workspace()
