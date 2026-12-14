# pyright: strict
"""Comprehensive End-to-End Test Suite for Strands Decider System-1, 15-Domain MoO, & Fixture Injection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, cast

import httpx
import mcp.types as mt
import pytest

from model_under_test import model_under_test

from strands_server.operations import (
    NAMESPACE_DOMAINS,
    OperationsComposition,
    build_15_domain_operations,
)
from strands_server.orchestrator import (
    MainOrchestrator,
    OrchestratorExecutionPlan,
)
from strands_server.router import (
    DOMAIN_QUESTIONS,
    RoutingDecision,
    StrandsDeciderRouter,
)
from strands_server.router.decider_router import ACTIVATION_THRESHOLD
from strands_server.runtime.inventory import (
    ArtifactRecord,
    InventoryEngine,
)


@pytest.fixture
def temp_inventory(tmp_path: Path) -> InventoryEngine:
    db_file = tmp_path / "test_inventory.db"
    return InventoryEngine(db_file)


def _extract_text_content(res_content: list[mt.ContentBlock]) -> str:
    """Extract plain text from an MCP content block list."""
    texts: list[str] = []
    for block in res_content:
        if isinstance(block, mt.TextContent):
            texts.append(block.text)
    return "\n".join(texts)


def _parse_content_dict(res_content: list[mt.ContentBlock]) -> dict[str, Any]:
    """Parse JSON dictionary from an MCP content block list."""
    text = _extract_text_content(res_content)
    parsed: object = json.loads(text)
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}


# Orchestrators run on a real model with real tools, so every task they are given here only reads.
READ_ONLY_CARE_TASK = (
    "How many National Coverage NCD documents does CMS list for Medicare coverage? Use your tools to look it up. "
    "Read only: do not send, post, write or change anything."
)

DECIDER_TASK = (
    "Coordinate clinical prior authorization and Medicare CMS coverage for patient P-4019, "
    "search recent clinical trials for biomarker matches, check schedule in Google Calendar, "
    "and send an SMS via Telnyx."
)


@pytest.mark.asyncio
async def test_decider_router_real_decision_model() -> None:
    """One real `POST /v1/systemone` to the deployed decision model.

    Every domain is rated, and exactly the domains rated at the set level are selected.
    """
    router = StrandsDeciderRouter(timeout_seconds=120.0)
    decision = await router.route(DECIDER_TASK)

    assert isinstance(decision, RoutingDecision)
    assert sorted(decision.scores) == sorted(q.name for q in DOMAIN_QUESTIONS)
    assert all(0.0 <= score <= 1.0 for score in decision.scores.values())
    assert decision.active_namespaces == [
        q.name for q in DOMAIN_QUESTIONS if decision.scores[q.name] >= ACTIVATION_THRESHOLD
    ]
    assert "care" in decision.active_namespaces
    assert decision.codemode_tags == decision.active_namespaces


@pytest.mark.asyncio
async def test_decider_router_raises_when_the_decision_model_does_not_answer() -> None:
    router = StrandsDeciderRouter(decider_url="http://127.0.0.1:9")
    with pytest.raises(httpx.ConnectError):
        await router.route(DECIDER_TASK)


@pytest.mark.asyncio
async def test_inventory_crud_and_semver_versioning(temp_inventory: InventoryEngine) -> None:
    """Verify SQLite inventory storage, semver validation, branching, promote, and diff."""
    rec = ArtifactRecord(
        id="care_prior_auth_dag",
        name="care_prior_auth_dag",
        version="1.0.0",
        artifact_type="graph",
        target_namespace="care",
        tool_name="adjudicate_claim",
        author="agent",
        status="active",
        description="Prior authorization evaluation DAG",
        topology={"nodes": [{"id": "check_cms", "type": "agent"}], "edges": []},
    )
    saved = temp_inventory.save_artifact(rec)
    assert saved.version == "1.0.0"

    # Branch to 1.1.0
    branched = temp_inventory.branch("care_prior_auth_dag", "1.0.0", "1.1.0")
    assert branched.version == "1.1.0"
    assert branched.status == "draft"
    assert branched.parent_version == "1.0.0"

    # Modify topology of 1.1.0 and save
    raw_nodes = branched.topology.get("nodes")
    if isinstance(raw_nodes, list):
        cast(list[dict[str, str]], raw_nodes).append({"id": "ehr_parse", "type": "agent"})
    temp_inventory.save_artifact(branched)

    # Diff
    diff_res = temp_inventory.diff("care_prior_auth_dag", "1.0.0", "1.1.0")
    assert diff_res["has_changes"] is True
    assert "ehr_parse" in str(diff_res["diff"])

    # Promote 1.1.0 to active
    promoted = temp_inventory.promote("care_prior_auth_dag", "1.1.0", target_status="active")
    assert promoted.status == "active"

    # Verify latest resolution
    latest = temp_inventory.get_artifact("care_prior_auth_dag")
    assert latest is not None
    assert latest.version == "1.1.0"

    # Verify previous version was archived
    v1 = temp_inventory.get_artifact("care_prior_auth_dag", "1.0.0")
    assert v1 is not None
    assert v1.status == "archived"


@pytest.mark.asyncio
async def test_15_domain_operations_mounting_and_namespacing(tmp_path: Path) -> None:
    """Verify that OperationsComposition mounts all 14 sub-servers with explicit namespaces."""
    db_file = tmp_path / "test_ops_inventory.db"
    _operations, composition = build_15_domain_operations(inventory_db_path=db_file)

    assert set(composition.sub_servers.keys()) == set(NAMESPACE_DOMAINS)
    assert len(composition.sub_servers) == 14

    # Check that tools from devops, care, and gov exist on their sub-servers
    devops_sub = composition.get_sub_server("devops")
    assert any("shell" in t.name for t in await devops_sub.list_tools())

    gov_sub = composition.get_sub_server("gov")
    gov_tool_names = [t.name for t in await gov_sub.list_tools()]
    assert "version_fixture" in gov_tool_names
    assert "list_inventory" in gov_tool_names

    care_sub = composition.get_sub_server("care")
    care_tool_names = [t.name for t in await care_sub.list_tools()]
    assert "inject_as_fixture" in care_tool_names


@pytest.mark.asyncio
async def test_meta_inject_as_fixture_lifecycle(tmp_path: Path) -> None:
    """Verify that a successful graph can be injected into the server and become a live fixture tool."""
    db_file = tmp_path / "fixture_lifecycle.db"
    _operations, composition = build_15_domain_operations(
        inventory_db_path=db_file,
        model_factory=model_under_test,
    )

    care_sub = composition.get_sub_server("care")
    inject_tool = await care_sub.get_tool("inject_as_fixture")
    assert inject_tool is not None

    # A formation in the `strands_graph_tool.formation.Formation` shape: two agents in a row. A fixture's nodes
    # get their domain's own CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`) and nothing else.
    topology_payload: dict[str, Any] = {
        "nodes": [
            {
                "id": "adder",
                "instructions": "Use your execute tool to run Python code that returns 4217 + 1893. State the result.",
                "tools": ["execute"],
            },
            {
                "id": "notifier",
                "instructions": "Write one sentence that reports the number you were given.",
                "tools": [],
            },
        ],
        "edges": [{"from": "adder", "to": "notifier"}],
    }

    # Call inject_as_fixture directly on domain sub-server
    res = await care_sub.call_tool(
        "inject_as_fixture",
        {
            "artifact_id": "care_adjudication_flow",
            "tool_name": "adjudicate_prior_auth",
            "version": "1.0.0",
            "description": "Auto-adjudicate patient prior authorization requests",
            "topology": topology_payload,
        },
    )

    assert not res.is_error
    result_data = _parse_content_dict(res.content)
    assert result_data.get("status") == "success"

    # Verify tool is now mounted live on the 'care' sub-server
    fixture_tool = await care_sub.get_tool("adjudicate_prior_auth")
    assert fixture_tool is not None
    assert fixture_tool.name == "adjudicate_prior_auth"

    # Call the newly mounted fixture tool. The formation runs on the real model as a native Strands Graph.
    tool_res = await care_sub.call_tool("adjudicate_prior_auth", {"task": "Add the two credit balances."})
    assert not tool_res.is_error
    call_out = _parse_content_dict(tool_res.content)
    assert call_out.get("status") == "success"
    assert call_out.get("fixture_id") == "care_adjudication_flow"
    output = str(call_out.get("output", ""))
    assert "Formation status: completed" in output
    assert "Execution order: adder -> notifier" in output
    assert "6110" in output.replace(",", "")

    # Verify it persisted in inventory
    persisted = composition.inventory.get_artifact("care_adjudication_flow")
    assert persisted is not None
    assert persisted.target_namespace == "care"
    assert persisted.tool_name == "adjudicate_prior_auth"
    assert persisted.version == "1.0.0"


@pytest.mark.asyncio
async def test_main_orchestrator_care_coordination_e2e(tmp_path: Path) -> None:
    """The real decision model selects the orchestrators, and each selected orchestrator runs over A2A."""
    db_file = tmp_path / "moo_orchestrator.db"
    _operations, composition = build_15_domain_operations(
        inventory_db_path=db_file,
        model_factory=model_under_test,
    )
    router = StrandsDeciderRouter(timeout_seconds=120.0)
    orchestrator = MainOrchestrator(router=router, composition=composition)

    plan = await orchestrator.route_and_plan(READ_ONLY_CARE_TASK)

    assert isinstance(plan, OrchestratorExecutionPlan)
    # Which orchestrators run is the decision model's call, so the test follows its answer.
    assert plan.scoped_namespaces == plan.decision.active_namespaces
    assert plan.dispatched_orchestrators

    # Execute plan: every selected orchestrator ran and reported its own A2A task state.
    execution = await orchestrator.execute_plan(plan)
    assert execution["dispatched_namespaces"] == plan.dispatched_orchestrators
    raw_outputs: object = execution.get("orchestrator_outputs", {})
    assert isinstance(raw_outputs, Mapping)
    outputs_map = cast(dict[str, Any], raw_outputs)
    for namespace in plan.dispatched_orchestrators:
        assert outputs_map[namespace]["status"] == "completed", outputs_map[namespace]


@pytest.mark.asyncio
async def test_domain_orchestrator_pillars_and_asset_coverage(temp_inventory: InventoryEngine) -> None:
    """Verify Universal Domain Orchestrator 5-pillar lifecycle and complete asset allocation coverage."""
    from strands_server.catalog_loader import load_all_strands_tools
    from strands_server.domain_registry import (
        DOMAINS,
        DOMAIN_SKILLS,
        DOMAIN_TOOLS,
        UNIVERSAL_ORCHESTRATOR_TOOLS,
        get_domain_skills,
        get_domain_tools,
    )
    from strands_server.orchestrator.domain_orchestrator import (
        DomainAgentSpec,
        DomainOrchestrator,
    )

    # 1. Check all 14 domains are defined
    assert len(DOMAINS) == 14
    assert len(DOMAIN_SKILLS) == 14

    # 2. Check universal tools and skills are present across domains
    for d in DOMAINS:
        d_tools = get_domain_tools(d)
        for u in UNIVERSAL_ORCHESTRATOR_TOOLS:
            assert u in d_tools
        assert len(get_domain_skills(d)) > 0

    # 3. Check 100% of tools from catalog_loader are mapped in DOMAIN_TOOLS
    all_tools = load_all_strands_tools()
    unassigned_tools = [t.name for t in all_tools if not any(t.name in DOMAIN_TOOLS[d] for d in DOMAINS)]
    assert len(unassigned_tools) == 0, f"Unassigned tools found: {unassigned_tools}"

    # 4. Instantiate Care Domain Orchestrator and verify 5 pillars
    care_composition = OperationsComposition(
        inventory_db_path=temp_inventory.db_path,
        load_mcp_proxies=True,
        model_factory=model_under_test,
    )
    care_orch = DomainOrchestrator(domain="care", composition=care_composition)
    assert len(care_orch.assigned_skills) > 0
    assert len(care_orch.assigned_tools) > 0

    # Pillar 2 & 4: Spawn domain agent and verify storage persistence
    agent_record = care_orch.spawn_domain_agent(
        DomainAgentSpec(
            name="OncologyPriorAuth",
            description="Evaluates oncology drug coverage rules",
            system_prompt="Verify clinical criteria for Medicare Part B/D oncology regimens.",
        )
    )
    assert agent_record.id.startswith("care_")
    assert agent_record.target_namespace == "care"

    # Query domain storage
    stored_agents = care_orch.list_agents()
    assert any(a.name == "OncologyPriorAuth" for a in stored_agents)

    # Pillar 1: the care domain's CMS Coverage MCP server (`src/mcp/cms-coverage-mcp-server`),
    # found and called through the domain's own meta tools. This is a real call to the CMS API.
    cms_tool = "cms_coverage_mcp_server_getReportsNationalCoverageNcd"
    found = await care_orch.search_tools("national coverage determination NCD report", limit=5)
    assert cms_tool in found
    ncd_report = str(await care_orch.execute_codemode(f"return await call_tool('{cms_tool}', {{}})"))
    assert "'message': 'OK'" in ncd_report
    assert "'document_type': 'NCD'" in ncd_report

    # Pillar 5: the orchestrator is a native `create_harness()` agent behind a native `A2AServer`.
    # Its agent card lists what it can do: its own domain's meta tools and `subagent` for its team.
    care_a2a_server = care_orch.to_a2a_server(http_url="http://care.a2a.local")
    assert care_a2a_server.public_agent_card.name == "care_orchestrator"
    care_card_skills = {s.name for s in care_a2a_server.public_agent_card.skills}
    for meta_tool in ("care_get_tags", "care_search", "care_get_schema", "care_execute", "subagent"):
        assert meta_tool in care_card_skills, f"Missing {meta_tool} in care_orchestrator A2A skills"

    orch_probe = care_orch.build_orchestrator_agent()
    try:
        subagent_tool_obj = orch_probe.tool_registry.registry["subagent"]
        assert type(subagent_tool_obj).__module__ == "strands_harness.tools.subagent"
        subagent_spec_obj: object = subagent_tool_obj.tool_spec
        assert isinstance(subagent_spec_obj, Mapping)
        input_schema_obj = cast(Mapping[str, object], subagent_spec_obj).get("inputSchema")
        assert isinstance(input_schema_obj, Mapping)
        json_schema_obj = cast(Mapping[str, object], input_schema_obj).get("json")
        assert isinstance(json_schema_obj, Mapping)
        subagent_props_obj = cast(Mapping[str, object], json_schema_obj).get("properties")
        assert isinstance(subagent_props_obj, Mapping)
        subagent_prop_keys = {str(k) for k in cast(Mapping[str, object], subagent_props_obj)}
        assert "model" not in subagent_prop_keys
    finally:
        orch_probe.cleanup()

    # A real run on the real model. The orchestrator finds and runs the CMS tool itself.
    result = await care_orch.execute_task(READ_ONLY_CARE_TASK)
    assert result.status == "COMPLETED"
    assert result.domain == "care"
    assert result.result_summary


@pytest.mark.asyncio
async def test_domain_codemode_discovery_and_execution(tmp_path: Path) -> None:
    """Verify per-domain FastMCP CodeMode discovery (`get_tags`, `search`, `get_schema`, `execute`)."""
    from strands_server.orchestrator.domain_orchestrator import DomainOrchestrator

    db_file = tmp_path / "domain_cm.db"
    _operations, composition = build_15_domain_operations(inventory_db_path=db_file)
    care_orch = DomainOrchestrator(domain="care", composition=composition)

    # 1. Discover tags on care domain CodeMode server
    tags_text = await care_orch.discover_tags()
    assert "care" in tags_text
    assert "skills" in tags_text

    # 2. Search tools in care domain
    search_text = await care_orch.search_tools("inventory", tags=["care"])
    assert "list_domain_inventory" in search_text

    # 3. Get schema for domain tool
    schema_text = await care_orch.get_tool_schemas(["list_domain_inventory"], detail="detailed")
    assert "list_domain_inventory" in schema_text

    # 4. Execute Python code in domain CodeMode sandbox
    code = "return await call_tool('list_domain_inventory', {'status': 'active'})"
    exec_out = await care_orch.execute_codemode(code)
    assert "care" in str(exec_out)


@pytest.mark.asyncio
async def test_domain_skill_provider_resources_and_pattern3_use_skill(tmp_path: Path) -> None:
    """Verify per-domain FastMCP SkillProvider (`skill://`) resources and Pattern #3 `use_skill` sub-agent."""
    from strands_server.orchestrator.domain_orchestrator import DomainOrchestrator

    db_file = tmp_path / "domain_skills.db"
    _operations, composition = build_15_domain_operations(
        inventory_db_path=db_file,
        model_factory=model_under_test,
    )
    care_orch = DomainOrchestrator(domain="care", composition=composition)

    # 1. Read skill://strands-server-navigation/SKILL.md directly from the care domain sub-server
    skill_md = await care_orch.read_skill_resource("strands-server-navigation", "SKILL.md")
    assert "prompt_moo" in skill_md.lower()

    # 2. Execute Pattern #3 isolated `use_skill` sub-agent on `strands-server-navigation`, on the real model
    skill_res = await care_orch.execute_skill(
        skill_name="strands-server-navigation",
        request="Using only the skill's instructions, summarize in two sentences how a domain orchestrator uses CodeMode. Read only.",
    )
    assert skill_res["status"] == "EXECUTED"
    assert skill_res["domain"] == "care"
    effective_tools = skill_res.get("subagent_effective_tools", [])
    assert "query_skill_references" in effective_tools
    assert "run_skill_script" in effective_tools
    for meta_name in ("get_tags", "search", "get_schema", "execute"):
        assert meta_name in effective_tools
    assert str(skill_res["result"]).strip()


