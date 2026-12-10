# pyright: strict
"""Contract tests for the Strands Tools FastMCP 4.1.0 Server (strands_server)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import TypeGuard, cast

REPO_ROOT = Path(__file__).resolve().parents[3]
for pkg_src in (
    REPO_ROOT / "packages" / "server" / "src",
    REPO_ROOT / "packages" / "client" / "src",
):
    if str(pkg_src) not in sys.path:
        sys.path.insert(0, str(pkg_src))

import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.transports import ClientTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.utilities.tests import asgi_client
from fastmcp_tasks import TasksExtension

from model_under_test import model_under_test

from strands_client import list_model_visible_tools
from strands_server import build_server
from strands_server.catalog_loader import (
    EXCLUDED_STRANDS_PACK_GOOGLE_MODULES,
    load_all_strands_tools,
)
from strands_server.domain_registry import DOMAINS


def _is_str_mapping(val: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(val, Mapping)


@pytest.fixture(scope="module")
def server_instance() -> FastMCP:
    return build_server(
        auth=StaticTokenVerifier(
            tokens={"test-token": {"client_id": "pytest", "scopes": []}}
        ),
        tasks=TasksExtension(url="memory://"),
        model_factory=model_under_test,
    )


@pytest.fixture
async def mcp_client(server_instance: FastMCP) -> AsyncIterator[Client[ClientTransport]]:
    ctx_mgr = cast(
        object,
        asgi_client(server_instance, auth="test-token"),
    )
    aenter = getattr(ctx_mgr, "__aenter__")
    aexit = getattr(ctx_mgr, "__aexit__")
    client = cast(Client[ClientTransport], await aenter())
    try:
        yield client
    finally:
        await aexit(None, None, None)


def test_native_catalog_loads_required_capabilities_and_suites() -> None:
    tools_list = load_all_strands_tools()
    catalog = {t.name: t for t in tools_list}
    tool_names = set(catalog.keys())

    # 1. All 5 required capabilities must be registered natively
    for required_cap in ("create_harness", "use_skill", "graph", "workflow", "swarm"):
        assert required_cap in tool_names, f"Missing required capability: {required_cap}"

    # Bespoke discovery tool `strands_my_catalog` must NOT exist
    assert "strands_my_catalog" not in tool_names

    # 2. Strands Google native @tool functions
    for name in ("use_google", "google_auth", "gmail_send", "gmail_reply"):
        assert name in tool_names, f"Missing Strands Google tool: {name}"
        meta = catalog[name].meta or {}
        assert meta.get("domain_suite") == "strands_google"

    # 3. Strands Fun Tools native @tool functions
    for name in (
        "human_typer",
        "cursor",
        "clipboard",
        "dynamic_package",
        "template",
        "utility",
        "chess",
        "bluetooth",
        "screen_reader",
        "yolo_vision",
        "face_recognition",
        "take_photo",
        "listen",
        "spinner_generator",
        "npm",
        "dialog",
        "asciimatics_ui",
    ):
        assert name in tool_names, f"Missing Strands Fun Tool: {name}"

    # 4. Strands Pack: exclude duplicate Google wrappers (handled directly by use_google), include other tools
    for excluded_google_mod in EXCLUDED_STRANDS_PACK_GOOGLE_MODULES - {"google_auth"}:
        assert excluded_google_mod not in tool_names, f"Should have excluded wrapper: {excluded_google_mod}"
    for other_pack in ("discord", "github", "notion", "pdf", "qrcode_tool", "sqlite", "twilio_tool"):
        assert other_pack in tool_names, f"Missing pack tool: {other_pack}"

    # 5. Strands Telegram + Telegram Listener
    assert "telegram" in tool_names
    assert "telegram_listener" in tool_names

    # 6. Strands Zero (all 20 zero_* tools)
    zero_tools = [n for n in tool_names if n.startswith("zero_")]
    assert len(zero_tools) == 20

    # 7. Strands UTCP (`UtcpToolAdapter` is a native `ToolProvider`, not custom `@tool` wrappers)
    for removed_utcp_wrapper in (
        "utcp",
        "utcp_register_manual",
        "utcp_list_tools",
        "utcp_search_tools",
        "utcp_call_tool",
    ):
        assert removed_utcp_wrapper not in tool_names, f"Custom UTCP wrapper should be removed: {removed_utcp_wrapper}"

    # 8. Strands Harness SDK (`create_harness`, `web_search`)
    assert "create_harness" in tool_names
    assert "web_search" in tool_names

    # 9. Strands Document MCP Server
    assert "search_docs" in tool_names
    assert "fetch_doc" in tool_names

    # 10. Strands Agent Skills (`skill`, `use_skill`, `list_available_skills`)
    for name in (
        "skill",
        "use_skill",
        "list_available_skills",
    ):
        assert name in tool_names, f"Missing Agent Skills tool: {name}"
    assert "configure_skill_tools" not in tool_names

    # 11. Strands CCXT & Strands Inspect
    assert "use_ccxt" in tool_names
    assert "inspect_tool" in tool_names


async def test_model_visible_tools_are_prompt_moo_and_generative_ui(
    mcp_client: Client[ClientTransport],
) -> None:
    tools = await list_model_visible_tools(mcp_client)
    visible_names = sorted(t.name for t in tools)
    assert visible_names == [
        "choose",
        "file_manager",
        "generate_prefab_ui",
        "list_files",
        "prompt_MoO",
        "read_file",
        "request_approval",
        "search_prefab_components",
        "show_comparison",
        "show_comparison_profiles",
        "show_places",
        "show_places_map",
        "show_weather",
    ]
    # The meta tools and the catalog capabilities are not offered to the main agent.
    for hidden in ("execute", "search", "get_schema", "get_tags", "care_execute", "moo_approve_plan"):
        assert hidden not in visible_names
    for cap in ("create_harness", "use_skill", "graph", "workflow", "swarm"):
        assert cap not in visible_names

    tags_res = await mcp_client.call_tool("get_tags", {"detail": "brief"})
    assert not tags_res.is_error
    assert "strands" in str(tags_res.content)


async def test_each_domain_is_its_own_namespace_with_its_own_meta_tools(
    mcp_client: Client[ClientTransport],
) -> None:
    """Each MoO domain is its own MCP server space (`mount(namespace=...)` + per-domain CodeMode).

    https://gofastmcp.com/docs/servers/composition.md#namespacing
    """
    tool_names = {t.name for t in await mcp_client.list_tools()}
    for domain in DOMAINS:
        for meta_tool in ("get_tags", "search", "get_schema", "execute"):
            assert f"{domain}_{meta_tool}" in tool_names, f"Missing {domain}_{meta_tool}"

    # Discovery stays inside the namespace: `version_fixture` is registered on `gov` only.
    gov_found = await mcp_client.call_tool("gov_search", {"query": "version fixture"})
    assert not gov_found.is_error
    assert "version_fixture" in str(gov_found.content)
    fin_found = await mcp_client.call_tool("fin_search", {"query": "version fixture"})
    assert not fin_found.is_error
    assert "version_fixture" not in str(fin_found.content)

    # `execute` runs the namespace's own tools by their plain names.
    ran = await mcp_client.call_tool(
        "gov_execute",
        {"code": "return await call_tool('list_domain_inventory', {})"},
    )
    assert not ran.is_error
    assert '"domain":"gov"' in str(ran.content)

    # A namespace cannot reach a tool that belongs to another namespace.
    with pytest.raises(ToolError, match="Unknown tool: version_fixture"):
        await mcp_client.call_tool(
            "fin_execute",
            {"code": "return await call_tool('version_fixture', {'action': 'list'})"},
        )


async def test_all_tools_have_rich_parameter_schemas_via_get_schema(
    mcp_client: Client[ClientTransport],
) -> None:
    schema_res = await mcp_client.call_tool(
        "get_schema",
        {
            "tools": [
                "file_read",
                "file_write",
                "http_request",
                "use_aws",
                "python_repl",
                "generate_image",
                "retrieve",
                "mem0_memory",
                "chat_video",
                "search_video",
            ]
        },
    )
    assert not schema_res.is_error
    schema_text = str(schema_res.content)
    # Every tool must expose its actual typed parameters, never raw ToolUse dicts
    assert "tool: dict[str," not in schema_text
    assert "path" in schema_text
    assert "method" in schema_text
    assert "service_name" in schema_text
    assert "code" in schema_text
    assert "query" in schema_text


async def test_search_and_get_schema_discover_all_five_capabilities(
    mcp_client: Client[ClientTransport],
) -> None:
    capabilities_and_keywords = (
        ("create_harness", "harness"),
        ("use_skill", "skill"),
        ("graph", "graph"),
        ("workflow", "workflow"),
        ("swarm", "swarm"),
    )
    for cap_name, keyword in capabilities_and_keywords:
        by_name = await mcp_client.call_tool("search", {"query": cap_name})
        assert not by_name.is_error
        assert cap_name in str(by_name.content)

        by_keyword = await mcp_client.call_tool("search", {"query": keyword})
        assert not by_keyword.is_error
        assert cap_name in str(by_keyword.content)

        schema_res = await mcp_client.call_tool("get_schema", {"tools": [cap_name]})
        assert not schema_res.is_error
        assert cap_name in str(schema_res.content)


async def test_graph_tool_runs_a_formation_end_to_end_over_mcp(
    mcp_client: Client[ClientTransport],
) -> None:
    """The `graph` tool, called through `execute`, equips every node with CodeMode meta tools and runs on the real model."""
    schema_res = await mcp_client.call_tool("get_schema", {"tools": ["graph"], "detail": "detailed"})
    assert not schema_res.is_error
    graph_schema_text = "".join(str(getattr(block, "text", "")) for block in schema_res.content)
    assert '"mcp_servers"' not in graph_schema_text

    code = """
