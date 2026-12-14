# pyright: strict
"""Verbatim FastMCP 4.1.0 server contract tests (in-process Client + HTTP ASGI + dynamic skills.sh).

Follows `fastmcp-server` skill & `https://gofastmcp.com/docs/development/tests.md`:
- Verify public schemas, results, resources, and `ToolError` behavior through `fastmcp.Client(server)`.
- Verify HTTP endpoints (`/health`, `/ready`, authenticated `/mcp`) through the real ASGI app.
- Verify per-domain CodeMode isolation and dynamic `skills.sh` lifecycle across all 14 domains.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TypeGuard, cast

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import ClientTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp_tasks import TasksExtension

from strands_client import list_model_visible_tools
from strands_server.__main__ import build_http_app
from strands_server.domain_registry import DOMAINS
from strands_server.operations import OperationsComposition
from strands_server.runtime.skills_sh import BASELINE_SKILLS_SH_TOOLS
from strands_server.server import SERVER_NAME, build_server


def _is_str_mapping(val: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(val, Mapping)


@pytest.mark.asyncio
async def test_root_server_lean_surface_schemas_resources_and_masked_errors() -> None:
    """Root server exposes only `prompt_MoO` + Prefab UI tools, root skills, and clean `ToolError`s."""
    server = build_server(
        tasks=TasksExtension(url="memory://"),
        mask_error_details=True,
    )

    async with Client(server) as client:
        all_tools = await client.list_tools()
        all_names = sorted(t.name for t in all_tools)
        assert all_names == [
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

        visible = await list_model_visible_tools(cast("Client[ClientTransport]", client))
        assert sorted(t.name for t in visible) == [
            "generate_prefab_ui",
            "prompt_MoO",
            "search_prefab_components",
            "show_comparison",
            "show_comparison_profiles",
            "show_places",
            "show_places_map",
            "show_weather",
        ]

        # Inspect `prompt_MoO` schema as the client receives it (MCP SDK v2 uses snake_case `input_schema`)
        by_name = {t.name: t for t in all_tools}
        prompt_moo_schema = by_name["prompt_MoO"].input_schema
        props = prompt_moo_schema.get("properties")
        assert _is_str_mapping(props)
        for field_name in ("prompt", "run_id", "feedback"):
            field_schema = props.get(field_name)
            assert _is_str_mapping(field_schema)
            assert str(field_schema.get("description", "")).strip(), f"Missing description on {field_name}"

        # Meaningful client errors survive `mask_error_details=True` via `ToolError`
        with pytest.raises(ToolError, match="Give `prompt` to start a run"):
            await client.call_tool("prompt_MoO", {})

        with pytest.raises(ToolError, match="Unknown run_id"):
            await client.call_tool("prompt_MoO", {"run_id": "nonexistent-run-id"})

        # Root skill:// resources are readable without adding extra tools
        nav_blocks = await client.read_resource("skill://strands-server-navigation/SKILL.md")
        assert nav_blocks and "prompt_MoO" in str(getattr(nav_blocks[0], "text", ""))
        design_blocks = await client.read_resource("skill://prefab-design-system/SKILL.md")
        assert design_blocks and "show_places" in str(getattr(design_blocks[0], "text", ""))


@pytest.mark.asyncio
async def test_http_asgi_health_ready_and_authenticated_mcp() -> None:
    """Real Streamable HTTP ASGI app serves `/health`, `/ready`, and bearer-protected `/mcp`."""
    server = build_server(
        auth=StaticTokenVerifier(tokens={"test-bearer-token-1234567890": {"client_id": "pytest", "scopes": []}}),
        tasks=TasksExtension(url="memory://"),
        mask_error_details=True,
    )
    asgi_app = build_http_app(server)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi_app), base_url="http://testserver") as http:
        health = await http.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "healthy"
        assert health.json()["service"] == SERVER_NAME

        ready = await http.get("/ready")
        assert ready.status_code == 200
        ready_body = ready.json()
        assert ready_body["status"] == "ready"
        assert isinstance(ready_body["mounted_proxies"], list)

        # Unauthenticated MCP POST must be rejected by StaticTokenVerifier
        unauth = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert unauth.status_code == 401


@pytest.mark.asyncio
async def test_14_domains_baseline_skills_sh_and_live_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All 14 domains expose baseline `skills.sh` tools and dynamically reload `skill://` resources."""
    writable_skills = tmp_path / "dynamic_skills"
    writable_skills.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STRANDS_SKILLS_DIR", str(writable_skills))

    composition = OperationsComposition(
        inventory_db_path=tmp_path / "ops.db",
        mask_error_details=True,
    )

    # Every domain sub-server has all 5 baseline skills.sh tools inside its CodeMode gateway
    for domain in DOMAINS:
        sub_tools = {t.name for t in await composition.get_sub_server(domain).list_tools()}
        for tool_name in BASELINE_SKILLS_SH_TOOLS:
            assert tool_name in sub_tools, f"Domain {domain!r} missing {tool_name}"

    care_cm = composition.get_domain_codemode_server("care")
    async with Client(care_cm) as client:
        # 1. Create a new skill dynamically via CodeMode execute
        created = await client.call_tool(
            "execute",
            {
                "code": (
                    "return await call_tool('skills_create', {"
                    "'name': 'live-test-skill', "
                    "'description': 'Temporary skill proving zero-restart reload.', "
                    "'body': '# Live Test Skill\\nInitial body.', "
                    "'files': {'references/notes.md': 'Reference v1'}"
                    "})"
                )
            },
        )
        assert not created.is_error
        assert "live-test-skill" in str(created.content)

        # 2. Immediately visible via list_available_skills and readable via skill:// URI
        listed = await client.call_tool(
            "execute",
            {"code": "return await call_tool('list_available_skills', {'query': 'live-test-skill'})"},
        )
        assert "live-test-skill" in str(listed.content)

        read_md = await client.call_tool(
            "execute",
            {"code": "return await call_tool('read_resource', {'uri': 'skill://live-test-skill/SKILL.md'})"},
        )
        assert "Initial body." in str(read_md.content)

        # 3. Edit the skill in place and verify updated content immediately
        edited = await client.call_tool(
            "execute",
            {
                "code": (
                    "return await call_tool('skills_edit', {"
                    "'name': 'live-test-skill', "
                    "'target': 'Initial body.', "
                    "'replacement': 'Updated body v2.'"
                    "})"
                )
            },
        )
        assert not edited.is_error

        read_md_v2 = await client.call_tool(
            "execute",
            {"code": "return await call_tool('read_resource', {'uri': 'skill://live-test-skill/SKILL.md'})"},
        )
        assert "Updated body v2." in str(read_md_v2.content)

        # 4. Invalid skill name raises clean ToolError on the sub-server even with mask_error_details=True
        care_sub = composition.get_sub_server("care")
        async with Client(care_sub) as sub_client:
            with pytest.raises(ToolError, match="Invalid skill name"):
                await sub_client.call_tool(
                    "skills_create",
                    {"name": "../escape", "description": "bad", "body": "bad"},
                )
        _ = cast(object, read_md_v2)