@pytest.mark.asyncio
async def test_domain_formation_graph_and_native_strands_a2a(tmp_path: Path) -> None:
    """A domain formation runs as a native Strands Graph, and the orchestrator answers over native A2A."""
    from strands_graph_tool import Formation
    from strands_server.orchestrator.domain_orchestrator import DomainOrchestrator

    db_file = tmp_path / "domain_a2a.db"
    _operations, composition = build_15_domain_operations(
        inventory_db_path=db_file,
        model_factory=model_under_test,
    )
    care_orch = DomainOrchestrator(domain="care", composition=composition)

    # 1. Save and run a two-node formation in the care domain
    formation = Formation.model_validate(
        {
            "nodes": [
                {
                    "id": "triage",
                    "instructions": "Classify the request as URGENT or ROUTINE. Answer with one word.",
                    "tools": [],
                },
                {
                    "id": "coverage_check",
                    "instructions": "State in one sentence how the request was classified.",
                    "tools": [],
                },
            ],
            "edges": [{"from": "triage", "to": "coverage_check"}],
        }
    )
    saved_formation = care_orch.build_domain_formation("ClinicalReviewPipeline", formation)
    assert saved_formation.target_namespace == "care"
    assert saved_formation.topology["edges"] == [{"from": "triage", "to": "coverage_check"}]

    outcome = await care_orch.execute_domain_formation(
        formation,
        task="A patient asks whether a routine annual wellness visit is covered.",
    )
    assert outcome["status"] == "success"
    summary = str(outcome["content"][0]["text"])
    assert "Formation status: completed" in summary
    assert "Execution order: triage -> coverage_check" in summary

    # 2. Native Strands A2AServer + A2AAgent (`get_agent_card`, `invoke_async`)
    from a2a.client import ClientConfig

    care_server = care_orch.to_a2a_server(http_url="http://care.a2a.local")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=care_server.to_starlette_app()),
        base_url="http://care.a2a.local",
        timeout=httpx.Timeout(300.0),
    ) as care_http:
        care_a2a = care_orch.to_a2a_agent(
            endpoint="http://care.a2a.local",
            client_config=ClientConfig(httpx_client=care_http),
        )

        care_card = await care_a2a.get_agent_card()
        assert care_card.name == "care_orchestrator"
        assert any(s.name == "care_execute" for s in care_card.skills)

        # A real, read-only request over A2A. The task state is what the orchestrator itself reported.
        direct_res = await care_a2a.invoke_async(READ_ONLY_CARE_TASK)
        assert direct_res.state.get("a2a_task_state") == "completed"