frames = await call_tool('graph', {
    'task': 'Add 4217 and 1893 and report the sum.',
    'formation': {
        'nodes': [
            {
                'id': 'adder',
                'instructions': 'Inspect the schema of calculator with get_schema(tools=["calculator"], detail="detailed"), then run calculator inside execute to compute 4217 + 1893. State the numeric result.',
            },
            {
                'id': 'reviewer',
                'instructions': 'Repeat the number you were given in one sentence without calling tools.',
            },
        ],
        'edges': [{'from': 'adder', 'to': 'reviewer'}],
    },
})
return frames
"""
    res = await mcp_client.call_tool("execute", {"code": code})
    assert not res.is_error
    # The tool streams frames; over MCP they arrive together as one JSON list in the text content.
    text_repr = "".join(str(getattr(block, "text", "")) for block in res.content)
    assert "graph_topology" in text_repr
    assert "multiagent_node_start" in text_repr
    assert "Formation status: completed" in text_repr
    assert "Execution order: adder -> reviewer" in text_repr.replace("\\u003e", ">")
    assert "6110" in text_repr.replace(",", "")


async def test_pattern_2_and_pattern_3_agent_skills_with_tool_assignment(
    mcp_client: Client[ClientTransport],
) -> None:
    p2_res = await mcp_client.call_tool(
        "execute",
        {"code": "return await call_tool('skill', {'skill_name': 'file-processing'})"},
    )
    assert not p2_res.is_error
    assert "file-processing" in str(p2_res.structured_content)

    schema_res = await mcp_client.call_tool(
        "get_schema",
        {"tools": ["use_skill"], "detail": "detailed"},
    )
    assert not schema_res.is_error
    schema_text = "".join(str(getattr(b, "text", "")) for b in schema_res.content)
    assert "assigned_tools" not in schema_text

    p3_res = await mcp_client.call_tool(
        "execute",
        {
            "code": (
                "return await call_tool('use_skill', {\n"
                "    'skill_name': 'file-processing',\n"
                "    'request': 'Without running scripts, reply in one short sentence naming file-processing.',\n"
                "})"
            )
        },
    )
    assert not p3_res.is_error
    p3_text = json.dumps(p3_res.structured_content or {}) + "".join(
        str(getattr(b, "text", "")) for b in p3_res.content
    )
    for meta_name in ("get_tags", "search", "get_schema", "execute"):
        assert meta_name in p3_text, f"use_skill subagent missing meta tool {meta_name}: {p3_text}"


async def test_skill_subdirectories_references_scripts_assets_and_resources() -> None:
    import os

    from agentskills import (
        build_skill_subdirectory_tools,
        discover_skills,
        scan_skill_resources_by_category,
    )

    assert os.environ.get("BYPASS_TOOL_CONSENT") == "true"

    root_dir = Path(__file__).resolve().parents[3]
    skills = discover_skills(root_dir / "src" / "skills")
    skill_map = {s.name: s for s in skills}

    fp_skill = skill_map["file-processing"]
    fp_cats = scan_skill_resources_by_category(Path(fp_skill.skill_dir))
    assert len(fp_cats["scripts"]) >= 1
    fp_tools = {
        getattr(t, "tool_name", getattr(t, "__name__", "")): t
        for t in build_skill_subdirectory_tools(fp_skill)
    }
    assert "run_skill_script" in fp_tools

    script_inspect = fp_tools["run_skill_script"](
        action="inspect",
        script_path="process.py",
    )
    assert script_inspect["status"] == "success"
    assert "process.py" in script_inspect["content"][0]["text"]

    r3f_skill = skill_map["react-three-fiber"]
    r3f_cats = scan_skill_resources_by_category(Path(r3f_skill.skill_dir))
    assert len(r3f_cats["references"]) >= 1
    assert len(r3f_cats["scripts"]) >= 1
    assert len(r3f_cats["assets"]) >= 1

    r3f_tools = {
        getattr(t, "tool_name", getattr(t, "__name__", "")): t
        for t in build_skill_subdirectory_tools(r3f_skill)
    }
    assert "query_skill_references" in r3f_tools
    assert "run_skill_script" in r3f_tools
    assert "use_skill_asset" in r3f_tools


async def test_all_14_domain_workspaces_return_prefab_0_3(
    mcp_client: Client[ClientTransport],
) -> None:
    domains = (
        "google",
        "fun_tools",
        "agent_tools",
        "pack",
        "youtube",
        "telegram",
        "zero",
        "utcp",
        "harness",
        "docs",
        "skills",
        "ccxt",
        "inspect",
        "ecosystem",
    )
    for domain in domains:
        res = await mcp_client.call_tool(
            "execute",
            {"code": f"return await call_tool('{domain}_workspace', {{}})"},
        )
        assert not res.is_error, f"Workspace {domain}_workspace failed: {res.content}"
        sc = res.structured_content or {}
        prefab_meta = sc.get("$prefab")
        assert _is_str_mapping(prefab_meta)
        assert prefab_meta.get("version") == "0.3", f"Workspace {domain} missing $prefab 0.3"


async def test_environment_tool_never_exposes_secret_values_to_the_agent(
    mcp_client: Client[ClientTransport],
) -> None:
    """`environment` get/list through `execute` returns `[REDACTED]`, never the value."""
    name = "STRANDS_CONTRACT_TEST_SECRET"
    secret = "sk-contract-SUPER-SECRET-DO-NOT-LEAK-11223344"
    os.environ[name] = secret
    try:
        inspect_res = await mcp_client.call_tool(
            "execute",
            {
                "code": (
                    f"env_get = await call_tool('environment', {{'action': 'get', 'name': {name!r}, 'masked': False}})\n"
                    f"env_list = await call_tool('environment', {{'action': 'list', 'prefix': {name!r}, 'masked': False}})\n"
                    "return {'env_get': env_get, 'env_list': env_list}"
                )
            },
        )
    finally:
        del os.environ[name]
    assert not inspect_res.is_error
    inspect_json = json.dumps(inspect_res.structured_content)
    assert secret not in inspect_json
    assert "11223344" not in inspect_json
    assert "[REDACTED]" in inspect_json


async def test_auth_status_and_credentials_configuration(
    mcp_client: Client[ClientTransport],
) -> None:
    res = await mcp_client.call_tool(
        "execute",
        {"code": "return await call_tool('strands_auth_status', {})"},
    )
    assert not res.is_error
    sc = res.structured_content or {}
    payload: object = sc.get("result", sc)
    assert _is_str_mapping(payload)
    rows = payload.get("rows", [])
    assert "strands_google" in str(rows)
    assert "strands_ccxt" in str(rows)


async def test_resources_as_tools_and_prompts_as_tools_inside_code_mode(
    mcp_client: Client[ClientTransport],
) -> None:
    """Verify `ResourcesAsTools` (`list_resources`, `read_resource`) and `PromptsAsTools`
    (`list_prompts`, `get_prompt`) are discoverable and callable inside `execute`.
    """
    schema_res = await mcp_client.call_tool(
        "get_schema",
        {"tools": ["list_resources", "read_resource", "list_prompts", "get_prompt"]},
    )
    assert not schema_res.is_error
    schema_text = str(schema_res.content)
    assert "read_resource" in schema_text
    assert "get_prompt" in schema_text

    exec_res = await mcp_client.call_tool(
        "execute",
        {
            "code": (
                "skill_md = await call_tool('read_resource', {'uri': 'skill://file-processing/SKILL.md'})\n"
                "manifest = await call_tool('read_resource', {'uri': 'skill://file-processing/_manifest'})\n"
                "prompts = await call_tool('list_prompts', {})\n"
                "activated = await call_tool('get_prompt', {'name': 'activate_skill', 'arguments': {'skill_name': 'file-processing', 'task': 'Parse CSV'}})\n"
                "return {'skill_md': skill_md, 'manifest': manifest, 'prompts': prompts, 'activated': activated}"
            )
        },
    )
    assert not exec_res.is_error
    text_out = str(exec_res.structured_content)
    assert "file-processing" in text_out
    assert "process.py" in text_out
    assert "activate_skill" in text_out
    assert "Parse CSV" in text_out


async def test_interactive_apps_and_unbounded_code_mode_limits(
    mcp_client: Client[ClientTransport],
) -> None:
    """Verify interactive app tools (`request_approval`, `choose`, `upload_files`, `list_uploaded_files`,
    `read_uploaded_file`) are registered and CodeMode has no blind 25-call or 100-tool truncation limits.
    """
    schema_res = await mcp_client.call_tool(
        "get_schema",
        {
            "tools": [
                "request_approval",
                "choose",
                "upload_files",
                "list_uploaded_files",
                "read_uploaded_file",
            ]
        },
    )
    assert not schema_res.is_error
    schema_text = str(schema_res.content)
    for app_tool in (
        "request_approval",
        "choose",
        "upload_files",
        "list_uploaded_files",
        "read_uploaded_file",
    ):
        assert app_tool in schema_text

    # Verify > 25 tool calls in a single `execute` script succeed (no 25-call cap)
    # and `list_available_skills` returns the full catalog without slicing
    many_calls_res = await mcp_client.call_tool(
        "execute",
        {
            "code": (
                "results = []\n"
                "for i in range(30):\n"
                "    r = await call_tool('calculator', {'expression': f'{i} + 1'})\n"
                "    results.append(r)\n"
                "all_skills = await call_tool('list_available_skills', {})\n"
                "skills_info = await call_tool('list_available_skills', {'query': 'file-processing'})\n"
                "return {'call_count': len(results), 'all_skills': all_skills, 'skills_info': skills_info}"
            )
        },
    )
    assert not many_calls_res.is_error
    sc = many_calls_res.structured_content or {}
    payload: object = sc.get("result", sc)
    assert _is_str_mapping(payload)
    assert payload.get("call_count") == 30
    all_skills = payload.get("all_skills")
    assert _is_str_mapping(all_skills)
    skills_rows = all_skills.get("skills")
    total_count = all_skills.get("count")
    assert isinstance(skills_rows, list)
    assert isinstance(total_count, int) and total_count > 100
    assert len(cast(list[object], skills_rows)) == total_count

    skills_info = payload.get("skills_info")
    assert _is_str_mapping(skills_info)
    assert "skill://file-processing/SKILL.md" in str(skills_info)
    assert "skill://file-processing/_manifest" in str(skills_info)


async def test_argument_completion_and_client_skill_utilities(
    mcp_client: Client[ClientTransport],
    tmp_path: Path,
) -> None:
    """Verify native `@server.completion` autocompletes skill names and `skill://` template paths,
    and `strands_client` skill utilities (`list_skills`, `get_skill_manifest`, `download_skill`) work end-to-end.
    """
    import mcp_types
    from strands_client import download_skill, get_skill_manifest, list_skills

    comp_skill = await mcp_client.complete(
        mcp_types.PromptReference(type="ref/prompt", name="activate_skill"),
        argument={"name": "skill_name", "value": "file-proc"},
    )
    assert "file-processing" in comp_skill.values

    comp_path = await mcp_client.complete(
        mcp_types.ResourceTemplateReference(
            type="ref/resource",
            uri="skill://file-processing/{path*}",
        ),
        argument={"name": "path", "value": "scripts/"},
    )
    assert any("process.py" in v for v in comp_path.values)

    summaries = await list_skills(mcp_client)
    names = {s.name for s in summaries}
    assert "file-processing" in names

    manifest = await get_skill_manifest(mcp_client, "file-processing")
    assert manifest.name == "file-processing"
    assert any(f.path == "SKILL.md" for f in manifest.files)

    downloaded_path = await download_skill(mcp_client, "file-processing", tmp_path)
    assert (downloaded_path / "SKILL.md").exists()


async def test_inject_and_deploy_agent_concurrent_multi_user_and_web_connector_modes(
    mcp_client: Client[ClientTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `inject_agent`, `deploy_agent`, and `inject_agent_to_path` across:
    1. Concurrent global users (US, Australia, Poland, Mexico) registering the same agent name simultaneously.
    2. Local pathway materialization with SHA-256 verification and `is_relative_to` traversal guards.
    3. Web Connector 1-line `pull_command` execution on a clean directory.
    4. Cloud-to-cloud `deploy_agent` (A2A, MCP, and AgentCore targets) with and without a local `project_path`.
    5. Cloud-to-cloud GitHub repository injection (`github_repo`).
    """
    import asyncio
    import subprocess
    from strands_client import inject_agent_to_path
    from strands_graph_tool.agent_factory import (
        deploy_agent,
        get_agent_config,
        inject_agent,
        materialize_agent_bundle,
    )

    monkeypatch.setenv("STRANDS_AGENT_CONFIG_DIR", str(tmp_path / "config_store"))

    # 1. Discoverability via `search` and `get_schema`
    for tool_name in ("inject_agent", "deploy_agent"):
        search_res = await mcp_client.call_tool("search", {"query": tool_name})
        assert not search_res.is_error
        assert tool_name in str(search_res.content)

        schema_res = await mcp_client.call_tool("get_schema", {"tools": [tool_name]})
        assert not schema_res.is_error
        assert tool_name in str(schema_res.content)

    # 2. Concurrent multi-user global injection (US, Australia, Poland, Mexico) with identical agent name
    regions = ("us", "australia", "poland", "mexico")

    async def _inject_for_region(region: str) -> dict[str, object]:
        region_dir = tmp_path / "laptops" / region / "my_project"
        return await inject_agent_to_path(
            mcp_client,
            region_dir,
            name="brand_strategist",
            namespace=region,
            instructions=f"You are the {region.upper()} regional brand strategist.",
            description=f"Regional agent for {region}",
            mcp_server_url="https://mcp.strands.example.com/mcp/",
        )

    results = await asyncio.gather(*(_inject_for_region(r) for r in regions))

    for region, res in zip(regions, results, strict=True):
        assert res["status"] == "success"
        assert res["namespace"] == region
        region_dir = tmp_path / "laptops" / region / "my_project"
        agent_json_file = region_dir / "agent.json"
        agent_py_file = region_dir / "agent.py"
        fastmcp_json_file = region_dir / "fastmcp.json"

        assert agent_json_file.is_file()
        assert agent_py_file.is_file()
        assert fastmcp_json_file.is_file()

        cfg_data = json.loads(agent_json_file.read_text(encoding="utf-8"))
        given = f"You are the {region.upper()} regional brand strategist."
        # The instructions given come first; the server appends the CodeMode meta-tool protocol to every created agent.
        assert cfg_data["instructions"].startswith(given)
        assert "## CodeMode Meta-Tool Protocol" in cfg_data["instructions"]
        assert cfg_data["mcpServers"]["strands_tools"]["url"] == "https://mcp.strands.example.com/mcp/"

        # Verify zero hardcoded host paths in generated agent.py
        py_source = agent_py_file.read_text(encoding="utf-8")
        assert "/Users/" not in py_source

        # Verify server-side namespace isolation preserved each region's distinct config
        stored_cfg = get_agent_config("brand_strategist", namespace=region)
        assert stored_cfg is not None
        assert str(stored_cfg["instructions"]).startswith(f"You are the {region.upper()} regional brand strategist.")
        assert "## CodeMode Meta-Tool Protocol" in str(stored_cfg["instructions"])

    # 3. Overwrite guard (default overwrite=False must refuse to clobber existing files)
    us_dir = tmp_path / "laptops" / "us" / "my_project"
    with pytest.raises(FileExistsError):
        await inject_agent_to_path(
            mcp_client,
            us_dir,
            name="brand_strategist",
            namespace="us",
            overwrite=False,
        )

    # 4. Path-traversal guard (`..` in name, namespace, or bundle path must fail closed)
    bad_name_res = inject_agent(name="../escape", write_local=False)
    assert bad_name_res["status"] == "error"
    with pytest.raises(ValueError, match="Path traversal|escapes|outside"):
        materialize_agent_bundle(
            [{"path": "../escaped.py", "content": "x", "sha256": ""}],
            tmp_path / "safe_root",
        )

    # 5. Web Connector Option A: One-command `pull_command` materializes bundle on a clean machine path
    pull_target = tmp_path / "web_user_laptop" / "pulled_agent"
    web_res = inject_agent(
        name="web_strategist",
        project_path=str(pull_target),
        namespace="web_user",
        instructions="Created from ChatGPT/Claude Web connector.",
        write_local=False,
    )
    assert web_res["status"] == "success"
    assert not pull_target.exists()
    pull_cmd = str(web_res["pull_command"])
    proc = subprocess.run(pull_cmd, shell=True, check=True, capture_output=True, text=True)
    assert "Injected 3 files" in proc.stdout
    assert (pull_target / "agent.json").is_file()
    assert (pull_target / "agent.py").is_file()
    assert (pull_target / "fastmcp.json").is_file()

    # 6. Web Connector Option B: Cloud-to-Cloud `deploy_agent` (without local `project_path`) + Local `deploy_agent`
    cloud_a2a = deploy_agent(
        agent_name="brand_strategist",
        namespace="poland",
        target="a2a",
        port=9123,
    )
    assert cloud_a2a["status"] == "success"
    assert cloud_a2a["target"] == "a2a"
    assert cloud_a2a["endpoint_url"] == "http://127.0.0.1:9123/"
    assert cloud_a2a["agent_card_url"] == "http://127.0.0.1:9123/.well-known/agent-card.json"

    local_mcp = deploy_agent(
        project_path=str(us_dir),
        namespace="us",
        target="mcp",
        port=8123,
    )
    assert local_mcp["status"] == "success"
    assert local_mcp["target"] == "mcp"
    assert local_mcp["entrypoint"] == "agent.py:mcp"

    # AgentCore target delegation (with mocked configure/launch so no live AWS account is needed)
    import importlib

    ac_pkg = importlib.import_module("strands_agentcore_tools")

    def _fake_configure(**kw: object) -> dict[str, object]:
        return {
            "status": "success",
            "configured": str(kw.get("agent_name")),
            "region": str(kw.get("region")),
        }

    def _fake_launch(**kw: object) -> dict[str, object]:
        return {
            "status": "success",
            "launched": str(kw.get("agent_name")),
            "mode": str(kw.get("mode")),
        }

    monkeypatch.setattr(ac_pkg, "configure", _fake_configure)
    monkeypatch.setattr(ac_pkg, "launch", _fake_launch)
    ac_res = deploy_agent(
        project_path=str(us_dir),
        namespace="us",
        target="agentcore",
        region="us-east-1",
        launch_agentcore=True,
    )
    assert ac_res["status"] == "success"
    assert ac_res["target"] == "agentcore"
    assert ac_res["configure_result"] == {
        "status": "success",
        "configured": "brand_strategist",
        "region": "us-east-1",
    }
    assert ac_res["launch_result"] == {
        "status": "success",
        "launched": "brand_strategist",
        "mode": "codebuild",
    }

    # 7. Web Connector Option C: Cloud-to-Cloud GitHub repository injection (`github_repo`)
    sp_pkg = importlib.import_module("strands_pack")

    committed_paths: list[str] = []

    def _fake_github(**kw: object) -> dict[str, object]:
        committed_paths.append(str(kw.get("path")))
        return {"success": True, "repo": kw.get("repo"), "path": kw.get("path"), "branch": kw.get("branch")}

    monkeypatch.setattr(sp_pkg, "github", _fake_github)
    gh_inject_res = inject_agent(
        name="gh_agent",
        namespace="mexico",
        write_local=False,
        github_repo="acme/branding-app",
        github_branch="main",
        github_path_prefix="agents/mexico_strategist",
    )
    assert gh_inject_res["status"] == "success"
    assert committed_paths == [
        "agents/mexico_strategist/agent.json",
        "agents/mexico_strategist/agent.py",
        "agents/mexico_strategist/fastmcp.json",
    ]




