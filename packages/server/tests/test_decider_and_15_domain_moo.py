# pyright: strict
"""Comprehensive End-to-End Test Suite for Strands Decider System-1, 15-Domain MoO, & Fixture Injection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, cast

import httpx
import mcp.types as mt
import pytest

from strands_server.operations import (
    NAMESPACE_DOMAINS,
    build_15_domain_operations,
)
from strands_server.orchestrator import (
    MainOrchestrator,
    OrchestratorExecutionPlan,
)
from strands_server.router import (
    ALL_QUESTIONS,
    RoutingDecision,
    StrandsDeciderRouter,
)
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


@pytest.mark.asyncio
async def test_decider_router_native_heuristic_routing() -> None:
    """Verify that StrandsDeciderRouter accurately classifies single-pass domain requests."""
    router = StrandsDeciderRouter(decider_url="http://127.0.0.1:9999")  # Unreachable port triggers native engine

    task = (
        "Coordinate clinical prior authorization and Medicare CMS coverage for patient P-4019, "
        "search recent clinical trials for biomarker matches, check schedule in Google Calendar, "
        "and send an SMS via Telnyx."
    )
    decision = await router.route(task)

    assert isinstance(decision, RoutingDecision)
    assert "care" in decision.active_namespaces
    assert "bio" in decision.active_namespaces
    assert "work" in decision.active_namespaces
    assert "omni" in decision.active_namespaces
    assert decision.scores["care"] >= 0.50
    assert decision.scores["omni"] >= 0.50
    assert len(decision.codemode_tags) == len(decision.active_namespaces)


@pytest.mark.asyncio
async def test_decider_router_mock_http_response() -> None:
    """Verify that StrandsDeciderRouter consumes upstream HTTP response cleanly."""
    def handler(request: httpx.Request) -> httpx.Response:
        data_raw: object = json.loads(request.content.decode("utf-8"))
        assert isinstance(data_raw, Mapping)
        data = cast(dict[str, Any], data_raw)
        assert "state" in data
        assert len(cast(list[object], data["questions"])) == len(ALL_QUESTIONS)
        answers: dict[str, Any] = {
            "meta": 0.10,
            "gov": 0.05,
            "devops": 0.95,
            "sec": 0.85,
            "device": 0.05,
            "research": 0.20,
            "bio": 0.05,
            "care": 0.05,
            "work": 0.10,
            "art": 0.05,
            "fin": 0.05,
            "omni": 0.05,
            "data": 0.10,
            "store": 0.05,
            "mem": 0.10,
            "devops_build_ownership": 0.95,
            "orchestration_mode": "devops_led_build",
            "complexity_tier": "complex",
        }
        return httpx.Response(200, json={"answers": answers, "source": "upstream_mock"})

    mock_transport = httpx.MockTransport(handler)
    router = StrandsDeciderRouter(decider_url="http://mock-decider:8000")

    async with httpx.AsyncClient(transport=mock_transport) as client:
        payload = {"state": "Audit firewall rules and write exploit patch script", "questions": [q.model_dump() for q in ALL_QUESTIONS]}
        resp = await client.post("http://mock-decider:8000/v1/systemone", json=payload)
        resp_data: dict[str, Any] = resp.json()
        decision = router.build_decision(cast(dict[str, Any], resp_data["answers"]))

    assert "devops" in decision.active_namespaces
    assert "sec" in decision.active_namespaces
    assert "care" not in decision.active_namespaces
    assert decision.devops_build_ownership is True
    assert decision.orchestration_mode == "devops_led_build"
    assert decision.complexity_tier == "complex"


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
    _operations, composition = build_15_domain_operations(inventory_db_path=db_file)

    care_sub = composition.get_sub_server("care")
    inject_tool = await care_sub.get_tool("inject_as_fixture")
    assert inject_tool is not None

    topology_payload: dict[str, Any] = {
        "nodes": [
            {"id": "cms_worker", "type": "agent"},
            {"id": "notifier", "type": "agent"},
        ],
        "edges": [["cms_worker", "notifier"]],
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

    # Call the newly mounted fixture tool
    tool_res = await care_sub.call_tool("adjudicate_prior_auth", {"task": "Patient P-991 prior auth"})
    assert not tool_res.is_error
    call_out = _parse_content_dict(tool_res.content)
    assert call_out.get("status") == "success"
    assert call_out.get("fixture_id") == "care_adjudication_flow"
    assert "Executed fixture" in str(call_out.get("output", ""))

    # Verify it persisted in inventory
    persisted = composition.inventory.get_artifact("care_adjudication_flow")
    assert persisted is not None
    assert persisted.target_namespace == "care"
    assert persisted.tool_name == "adjudicate_prior_auth"
    assert persisted.version == "1.0.0"


@pytest.mark.asyncio
async def test_main_orchestrator_care_coordination_e2e(tmp_path: Path) -> None:
    """Verify that MainOrchestrator routes, plans, scopes CodeMode, and coordinates the Care Coordination workflow."""
    db_file = tmp_path / "moo_orchestrator.db"
    operations, composition = build_15_domain_operations(inventory_db_path=db_file)
    router = StrandsDeciderRouter(decider_url="http://127.0.0.1:9999")  # Native heuristic fallback
    orchestrator = MainOrchestrator(router=router, composition=composition)

    task = (
        "Coordinate clinical care for patient P-4019: verify Medicare CMS coverage for prior authorization, "
        "query clinical trials for biomarker matches, check schedule in Google Calendar, "
        "and send confirmation SMS via Telnyx."
    )

    plan = await orchestrator.route_and_plan(task)

    assert isinstance(plan, OrchestratorExecutionPlan)
    assert "care" in plan.scoped_namespaces
    assert "bio" in plan.scoped_namespaces
    assert "work" in plan.scoped_namespaces
    assert "omni" in plan.scoped_namespaces

    assert plan.codemode_script is not None
    assert "care_search_cms" in plan.codemode_script
    assert "bio_search_clinical_trials" in plan.codemode_script
    assert "work_file_read" in plan.codemode_script
    assert "omni_telnyx_send_sms" in plan.codemode_script

    # Execute plan
    execution = await orchestrator.execute_plan(plan, operations=operations)
    assert execution["dispatched_namespaces"] == plan.dispatched_orchestrators
    raw_outputs: object = execution.get("orchestrator_outputs", {})
    assert isinstance(raw_outputs, Mapping)
    outputs_map = cast(dict[str, Any], raw_outputs)
    assert "care" in outputs_map
    assert "omni" in outputs_map
    assert outputs_map["care"]["status"] == "completed"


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
    care_orch = DomainOrchestrator(domain="care", inventory=temp_inventory)
    assert len(care_orch.assigned_skills) > 0
    assert len(care_orch.assigned_tools) > 0

    # Pillar 2 & 4: Spawn domain agent and verify storage persistence
    agent_record = care_orch.spawn_domain_agent(
        DomainAgentSpec(
            name="OncologyPriorAuth",
            description="Evaluates oncology drug coverage rules",
            system_prompt="Verify clinical criteria for Medicare Part B/D oncology regimens.",
            assigned_tools=["care_search_cms", "use_skill"],
            assigned_skills=["cms-coverage-basics"],
        )
    )
    assert agent_record.id.startswith("care_")
    assert agent_record.target_namespace == "care"

    # Query domain storage
    stored_agents = care_orch.list_agents()
    assert any(a.name == "OncologyPriorAuth" for a in stored_agents)

    # Pillar 3: Execute curated domain skill
    skill_res = await care_orch.execute_skill(
        skill_name="cms-coverage-basics",
        request="Check LCD criteria for Pembrolizumab",
    )
    assert skill_res["status"] == "EXECUTED"
    assert skill_res["domain"] == "care"

    # Pillar 5: Native Strands A2AServer & A2AAgent + Domain Tools (Google, Slack, Telegram, etc.)
    omni_orch = DomainOrchestrator(domain="omni", inventory=temp_inventory)
    work_orch = DomainOrchestrator(domain="work", inventory=temp_inventory)
    omni_a2a_server = omni_orch.to_a2a_server(http_url="http://omni.a2a.local")
    work_a2a_server = work_orch.to_a2a_server(http_url="http://work.a2a.local")
    assert omni_a2a_server.public_agent_card.name == "omni_orchestrator"
    assert work_a2a_server.public_agent_card.name == "work_orchestrator"
    omni_card_skills = {s.name for s in omni_a2a_server.public_agent_card.skills}
    work_card_skills = {s.name for s in work_a2a_server.public_agent_card.skills}
    for required_tool in (
        "use_google",
        "google_auth",
        "gmail_send",
        "gmail_reply",
        "slack",
        "slack_send_message",
        "telegram",
        "telegram_listener",
        "discord",
        "twilio_tool",
        "create_harness",
        "use_skill",
        "use_agent",
        "swarm",
        "graph",
        "workflow",
        "utcp",
        "a2a_send_message",
    ):
        assert required_tool in omni_card_skills, f"Missing {required_tool} in omni_orchestrator A2A skills"
        assert required_tool in work_card_skills, f"Missing {required_tool} in work_orchestrator A2A skills"

    care_a2a_server = care_orch.to_a2a_server(http_url="http://care.a2a.local")
    care_card_skills = {s.name for s in care_a2a_server.public_agent_card.skills}
    for google_tool in ("use_google", "google_auth", "gmail_send", "gmail_reply"):
        assert google_tool in care_card_skills, f"Missing {google_tool} in care_orchestrator A2A skills"

    # Execute domain task with memory lookup
    result = await care_orch.execute_task("Evaluate oncology coverage for patient P-4019")
    assert result.status == "COMPLETED"
    assert result.domain == "care"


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
    _operations, composition = build_15_domain_operations(inventory_db_path=db_file)
    care_orch = DomainOrchestrator(domain="care", composition=composition)

    # 1. Read skill://dbsnp-database/SKILL.md directly from the care domain sub-server
    skill_md = await care_orch.read_skill_resource("dbsnp-database", "SKILL.md")
    assert "dbsnp" in skill_md.lower()

    # 2. Execute Pattern #3 isolated `use_skill` sub-agent on `dbsnp-database`
    skill_res = await care_orch.execute_skill(
        skill_name="dbsnp-database",
        request="Look up clinical variant rs7412 in APOE",
        model="stub",
    )
    assert skill_res["status"] == "EXECUTED"
    assert skill_res["domain"] == "care"
    effective_tools = skill_res.get("subagent_effective_tools", [])
    assert "query_skill_references" in effective_tools
    assert "run_skill_script" in effective_tools
    assert "[stub]" in str(skill_res["result"])


@pytest.mark.asyncio
async def test_domain_formation_graph_and_native_strands_a2a(tmp_path: Path) -> None:
    """Verify native Strands GraphBuilder formation execution and native A2AServer <-> A2AAgent handoffs."""
    from strands_server.orchestrator.domain_orchestrator import (
        DomainFormationSpec,
        DomainOrchestrator,
        FormationNode,
    )

    db_file = tmp_path / "domain_a2a.db"
    _operations, composition = build_15_domain_operations(inventory_db_path=db_file)
    care_orch = DomainOrchestrator(domain="care", composition=composition)
    omni_orch = DomainOrchestrator(domain="omni", composition=composition)
    care_orch.peer_orchestrators["omni"] = omni_orch

    # 1. Build and execute a multi-node Strands Graph formation in the care domain
    formation_spec = DomainFormationSpec(
        name="ClinicalReviewPipeline",
        topology="pipeline",
        nodes=[
            FormationNode(
                node_id="triage",
                agent_name="TriageAgent",
                task_prompt="Assess clinical urgency.",
                dependencies=[],
            ),
            FormationNode(
                node_id="coverage_check",
                agent_name="CoverageAgent",
                task_prompt="Verify Medicare coverage criteria.",
                dependencies=["triage"],
            ),
        ],
    )
    saved_formation = care_orch.build_domain_formation(formation_spec)
    assert saved_formation.target_namespace == "care"

    formation_exec = await care_orch.execute_domain_formation(
        formation_spec,
        task="Evaluate patient P-4019 oncology regimen",
    )
    assert "COMPLETED" in formation_exec["status"]
    assert formation_exec["completed_nodes"] == 2
    assert "triage" in formation_exec["results"]
    assert "coverage_check" in formation_exec["results"]

    # 2. Native Strands A2AServer + A2AAgent (`get_agent_card`, `invoke_async`) & GraphBuilder with A2AAgent nodes
    from a2a.client import ClientConfig
    from strands.multiagent.graph import GraphBuilder

    care_server = care_orch.to_a2a_server(http_url="http://care.a2a.local")
    omni_server = omni_orch.to_a2a_server(http_url="http://omni.a2a.local")

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=care_server.to_starlette_app()),
            base_url="http://care.a2a.local",
        ) as care_http,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=omni_server.to_starlette_app()),
            base_url="http://omni.a2a.local",
        ) as omni_http,
    ):
        care_a2a = care_orch.to_a2a_agent(
            endpoint="http://care.a2a.local",
            client_config=ClientConfig(httpx_client=care_http),
        )
        omni_a2a = omni_orch.to_a2a_agent(
            endpoint="http://omni.a2a.local",
            client_config=ClientConfig(httpx_client=omni_http),
        )

        # Fetch AgentCard directly via A2AAgent.get_agent_card()
        omni_card = await omni_a2a.get_agent_card()
        assert omni_card.name == "omni_orchestrator"
        assert any(s.name == "graph" for s in omni_card.skills)
        assert any(s.name == "a2a_send_message" for s in omni_card.skills)

        # Invoke remote A2A agent directly via A2AAgent.invoke_async() -> returns Strands AgentResult
        direct_res = await omni_a2a.invoke_async("Dispatch SMS confirmation for patient P-4019")
        assert "[omni_orchestrator]" in str(direct_res)

        # Build distributed multi-domain GraphBuilder with A2AAgent nodes per Strands docs
        builder = GraphBuilder()
        builder.set_max_node_executions(16)
        builder.set_execution_timeout(120.0)
        builder.add_node(care_a2a, "care")
        builder.add_node(omni_a2a, "omni")
        builder.add_edge("care", "omni")
        builder.set_entry_point("care")
        distributed_graph = builder.build()

        dist_result = await distributed_graph.invoke_async("Complete prior auth and notify patient P-4019")
        assert "COMPLETED" in str(dist_result.status)
        assert dist_result.completed_nodes == 2
        assert "[care_orchestrator]" in str(dist_result.results["care"].result)
        assert "[omni_orchestrator]" in str(dist_result.results["omni"].result)

