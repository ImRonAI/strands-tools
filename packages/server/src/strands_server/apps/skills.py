# pyright: strict
"""Strands Agent Skills workspace: Pattern #2 (`skill`) & Pattern #3 (`use_skill`)."""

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

GENERATED_TOOLS = frozenset({"skill", "use_skill", "list_available_skills"})


class RunSkillForm(BaseModel):
    skill_name: str = "file-processing"
    request: str = "Summarize available skill capabilities."


COLUMNS = (
    ColumnSpec("name", "Skill Name"),
    ColumnSpec("description", "Description"),
    ColumnSpec("path", "Path"),
)

app = FastMCPApp("strands-skills")

skills_list = register_list_backend(
    app,
    name="skills_list",
    spec=ListSpec(
        tool="list_available_skills",
        data_path=("skills",),
        columns=COLUMNS,
        paging="none",
        static_args={},
    ),
)
skill_detail = register_detail_backend(
    app,
    name="skill_detail",
    tool="skill",
    id_param="skill_name",
)
skill_run_form = register_form_backend(
    app, name="skill_run_form", tool="use_skill", model=RunSkillForm
)


def workspace() -> PrefabApp:
    return list_workspace(
        title="Strands Agent Skills Workspace (Pattern #2 skill & Pattern #3 use_skill)",
        list_backend=skills_list,
        columns=COLUMNS,
        detail_backend=skill_detail,
        detail_fields=(("text", "Skill Instructions"),),
        create_form=(RunSkillForm, skill_run_form),
        notes=(
            "Implements Pattern #2 (create_skill_tool -> skill) and Pattern #3 (create_skill_agent_tool -> use_skill).",
            "Pattern #3 (use_skill) automatically equips each isolated skill sub-agent with its skill subdirectory tools and the active CodeMode meta tools (get_tags, search, get_schema, execute).",
        ),
    )


@app.ui("skills_workspace", description="Open the Strands Agent Skills (Pattern #2 & Pattern #3) workspace.")
def skills_workspace() -> PrefabApp:
    return workspace()