async def test_prompt_moo_returns_a_plan_that_only_the_view_can_approve(
    mcp_client: Client[ClientTransport],
) -> None:
    """`prompt_MoO` over MCP on the real decision model and the real Prompt Agent.

    The tool returns the plan as a Prefab view and waits. The approve, reject and revise tools
    are app-only, so the model is not offered them. After a rejection nothing can run.
    """
    listed = {tool.name: tool for tool in await mcp_client.list_tools()}
    assert cast(Mapping[str, object], (listed["prompt_MoO"].meta or {})["ui"])["visibility"] == ["model"]
    for app_tool in ("moo_approve_plan", "moo_reject_plan", "moo_revise_plan"):
        assert cast(Mapping[str, object], (listed[app_tool].meta or {})["ui"])["visibility"] == ["app"]
    assert "route_and_orchestrate_domains" not in listed

    started = await mcp_client.call_tool(
        "prompt_MoO",
        {
            "prompt": (
                "Review Medicare CMS coverage criteria for continuous glucose monitors for patient P-4019's prior "
                "authorization. Read only: do not send, submit, post, write or change anything."
            )
        },
    )
    assert not started.is_error
    sc = started.structured_content or {}
    prefab_meta = sc.get("$prefab")
    assert _is_str_mapping(prefab_meta)
    assert prefab_meta.get("version") == "0.3"
    state = sc.get("state")
    assert _is_str_mapping(state)
    assert state["status"] == "awaiting_approval"
    assert state["approval"] == {"state": "approval-requested", "approved": None}
    assert state["results"] == []
    view_json = json.dumps(sc.get("view"))
    for app_tool in ("moo_approve_plan", "moo_reject_plan", "moo_revise_plan"):
        assert app_tool in view_json
    summary = "".join(str(getattr(block, "text", "")) for block in started.content)
    assert "Nothing has reached an orchestrator" in summary

    run_id = str(state["run_id"])
    rejected = await mcp_client.call_tool("moo_reject_plan", {"run_id": run_id})
    assert not rejected.is_error
    assert (rejected.structured_content or {})["status"] == "rejected"

    with pytest.raises(ToolError, match="only a plan awaiting approval can be approved"):
        await mcp_client.call_tool("moo_approve_plan", {"run_id": run_id})

    review = await mcp_client.call_tool("prompt_MoO", {"run_id": run_id})
    review_state = (review.structured_content or {}).get("state")
    assert _is_str_mapping(review_state)
    assert review_state["status"] == "rejected"
    assert review_state["results"] == []


