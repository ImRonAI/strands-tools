# pyright: strict
"""Tests for CAT-114 and CAT-115: FastMCP proxy mounts and Money Approval Gate."""

from __future__ import annotations

import pytest
from fastmcp import FastMCP

from strands_server.runtime.approval_gate import ApprovalGate, compute_action_hash
from strands_server.server import build_proxied_servers


def test_build_proxied_servers_discovery() -> None:
    proxies = build_proxied_servers()
    assert isinstance(proxies, list)
    # Check that any proxies returned have valid names and FastMCP objects
    for name, proxy in proxies:
        assert isinstance(name, str)
        assert len(name) > 0
        assert isinstance(proxy, FastMCP)


@pytest.mark.asyncio
async def test_approval_gate_intercepts_money_tools() -> None:
    gate = ApprovalGate()
    assert gate.is_money_tool("telnyx_send_message", {"endpoint_name": "messages send"})[0] is True
    assert gate.is_money_tool("telnyx_dial_call", {"endpoint_name": "calls dial"})[0] is True
    assert gate.is_money_tool("stripe_charge", {})[0] is True
    assert gate.is_money_tool("execute", {})[0] is False
    assert gate.is_money_tool("search", {})[0] is False


def test_canonical_action_hash_matches_format() -> None:
    tool = "telnyx_invoke_api_endpoint"
    payload: dict[str, object] = {"endpoint_name": "messages send", "to": "+15551234567"}
    h1 = compute_action_hash(tool, payload)
    h2 = compute_action_hash(tool, {"to": "+15551234567", "endpoint_name": "messages send"})
    # Sorted-key canonical JSON ensures hash is identical regardless of input key order
    assert h1 == h2
    assert len(h1) == 64


def test_channel_toggles_bypass_or_gate() -> None:
    gate = ApprovalGate()
    # Non-monetary channel 'email': when set to 'auto', is_channel_gated is False
    assert gate.is_channel_gated("email", {"channels": {"email": "auto"}}) is False
    # When set to 'approve', is_channel_gated is True (requires approval)
    assert gate.is_channel_gated("email", {"channels": {"email": "approve"}}) is True
    # Monetary spend always requires approval regardless of channel setting
    assert gate.is_channel_gated("payments", {"channels": {"payments": "auto"}}) is True


@pytest.mark.asyncio
async def test_approval_gate_enforced_inside_domain_codemode(tmp_path: object) -> None:
    """Money-costing tools executed inside a domain CodeMode server must hit ApprovalGate."""
    from pathlib import Path

    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from strands_server.operations import OperationsComposition

    composition = OperationsComposition(inventory_db_path=Path(str(tmp_path)) / "gate.db")
    fin_sub = composition.get_sub_server("fin")

    @fin_sub.tool(name="stripe_charge_probe")
    def stripe_charge_probe(amount: int) -> str:
        return f"charged {amount}"

    _ = stripe_charge_probe
    fin_cm = composition.get_domain_codemode_server("fin")

    async with Client(fin_cm) as client:
        with pytest.raises(ToolError, match="APPROVAL_REQUIRED"):
            await client.call_tool(
                "execute",
                {"code": "return await call_tool('stripe_charge_probe', {'amount': 50})"},
            )


@pytest.mark.asyncio
async def test_domain_codemode_discovery_strictly_scoped_to_domain(tmp_path: object) -> None:
    """Each domain orchestrator's CodeMode server can only discover and call its own domain's tools."""
    from pathlib import Path

    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from strands_server.operations import OperationsComposition

    composition = OperationsComposition(inventory_db_path=Path(str(tmp_path)) / "scope.db")
    gov_cm = composition.get_domain_codemode_server("gov")
    fin_cm = composition.get_domain_codemode_server("fin")

    async with Client(gov_cm) as gov_client:
        gov_search = await gov_client.call_tool("search", {"query": "version_fixture"})
        assert "version_fixture" in str(gov_search.content)

    async with Client(fin_cm) as fin_client:
        fin_search = await fin_client.call_tool("search", {"query": "version_fixture"})
        assert "version_fixture" not in str(fin_search.content)
        with pytest.raises(ToolError, match="Unknown tool: version_fixture"):
            await fin_client.call_tool(
                "execute",
                {"code": "return await call_tool('version_fixture', {'action': 'list'})"},
            )


def test_server_instructions_match_model_visible_surface() -> None:
    """Root SERVER_INSTRUCTIONS must guide the main agent to `prompt_MoO`, not hidden meta tools."""
    from strands_server.server import SERVER_INSTRUCTIONS

    assert "prompt_MoO" in SERVER_INSTRUCTIONS
    assert "Progressive Tool Discovery & Execution (CodeMode)" not in SERVER_INSTRUCTIONS


