# pyright: strict
"""Strands Pack workspace: All non-Google Strands Pack tools + Runtime handlers."""

from fastmcp.apps.app import FastMCPApp
from prefab_ui.app import PrefabApp
from pydantic import BaseModel

from strands_server.apps.recipes import (
    ColumnSpec,
    ListSpec,
    list_workspace,
    register_detail_backend,
    register_form_backend,
    register_list_backend,
)


class PackSchedulerForm(BaseModel):
    action: str = "list_jobs"


COLUMNS = (
    ColumnSpec("name", "Tool"),
    ColumnSpec("suite", "Suite"),
    ColumnSpec("tags", "Tags"),
    ColumnSpec("description", "Description"),
)

app = FastMCPApp("strands-pack")

pack_tools_list = register_list_backend(
    app,
    name="pack_tools_list",
    spec=ListSpec(
        tool="search",
        data_path=("rows",),
        columns=COLUMNS,
        paging="none",
        static_args={"query": "strands_pack"},
    ),
)
pack_tool_detail = register_detail_backend(
    app,
    name="pack_tool_detail",
    tool="search",
    id_param="query",
    static_args={"query": "strands_pack"},
)
pack_job_run = register_form_backend(
    app, name="pack_job_run", tool="local_scheduler", model=PackSchedulerForm
)


def workspace() -> PrefabApp:
    return list_workspace(
        title="Strands Pack Workspace",
        list_backend=pack_tools_list,
        columns=COLUMNS,
        detail_backend=pack_tool_detail,
        detail_fields=(("text", "Details"),),
        create_form=(PackSchedulerForm, pack_job_run),
        notes=(
            "Includes direct non-wrapper tools from strands-pack.",
            "Google APIs are accessed directly via use_google and AWS APIs via use_aws.",
        ),
    )


@app.ui("pack_workspace", description="Open the Strands Pack & Runtime workspace.")
def pack_workspace() -> PrefabApp:
    return workspace()