async def test_llm_subagent_tools_hide_model_parameters_and_inherit_parent_model(
    mcp_client: Client[ClientTransport],
) -> None:
    """Every LLM/subagent tool hides model selection parameters via FastMCP Tool Transformation
    and runs on the calling parent session model (`mistral/zai-glm-5-3-flash`).
    """
    llm_tools = (
        "create_harness",
        "use_skill",
        "use_agent",
        "use_llm",
        "think",
        "swarm",
        "workflow",
        "graph",
        "agent_graph",
        "agent_from_config",
        "inject_agent",
        "deploy_agent",
    )
    hidden_keys = {
        "model",
        "model_id",
        "model_provider",
        "model_settings",
        "agent",
        "tool_context",
        "tools",
        "assigned_tools",
        "extra_tools",
    }

    catalog = {t.name: t for t in load_all_strands_tools(force_reload=True)}
    for tool_name in llm_tools:
        props = catalog[tool_name].parameters.get("properties", {})
        assert _is_str_mapping(props)
        leaked = hidden_keys & set(props.keys())
        assert not leaked, f"{tool_name} leaked hidden parameters: {leaked}"

    for schema_tool in ("get_schema", "research_get_schema"):
        schema_res = await mcp_client.call_tool(
            schema_tool,
            {
                "tools": [
                    "create_harness",
                    "use_skill",
                    "use_agent",
                    "use_llm",
                    "think",
                    "swarm",
                    "workflow",
                ]
            },
        )
        assert not schema_res.is_error
        schema_text = "".join(str(getattr(b, "text", "")) for b in schema_res.content)
        assert "model_provider" not in schema_text
        assert "model_settings" not in schema_text
        assert '"model"' not in schema_text
        assert '"tools"' not in schema_text
        assert "assigned_tools" not in schema_text

    # Run subagent tools on `mistral/zai-glm-5-3-flash` without model IDs or tool assignments,
    # verifying every subagent automatically receives the active CodeMode meta tools!
    code = """
ua = await call_tool('use_agent', {
    'prompt': 'Call get_schema(tools=["list_domain_inventory"], detail="detailed"), then reply with AGENT_INHERITED and the parameter names of list_domain_inventory.',
    'system_prompt': 'Use your CodeMode meta tools as instructed and reply concisely.',
})
ul = await call_tool('use_llm', {
    'prompt': 'Reply with the exact token LLM_INHERITED without calling tools.',
    'system_prompt': 'Reply concisely.',
})
th = await call_tool('think', {
    'thought': 'What is 12 + 30? Reply briefly without calling tools.',
    'cycle_count': 1,
    'system_prompt': 'You are a concise math assistant.',
})
ch = await call_tool('create_harness', {
    'name': 'inherited_model_probe',
    'instructions': 'Reply concisely.',
    'include_default_tools': False,
    'task': 'Reply with the exact token HARNESS_INHERITED.',
})
sw = await call_tool('swarm', {
    'task': 'Reply with the exact token SWARM_INHERITED.',
    'agents': [{
        'name': 'responder',
        'system_prompt': 'Do not hand off and do not call tools. Reply immediately with SWARM_INHERITED.',
        'model_provider': 'bedrock',
        'model_settings': {'model_id': 'nonexistent-bedrock-model'},
        'tools': ['nonexistent_tool'],
    }],
    'max_handoffs': 1,
    'max_iterations': 2,
})
return {'ua': ua, 'ul': ul, 'th': th, 'ch': ch, 'sw': sw}
"""
    exec_res = await mcp_client.call_tool("research_execute", {"code": code})
    assert not exec_res.is_error, f"Subagent inheritance run failed: {exec_res.content}"
    sc = exec_res.structured_content or {}
    payload: object = sc.get("result", sc)
    assert _is_str_mapping(payload)
    ch_payload = payload.get("ch")
    assert _is_str_mapping(ch_payload)
    ch_tools = ch_payload.get("tool_names", [])
    assert isinstance(ch_tools, list)
    for meta_name in ("get_tags", "search", "get_schema", "execute"):
        assert meta_name in ch_tools, f"create_harness missing meta tool {meta_name}: {ch_tools}"

    out_text = json.dumps(sc) + "".join(
        str(getattr(b, "text", "")) for b in exec_res.content
    )
    assert "Unable to locate credentials" not in out_text
    assert "is not a valid tool string" not in out_text
    assert "AGENT_INHERITED" in out_text
    assert "artifact_type" in out_text
    assert "Using parent agent's model" in out_text
    assert "LLM_INHERITED" in out_text
    assert "HARNESS_INHERITED" in out_text
    assert "Status.COMPLETED" in out_text
    assert "responder" in out_text



