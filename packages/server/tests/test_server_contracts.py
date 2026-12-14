# pyright: strict
"""Contract tests for the Strands Tools FastMCP 4.1.0 Server (`strands_server`)."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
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

from strands_client import (
    download_skill,
    get_skill_manifest,
    inject_agent_to_path,
    list_model_visible_tools,
    list_skills,
)
from strands_server import build_server
from strands_server.catalog_loader import (
    EXCLUDED_STRANDS_PACK_GOOGLE_MODULES,
    load_all_strands_tools,
)
from strands_server.domain_registry import DOMAINS, DomainName
from strands_server.operations import OperationsComposition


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


@pytest.fixture(scope="module")
def ops_composition(tmp_path_factory: pytest.TempPathFactory) -> OperationsComposition:
    db_path = tmp_path_factory.mktemp("contracts_ops") / "inventory.db"
    return OperationsComposition(
        inventory_db_path=db_path,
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

    # 3. Core Strands Tools & Fun Tools
    for name in (
        "environment",
        "file_read",
        "file_write",
        "http_request",
        "python_repl",
        "use_aws",
        "mem0_memory",
        "human_typer",
        "cursor",
        "clipboard",
        "dynamic_package",
        "template",
        "utility",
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
        assert name in tool_names, f"Missing core/fun tool: {name}"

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
    for name in ("skill", "use_skill", "list_available_skills"):
        assert name in tool_names, f"Missing Agent Skills tool: {name}"
    assert "configure_skill_tools" not in tool_names

    # 11. Strands CCXT & Strands Inspect
    assert "use_ccxt" in tool_names
    assert "inspect_tool" in tool_names


async def test_model_visible_tools_are_prompt_moo_and_generative_ui(
    mcp_client: Client[ClientTransport],
) -> None:
    """Root server exposes strictly `prompt_MoO` + Prefab UI tools to the model; zero CodeMode leaks."""
    tools = await list_model_visible_tools(mcp_client)
    visible_names = sorted(t.name for t in tools)
    assert visible_names == [
        "generate_prefab_ui",
        "prompt_MoO",
        "search_prefab_components",
        "show_comparison",
        "show_comparison_profiles",
        "show_places",
        "show_places_map",
        "show_weather",
    ]
    all_root_names = sorted(t.name for t in await mcp_client.list_tools())
    assert all_root_names == [
        "generate_prefab_ui",
        "moo_approve_plan",
        "moo_poll_run",
        "moo_reject_plan",
        "moo_revise_plan",
        "prompt_MoO",
        "search_prefab_components",
        "show_comparison",
        "show_comparison_profiles",
        "show_places",
        "show_places_map",
        "show_weather",
    ]
    for hidden in ("execute", "search", "get_schema", "get_tags", "care_execute", "moo_approve_plan"):
        assert hidden not in visible_names
    for cap in ("create_harness", "use_skill", "graph", "workflow", "swarm"):
        assert cap not in visible_names


async def test_each_domain_is_its_own_namespace_with_its_own_meta_tools(
    ops_composition: OperationsComposition,
) -> None:
    """Each of the 14 MoO domains has its own isolated FastMCP CodeMode server (`get_tags`, `search`, `get_schema`, `execute`)."""
    for domain in DOMAINS:
        cm_server = ops_composition.get_domain_codemode_server(domain)
        async with Client(cm_server) as client:
            tool_names = {t.name for t in await client.list_tools()}
            for meta_tool in ("get_tags", "search", "get_schema", "execute"):
                assert meta_tool in tool_names, f"Domain {domain!r} missing {meta_tool}"

    # Discovery stays inside the domain: `version_fixture` is registered on `gov` only.
    async with Client(ops_composition.get_domain_codemode_server("gov")) as gov_client:
        gov_found = await gov_client.call_tool("search", {"query": "version fixture"})
        assert not gov_found.is_error
        assert "version_fixture" in str(gov_found.content)

        ran = await gov_client.call_tool(
            "execute",
            {"code": "return await call_tool('list_domain_inventory', {})"},
        )
        assert not ran.is_error
        assert '"domain":"gov"' in str(ran.content)

    # A domain cannot reach a tool that belongs only to another domain.
    async with Client(ops_composition.get_domain_codemode_server("fin")) as fin_client:
        fin_found = await fin_client.call_tool("search", {"query": "version fixture"})
        assert not fin_found.is_error
        assert "version_fixture" not in str(fin_found.content)
        with pytest.raises(ToolError, match="Unknown tool: version_fixture"):
            await fin_client.call_tool(
                "execute",
                {"code": "return await call_tool('version_fixture', {'action': 'list'})"},
            )


async def test_all_tools_have_rich_parameter_schemas_via_get_schema(
    ops_composition: OperationsComposition,
) -> None:
    domain_probes: tuple[tuple[DomainName, list[str], list[str]], ...] = (
        ("store", ["file_read", "file_write"], ["path"]),
        ("devops", ["python_repl", "use_aws", "http_request"], ["code", "service_name", "method"]),
        ("research", ["search_video"], ["query"]),
        ("mem", ["retrieve", "mem0_memory"], ["query"]),
    )
    for domain_name, tool_names, expected_params in domain_probes:
        cm = ops_composition.get_domain_codemode_server(domain_name)
        async with Client(cm) as client:
            schema_res = await client.call_tool("get_schema", {"tools": tool_names})
            assert not schema_res.is_error
            schema_text = str(schema_res.content)
            assert "tool: dict[str," not in schema_text
            for param in expected_params:
                assert param in schema_text, f"Missing param {param!r} in {domain_name} schema"


async def test_search_and_get_schema_discover_all_five_capabilities(
    ops_composition: OperationsComposition,
) -> None:
    capabilities_and_keywords = (
        ("create_harness", "harness"),
        ("use_skill", "skill"),
        ("graph", "graph"),
        ("workflow", "workflow"),
        ("swarm", "swarm"),
    )
    async with Client(ops_composition.get_domain_codemode_server("data")) as client:
        for cap_name, keyword in capabilities_and_keywords:
            by_name = await client.call_tool("search", {"query": cap_name})
            assert not by_name.is_error
            assert cap_name in str(by_name.content)

            by_keyword = await client.call_tool("search", {"query": keyword})
            assert not by_keyword.is_error
            assert cap_name in str(by_keyword.content)

            schema_res = await client.call_tool("get_schema", {"tools": [cap_name]})
            assert not schema_res.is_error
            assert cap_name in str(schema_res.content)


async def test_skill_subdirectories_references_scripts_assets_and_resources() -> None:
    from agentskills import (
        build_skill_subdirectory_tools,
        discover_skills,
        scan_skill_resources_by_category,
    )

    assert os.environ.get("BYPASS_TOOL_CONSENT") == "true"

    root_dir = Path(__file__).resolve().parents[3]
    skills = discover_skills(root_dir / "src" / "skills")
    skill_map = {s.name: s for s in skills}

    sc_skill = skill_map["skill-creator"]
    sc_cats = scan_skill_resources_by_category(Path(sc_skill.skill_dir))
    assert len(sc_cats["scripts"]) >= 1
    assert len(sc_cats["references"]) >= 1
    sc_tools = {
        getattr(t, "tool_name", getattr(t, "__name__", "")): t
        for t in build_skill_subdirectory_tools(sc_skill)
    }
    assert "run_skill_script" in sc_tools
    script_inspect = sc_tools["run_skill_script"](
        action="inspect",
        script_path="quick_validate.py",
    )
    assert script_inspect["status"] == "success"
    assert "quick_validate.py" in script_inspect["content"][0]["text"]

    pe_skill = skill_map["prompt-engineering-patterns"]
    pe_cats = scan_skill_resources_by_category(Path(pe_skill.skill_dir))
    assert len(pe_cats["references"]) >= 1
    assert len(pe_cats["scripts"]) >= 1
    assert len(pe_cats["assets"]) >= 1
    pe_tools = {
        getattr(t, "tool_name", getattr(t, "__name__", "")): t
        for t in build_skill_subdirectory_tools(pe_skill)
    }
    assert "query_skill_references" in pe_tools
    assert "run_skill_script" in pe_tools
    assert "use_skill_asset" in pe_tools


async def test_environment_tool_never_exposes_secret_values_to_the_agent(
    ops_composition: OperationsComposition,
) -> None:
    """`environment` get/list through domain CodeMode `execute` returns `[REDACTED]`, never the value."""
    name = "STRANDS_CONTRACT_TEST_SECRET"
    secret = "sk-contract-SUPER-SECRET-DO-NOT-LEAK-11223344"
    os.environ[name] = secret
    try:
        async with Client(ops_composition.get_domain_codemode_server("devops")) as client:
            inspect_res = await client.call_tool(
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


async def test_resources_as_tools_and_prompts_as_tools_inside_code_mode(
    ops_composition: OperationsComposition,
) -> None:
    """Verify `ResourcesAsTools` and `PromptsAsTools` work inside domain CodeMode `execute`."""
    async with Client(ops_composition.get_domain_codemode_server("care")) as client:
        schema_res = await client.call_tool(
            "get_schema",
            {"tools": ["list_resources", "read_resource", "list_prompts", "get_prompt"]},
        )
        assert not schema_res.is_error
        schema_text = str(schema_res.content)
        assert "read_resource" in schema_text
        assert "get_prompt" in schema_text

        exec_res = await client.call_tool(
            "execute",
            {
                "code": (
                    "skill_md = await call_tool('read_resource', {'uri': 'skill://prefab-design-system/SKILL.md'})\n"
                    "manifest = await call_tool('read_resource', {'uri': 'skill://prefab-design-system/_manifest'})\n"
                    "return {'skill_md': skill_md, 'manifest': manifest}"
                )
            },
        )
        assert not exec_res.is_error
        text_out = str(exec_res.structured_content)
        assert "prefab-design-system" in text_out
        assert "house.css" in text_out


async def test_interactive_apps_and_unbounded_code_mode_limits(
    ops_composition: OperationsComposition,
) -> None:
    """Verify interactive apps on `operations` and unbounded `execute` calls inside domain CodeMode."""
    async with Client(ops_composition.operations) as ops_client:
        schema_res = await ops_client.call_tool(
            "get_schema",
            {"tools": ["request_approval", "choose", "store_files", "list_files", "read_file", "file_manager"]},
        )
        assert not schema_res.is_error
        schema_text = str(schema_res.content)
        for app_tool in ("request_approval", "choose", "store_files", "list_files", "read_file", "file_manager"):
            assert app_tool in schema_text

    async with Client(ops_composition.get_domain_codemode_server("data")) as client:
        many_calls_res = await client.call_tool(
            "execute",
            {
                "code": (
                    "results = []\n"
                    "for i in range(30):\n"
                    "    r = await call_tool('list_domain_inventory', {})\n"
                    "    results.append(r)\n"
                    "all_skills = await call_tool('list_available_skills', {})\n"
                    "skills_info = await call_tool('list_available_skills', {'query': 'prefab-design-system'})\n"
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
        assert isinstance(total_count, int) and total_count >= 9
        assert len(cast(list[object], skills_rows)) == total_count

        skills_info = payload.get("skills_info")
        assert _is_str_mapping(skills_info)
        assert "skill://prefab-design-system/SKILL.md" in str(skills_info)
        assert "skill://prefab-design-system/_manifest" in str(skills_info)


async def test_client_skill_utilities(
    ops_composition: OperationsComposition,
    tmp_path: Path,
) -> None:
    """Verify `strands_client` skill utilities (`list_skills`, `get_skill_manifest`, `download_skill`) end-to-end."""
    async with Client(ops_composition.get_sub_server("care")) as raw_client:
        client = cast("Client[ClientTransport]", raw_client)
        summaries = await list_skills(client)
        names = {s.name for s in summaries}
        assert "prefab-design-system" in names
        assert "strands-server-navigation" in names

        manifest = await get_skill_manifest(client, "prefab-design-system")
        assert manifest.name == "prefab-design-system"
        assert any(f.path == "SKILL.md" for f in manifest.files)

        downloaded_path = await download_skill(client, "prefab-design-system", tmp_path)
        assert (downloaded_path / "SKILL.md").exists()


async def test_inject_and_deploy_agent_concurrent_multi_user_and_web_connector_modes(
    ops_composition: OperationsComposition,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `inject_agent`, `deploy_agent`, and `inject_agent_to_path` across concurrent users and targets."""
    from strands_graph_tool.agent_factory import (
        deploy_agent,
        get_agent_config,
        inject_agent,
        materialize_agent_bundle,
    )

    monkeypatch.setenv("STRANDS_AGENT_CONFIG_DIR", str(tmp_path / "config_store"))

    async with Client(ops_composition.get_domain_codemode_server("devops")) as raw_client:
        devops_client = cast("Client[ClientTransport]", raw_client)
        # 1. Discoverability via `search` and `get_schema`
        for tool_name in ("inject_agent", "deploy_agent"):
            search_res = await devops_client.call_tool("search", {"query": tool_name})
            assert not search_res.is_error
            assert tool_name in str(search_res.content)

            schema_res = await devops_client.call_tool("get_schema", {"tools": [tool_name]})
            assert not schema_res.is_error
            assert tool_name in str(schema_res.content)

        # 2. Concurrent multi-user global injection (US, Australia, Poland, Mexico) with identical agent name
        regions = ("us", "australia", "poland", "mexico")

        async def _inject_for_region(region: str) -> dict[str, object]:
            region_dir = tmp_path / "laptops" / region / "my_project"
            return await inject_agent_to_path(
                devops_client,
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
            assert cfg_data["instructions"].startswith(given)
            assert "## CodeMode Meta-Tool Protocol" in cfg_data["instructions"]
            assert cfg_data["mcpServers"]["strands_tools"]["url"] == "https://mcp.strands.example.com/mcp/"

            py_source = agent_py_file.read_text(encoding="utf-8")
            assert "/Users/" not in py_source

            stored_cfg = get_agent_config("brand_strategist", namespace=region)
            assert stored_cfg is not None
            assert str(stored_cfg["instructions"]).startswith(given)
            assert "## CodeMode Meta-Tool Protocol" in str(stored_cfg["instructions"])

        # 3. Overwrite guard
        us_dir = tmp_path / "laptops" / "us" / "my_project"
        with pytest.raises(FileExistsError):
            await inject_agent_to_path(
                devops_client,
                us_dir,
                name="brand_strategist",
                namespace="us",
                overwrite=False,
            )

    # 4. Path-traversal guard
    bad_name_res = inject_agent(name="../escape", write_local=False)
    assert bad_name_res["status"] == "error"
    with pytest.raises(ValueError, match="Path traversal|escapes|outside"):
        materialize_agent_bundle(
            [{"path": "../escaped.py", "content": "x", "sha256": ""}],
            tmp_path / "safe_root",
        )

    # 5. Web Connector Option A: One-command `pull_command`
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

    # 6. Cloud-to-Cloud & Local `deploy_agent`
    cloud_a2a = deploy_agent(agent_name="brand_strategist", namespace="poland", target="a2a", port=9123)
    assert cloud_a2a["status"] == "success"
    assert cloud_a2a["endpoint_url"] == "http://127.0.0.1:9123/"

    us_dir = tmp_path / "laptops" / "us" / "my_project"
    local_mcp = deploy_agent(project_path=str(us_dir), namespace="us", target="mcp", port=8123)
    assert local_mcp["status"] == "success"
    assert local_mcp["entrypoint"] == "agent.py:mcp"

    ac_pkg = importlib.import_module("strands_agentcore_tools")

    def _fake_configure(**kw: object) -> dict[str, object]:
        return {"status": "success", "configured": str(kw.get("agent_name")), "region": str(kw.get("region"))}

    def _fake_launch(**kw: object) -> dict[str, object]:
        return {"status": "success", "launched": str(kw.get("agent_name")), "mode": str(kw.get("mode"))}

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
    assert ac_res["configure_result"] == {"status": "success", "configured": "brand_strategist", "region": "us-east-1"}
    assert ac_res["launch_result"] == {"status": "success", "launched": "brand_strategist", "mode": "codebuild"}

    # 7. Cloud-to-Cloud GitHub injection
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


async def test_llm_subagent_tools_hide_model_parameters(
    ops_composition: OperationsComposition,
) -> None:
    """Every LLM/subagent tool hides model selection parameters via FastMCP Tool Transformation."""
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

    async with Client(ops_composition.get_domain_codemode_server("research")) as client:
        schema_res = await client.call_tool(
            "get_schema",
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


@pytest.mark.slow
async def test_prompt_moo_returns_a_plan_that_only_the_view_can_approve(
    mcp_client: Client[ClientTransport],
) -> None:
    """`prompt_MoO` over MCP on the real decision model and the real Prompt Agent (non-blocking)."""
    listed = {tool.name: tool for tool in await mcp_client.list_tools()}
    assert cast(Mapping[str, object], (listed["prompt_MoO"].meta or {})["ui"])["visibility"] == ["model"]
    for app_tool in ("moo_approve_plan", "moo_reject_plan", "moo_revise_plan", "moo_poll_run"):
        assert cast(Mapping[str, object], (listed[app_tool].meta or {})["ui"])["visibility"] == ["app"]
    assert "route_and_orchestrate_domains" not in listed

    began_plan = time.monotonic()
    started = await mcp_client.call_tool(
        "prompt_MoO",
        {
            "prompt": (
                "Review Medicare CMS coverage criteria for continuous glucose monitors for patient P-4019's prior "
                "authorization. Read only: do not send, submit, post, write or change anything."
            )
        },
    )
    assert time.monotonic() - began_plan < 10.0
    assert not started.is_error
    sc = started.structured_content or {}
    prefab_meta = sc.get("$prefab")
    assert _is_str_mapping(prefab_meta)
    assert prefab_meta.get("version") == "0.3"
    state = sc.get("state")
    assert _is_str_mapping(state)
    assert state["status"] in ("planning", "awaiting_approval")
    assert state["results"] == []
    view_json = json.dumps(sc.get("view"))
    for app_tool in ("moo_approve_plan", "moo_reject_plan", "moo_revise_plan", "moo_poll_run"):
        assert app_tool in view_json

    run_id = str(state["run_id"])
    polled_plan: Mapping[str, object] = state
    async with asyncio.timeout(900):
        while polled_plan.get("status") == "planning":
            await asyncio.sleep(2)
            polled_plan = (await mcp_client.call_tool("moo_poll_run", {"run_id": run_id})).structured_content or {}
    assert polled_plan["status"] == "awaiting_approval", polled_plan.get("error")
    assert polled_plan["approval"] == {"state": "approval-requested", "approved": None}

    ready_view = await mcp_client.call_tool("prompt_MoO", {"run_id": run_id})
    summary = "".join(str(getattr(block, "text", "")) for block in ready_view.content)
    assert "Nothing has reached an orchestrator" in summary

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


@pytest.mark.slow
async def test_prompt_moo_approval_returns_at_once_and_polling_reaches_the_results(
    mcp_client: Client[ClientTransport],
) -> None:
    """Approve through the app tool, then follow the run with `moo_poll_run` until completion."""
    began_plan = time.monotonic()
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
    assert time.monotonic() - began_plan < 10.0
    assert not started.is_error
    sc = started.structured_content or {}
    state = sc.get("state")
    assert _is_str_mapping(state)
    assert state["status"] in ("planning", "awaiting_approval")
    run_id = str(state["run_id"])

    view_json = json.dumps(sc)
    assert '"action": "setInterval"' in view_json
    assert '"duration": 1500' in view_json
    assert '"while": "{{ planning }}"' in view_json
    assert '"while": "{{ running }}"' in view_json
    assert '"onTick"' in view_json
    assert '"onComplete"' in view_json
    assert "moo_poll_run" in view_json

    polled_plan: Mapping[str, object] = state
    async with asyncio.timeout(900):
        while polled_plan.get("status") == "planning":
            await asyncio.sleep(2)
            polled_plan = (await mcp_client.call_tool("moo_poll_run", {"run_id": run_id})).structured_content or {}
    assert polled_plan["status"] == "awaiting_approval", polled_plan.get("error")
    selected = [str(name) for name in cast(list[object], polled_plan["selected"])]
    assert selected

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