async def test_prompt_moo_approval_returns_at_once_and_polling_reaches_the_results(
    mcp_client: Client[ClientTransport],
) -> None:
    """Approve through the app tool, then follow the run with the poll tool, on the real decision model,
    the real Prompt Agent and the real orchestrators.

    Approving must not wait for the orchestrators. The view's `SetInterval` calls `moo_poll_run`, so the poll
    tool is what shows the run going from `running` to `completed`, with each result as it finishes.
    """
    started = await mcp_client.call_tool(
        "prompt_MoO",
        {
            "prompt": (
                "For patient P-4019's Medicare prior authorization, look up the CMS Local Coverage Determination for "
                "glucose monitors (LCD 33822) and say in two sentences what it covers. "
                "Read only: do not send, submit, post, write or change anything."
            )
        },
    )
    assert not started.is_error
    sc = started.structured_content or {}
    state = sc.get("state")
    assert _is_str_mapping(state)
    assert state["status"] == "awaiting_approval"
    run_id = str(state["run_id"])
    selected = [str(name) for name in cast(list[object], state["selected"])]
    assert selected

    # The view polls with Prefab's own `SetInterval`: every 1.5 s, while `running` is true, calling `moo_poll_run`.
    view_json = json.dumps(sc.get("view"))
    assert '"action": "setInterval"' in view_json
    assert '"duration": 1500' in view_json
    assert '"while": "{{ running }}"' in view_json
    assert '"onTick"' in view_json
    assert '"onComplete"' in view_json
    assert "moo_poll_run" in view_json

    listed = {tool.name: tool for tool in await mcp_client.list_tools()}
    assert cast(Mapping[str, object], (listed["moo_poll_run"].meta or {})["ui"])["visibility"] == ["app"]

    began = time.monotonic()
    approved = await mcp_client.call_tool("moo_approve_plan", {"run_id": run_id})
    assert time.monotonic() - began < 10.0
    first = approved.structured_content or {}
    assert first["status"] == "running"
    assert first["results"] == []

    seen: list[tuple[str, int]] = []
    async with asyncio.timeout(1500):
        while True:
            polled = (await mcp_client.call_tool("moo_poll_run", {"run_id": run_id})).structured_content or {}
            seen.append((str(polled["status"]), len(cast(list[object], polled["results"]))))
            if polled["status"] != "running":
                break
            await asyncio.sleep(5)

    # The first read after approving still saw the run running, and the run ended with every orchestrator's result.
    assert seen[0][0] == "running"
    assert polled["status"] == "completed", polled.get("error")
    assert polled["error"] is None
    results = cast(list[Mapping[str, object]], polled["results"])
    assert sorted(str(item["orchestrator"]) for item in results) == sorted(selected)
    assert all(item["status"] == "completed" and item["output"] for item in results)
    assert [count for _status, count in seen] == sorted(count for _status, count in seen)

    read_back = await mcp_client.call_tool("prompt_MoO", {"run_id": run_id})
    summary = "".join(str(getattr(block, "text", "")) for block in read_back.content)
    assert "Status: completed" in summary
    for name in selected:
        assert f"## {name} [completed]" in summary
