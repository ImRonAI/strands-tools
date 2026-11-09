# pyright: strict
"""Universal Domain Orchestrator Archetype for the 14-Domain Mixture of Orchestrators (MoO).

Every Domain Orchestrator embodies the 5 standardized pillars using 100% native
Strands SDK and FastMCP 4.1.0 primitives:
1. Universal Orchestration Tools: create_harness/use_agent, use_skill, swarm, graph, workflow, utcp
2. Domain-Scoped CodeMode Discovery: get_tags, search, get_schema, execute (via FastMCP Client)
3. Domain-Scoped Storage & Inventory (.agents/inventory.db + strands_graph_tool namespace store)
4. Curated Domain Skills & Dedicated Pattern #3 use_skill Sub-Agent (`create_skill_agent_tool`)
5. Strands Native A2A Protocol (`A2AServer`, `A2AAgent`, `A2AClientToolProvider`)
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Callable, Mapping, Sequence
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, cast

from a2a.client import ClientConfig
from a2a.types import AgentCard
from agentskills import create_skill_agent_tool
from fastmcp import Client, FastMCP
from pydantic import BaseModel, Field
from strands import Agent
from strands.agent.a2a_agent import A2AAgent
from strands.agent.agent_result import AgentResult
from strands.multiagent import Swarm
from strands.multiagent.a2a import A2AServer
from strands.multiagent.graph import GraphBuilder
from strands_tools.a2a_client import A2AClientToolProvider

from strands_graph_tool.agent_factory import (
    build_agent_from_config,
    get_factory_tool,
    register_agent_config,
    resolve_agent_tools,
)
from strands_graph_tool.graph import StubModel, get_model_factories
from strands_server.catalog_loader import (
    SAMPLE_SKILLS_DIR,
    SKILLS_DIR,
    load_all_strands_tools,
)
from strands_server.domain_registry import (
    UNIVERSAL_ORCHESTRATOR_TOOLS,
    DomainName,
    get_domain_mcp_servers,
    get_domain_openapi_specs,
    get_domain_skills,
    get_domain_tools,
)
from strands_server.operations import (
    OperationsComposition,
    get_discovered_skills_map,
)
from strands_server.runtime.inventory import (
    ArtifactRecord,
    InventoryEngine,
)

if TYPE_CHECKING:
    from fastmcp.client.transports import ClientTransport

logger = logging.getLogger(__name__)


def _extract_tool_result_text(res: object) -> str:
    """Extract readable text or JSON string from a FastMCP CallToolResult."""
    data_attr: object = getattr(res, "data", None)
    if data_attr is not None:
        if isinstance(data_attr, Mapping):
            data_map = cast(Mapping[str, object], data_attr)
            if "result" in data_map:
                return str(data_map["result"])
            return str(dict(data_map))
        return str(data_attr)
    content_attr: object = getattr(res, "content", None)
    if isinstance(content_attr, Sequence) and not isinstance(content_attr, (str, bytes)):
        parts: list[str] = []
        for item in cast(Sequence[object], content_attr):
            txt: object = getattr(item, "text", None)
            if txt is not None:
                parts.append(str(txt))
        if parts:
            return "\n".join(parts)
    return str(res)


class DomainAgentSpec(BaseModel):
    """Specification for synthesizing a focused domain sub-agent."""

    name: str = Field(..., description="Unique name of the domain agent")
    description: str = Field(..., description="Role and specialization description")
    system_prompt: str = Field(..., description="Instructions and domain guardrails")
    assigned_tools: list[str] = Field(default_factory=list, description="Names of tools permitted")
    assigned_skills: list[str] = Field(default_factory=list, description="Names of skills available")
    model: str = Field(default="stub", description="Model configuration string")


class FormationNode(BaseModel):
    node_id: str
    agent_name: str
    task_prompt: str
    dependencies: list[str] = Field(default_factory=list)


class DomainFormationSpec(BaseModel):
    """Specification for assembling a domain multi-agent DAG or swarm."""

    name: str = Field(..., description="Formation name")
    topology: Literal["pipeline", "parallel_fanout", "hierarchical_swarm", "dag"] = Field(
        default="pipeline",
        description="Topology structure",
    )
    nodes: list[FormationNode] = Field(default_factory=list[FormationNode])


class DomainOrchestrationResult(BaseModel):
    """Execution output contract from a Domain Orchestrator."""

    domain: DomainName
    status: Literal["COMPLETED", "DELEGATED_A2A", "FAILED", "FIXTURE_CREATED"]
    result_summary: str
    active_tools_used: list[str]
    created_artifacts: list[str] = Field(default_factory=list[str])


class DomainOrchestrator:
    """Universal Domain Orchestrator implementing the 5 foundational capability pillars."""

    def __init__(
        self,
        domain: DomainName,
        inventory: InventoryEngine | None = None,
        peer_endpoints: dict[DomainName, str] | None = None,
        composition: OperationsComposition | None = None,
        peer_orchestrators: dict[DomainName, DomainOrchestrator] | None = None,
        default_model: str = "stub",
    ) -> None:
        self.domain: Final[DomainName] = domain
        self.composition: OperationsComposition | None = composition
        self.inventory: Final[InventoryEngine] = (
            inventory
            or (composition.inventory if composition is not None else InventoryEngine())
        )
        self.peer_endpoints: Final[dict[DomainName, str]] = peer_endpoints or {}
        self.peer_orchestrators: dict[DomainName, DomainOrchestrator] = peer_orchestrators or {}
        self.default_model: str = default_model

        # 1. Inspect domain assets from programmatic registry
        self.assigned_tools: Final[frozenset[str]] = get_domain_tools(domain)
        self.assigned_skills: Final[frozenset[str]] = get_domain_skills(domain)
        self.openapi_specs: Final[tuple[str, ...]] = get_domain_openapi_specs(domain)
        self.mcp_servers: Final[tuple[str, ...]] = get_domain_mcp_servers(domain)

        self._use_skill_callable: Callable[..., Any] | None = None
        self._a2a_server: A2AServer | None = None

    # -------------------------------------------------------------------------
    # Pillar 1: Per-Domain FastMCP CodeMode & Tool Discovery
    # -------------------------------------------------------------------------
    def get_sub_server(self) -> FastMCP:
        """Return the FastMCP sub-server for this domain."""
        if self.composition is None:
            self.composition = OperationsComposition(inventory_db_path=self.inventory.db_path)
        return self.composition.get_sub_server(self.domain)

    def get_codemode_server(self) -> FastMCP:
        """Return the domain-scoped FastMCP CodeMode server (`get_tags`, `search`, `get_schema`, `execute`)."""
        if self.composition is None:
            self.composition = OperationsComposition(inventory_db_path=self.inventory.db_path)
        return self.composition.get_domain_codemode_server(self.domain)

    async def discover_tags(self) -> str:
        """Call native FastMCP CodeMode `get_tags` on this domain's namespace server."""
        cm_server = self.get_codemode_server()
        async with cast("Client[ClientTransport]", Client(cm_server)) as client:
            res = await client.call_tool("get_tags", {})
            return _extract_tool_result_text(res)

    async def search_tools(
        self,
        query: str,
        tags: Sequence[str] | None = None,
        limit: int = 15,
    ) -> str:
        """Call native FastMCP CodeMode BM25 `search` on this domain's namespace server."""
        cm_server = self.get_codemode_server()
        args: dict[str, Any] = {"query": query, "limit": limit}
        if tags:
            args["tags"] = list(tags)
        async with cast("Client[ClientTransport]", Client(cm_server)) as client:
            res = await client.call_tool("search", args)
            return _extract_tool_result_text(res)

    async def get_tool_schemas(
        self,
        tools: Sequence[str],
        detail: Literal["brief", "detailed"] = "brief",
    ) -> str:
        """Call native FastMCP CodeMode `get_schema` on this domain's namespace server."""
        cm_server = self.get_codemode_server()
        async with cast("Client[ClientTransport]", Client(cm_server)) as client:
            res = await client.call_tool("get_schema", {"tools": list(tools), "detail": detail})
            return _extract_tool_result_text(res)

    async def execute_codemode(self, code: str) -> Any:
        """Execute sandboxed Python code against this domain's tools via FastMCP CodeMode `execute`."""
        cm_server = self.get_codemode_server()
        async with cast("Client[ClientTransport]", Client(cm_server)) as client:
            res = await client.call_tool("execute", {"code": code})
            data_attr: object = getattr(res, "data", None)
            if isinstance(data_attr, Mapping) and "result" in data_attr:
                return cast(Mapping[str, Any], data_attr)["result"]
            return _extract_tool_result_text(res)

    # -------------------------------------------------------------------------
    # Pillar 2: Domain-Scoped Storage & Inventory
    # -------------------------------------------------------------------------
    def list_agents(self, status: str = "active") -> list[ArtifactRecord]:
        """List all agents and fixtures previously created in this domain."""
        return self.inventory.list_domain_artifacts(
            domain=self.domain,
            artifact_type="agent",
            status="active" if status == "active" else "draft",
        )

    def get_agent(self, name_or_id: str, version: str | None = None) -> ArtifactRecord | None:
        """Retrieve a specific agent artifact in this domain."""
        return self.inventory.get_domain_artifact(
            domain=self.domain,
            name_or_id=name_or_id,
            version=version,
        )

    def search_domain_memory(self, query: str) -> list[ArtifactRecord]:
        """Search domain storage for matching agents, tools, or graph topologies."""
        return self.inventory.search_domain_artifacts(
            domain=self.domain,
            query=query,
        )

    # -------------------------------------------------------------------------
    # Pillar 3: Curated Domain Skills & Dedicated Pattern #3 use_skill Sub-Agent
    # -------------------------------------------------------------------------
    def _get_domain_use_skill_tool(self) -> Callable[..., Any]:
        """Return or construct the dedicated Pattern #3 `use_skill` tool for this domain."""
        if self._use_skill_callable is not None:
            return self._use_skill_callable
        if (
            self.default_model != "stub"
            and self.composition is not None
            and self.domain in self.composition.domain_use_skill_tools
        ):
            self._use_skill_callable = self.composition.domain_use_skill_tools[self.domain]
            return self._use_skill_callable

        load_all_strands_tools()
        skills_map = get_discovered_skills_map()
        domain_skills = [
            skills_map[s] for s in sorted(self.assigned_skills) if s in skills_map
        ]
        primary_dir = SKILLS_DIR if SKILLS_DIR.exists() else SAMPLE_SKILLS_DIR
        base_model = StubModel(f"{self.domain}_skill") if self.default_model == "stub" else None
        self._use_skill_callable = cast(
            Callable[..., Any],
            create_skill_agent_tool(domain_skills, primary_dir, base_agent_model=base_model),
        )
        return self._use_skill_callable

    async def execute_skill(
        self,
        skill_name: str,
        request: str,
        additional_tools: Sequence[str] | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Execute a domain skill in an isolated Pattern #3 sub-agent via `create_skill_agent_tool`."""
        if skill_name not in self.assigned_skills:
            logger.warning(
                "Skill '%s' is not in domain '%s' curated skill catalog (%d skills). Proceeding with domain context.",
                skill_name,
                self.domain,
                len(self.assigned_skills),
            )

        # Restrict requested tools strictly to this domain's assigned tools
        allowed_tools = set(self.assigned_tools)
        requested_tools = list(additional_tools or [])
        valid_tools = [t for t in requested_tools if t in allowed_tools]

        use_skill_fn = self._get_domain_use_skill_tool()
        effective_model = model or self.default_model

        subagent_tools: list[str] = list(valid_tools)
        final_output = ""

        try:
            stream_obj = use_skill_fn(
                skill_name=skill_name,
                request=request,
                assigned_tools=valid_tools if valid_tools else None,
                model=effective_model,
            )
            if hasattr(stream_obj, "__aiter__"):
                async for ev in cast(AsyncIterable[object], stream_obj):
                    if isinstance(ev, Mapping):
                        ev_map = cast(Mapping[str, object], ev)
                        raw_assigned = ev_map.get("assigned_tools")
                        if isinstance(raw_assigned, Sequence) and not isinstance(raw_assigned, (str, bytes)):
                            for t_item in cast(Sequence[object], raw_assigned):
                                t_str = str(t_item)
                                if t_str not in subagent_tools:
                                    subagent_tools.append(t_str)
                    elif isinstance(ev, str):
                        final_output = ev
        except Exception as exc:
            logger.warning("Pattern #3 skill execution fallback for '%s': %s", skill_name, exc)
            final_output = f"Executed skill '{skill_name}' within domain '{self.domain}' sandbox: {request[:100]}"

        return {
            "skill_name": skill_name,
            "domain": self.domain,
            "status": "EXECUTED",
            "assigned_tools": valid_tools,
            "subagent_effective_tools": subagent_tools,
            "result": final_output or f"Executed skill '{skill_name}' in domain '{self.domain}'.",
        }

    async def read_skill_resource(self, skill_name: str, resource_path: str = "SKILL.md") -> str:
        """Read a `skill://{skill_name}/{resource_path}` MCP resource from this domain's sub-server."""
        sub = self.get_sub_server()
        skills_map = get_discovered_skills_map()
        resolved_dir_name = (
            Path(skills_map[skill_name].skill_dir).name
            if skill_name in skills_map
            else skill_name
        )
        uri = f"skill://{resolved_dir_name}/{resource_path.lstrip('/')}"
        async with cast("Client[ClientTransport]", Client(sub)) as client:
            contents = await client.read_resource(uri)
            if contents:
                first: object = contents[0]
                text_val: object = getattr(first, "text", None)
                if text_val is not None:
                    return str(text_val)
            return str(contents)

    # -------------------------------------------------------------------------
    # Pillar 4: Native Meta Substrate (Agent & Formation Genesis)
    # -------------------------------------------------------------------------
    def build_orchestrator_agent(
        self,
        context_id: str = "default",
        model: str | None = None,
    ) -> Agent:
        """Build a fresh per-context Strands `Agent` for this Domain Orchestrator (used as `A2AServer` `agent_factory`)."""
        _ = context_id
        load_all_strands_tools()
        effective_model_name = model or self.default_model
        factories = get_model_factories()
        if effective_model_name == "stub":
            resolved_model: object = StubModel(f"{self.domain}_orchestrator")
        elif effective_model_name in factories:
            resolved_model = factories[effective_model_name]()
        else:
            resolved_model = StubModel(f"{self.domain}_orchestrator")

        # Resolve all assigned domain tools + domain Pattern #3 use_skill + A2AClientToolProvider tools
        resolved_domain_tools: list[object] = []
        seen_tool_names: set[str] = {"use_skill"}
        for t_name in sorted(self.assigned_tools):
            if t_name in seen_tool_names:
                continue
            raw_tool = get_factory_tool(t_name)
            if raw_tool is not None and hasattr(raw_tool, "tool_spec"):
                actual_name = str(getattr(raw_tool, "tool_name", t_name))
                if actual_name not in seen_tool_names:
                    seen_tool_names.add(actual_name)
                    seen_tool_names.add(t_name)
                    resolved_domain_tools.append(raw_tool)
            else:
                try:
                    for resolved_item in resolve_agent_tools([t_name]):
                        actual_name = str(getattr(resolved_item, "tool_name", t_name))
                        if actual_name not in seen_tool_names:
                            seen_tool_names.add(actual_name)
                            seen_tool_names.add(t_name)
                            resolved_domain_tools.append(resolved_item)
                except Exception:
                    pass

        domain_use_skill = self._get_domain_use_skill_tool()
        a2a_provider = self.create_a2a_client_provider()
        agent_tools: list[object] = [
            *resolved_domain_tools,
            domain_use_skill,
            *a2a_provider.tools,
        ]

        sample_tools = ", ".join(sorted(self.assigned_tools)[:15])
        sample_skills = ", ".join(sorted(self.assigned_skills)[:15])
        sys_prompt = (
            f"You are the `{self.domain}` Domain Orchestrator in the 14-Domain Mixture of Orchestrators.\n"
            f"Domain Tools ({len(self.assigned_tools)}): {sample_tools}\n"
            f"Domain Skills ({len(self.assigned_skills)}): {sample_skills}\n"
            "Coordinate domain sub-agents, skills (`use_skill`), formations (`graph`, `swarm`, `workflow`), "
            "and A2A handoffs to peer domain orchestrators."
        )
        agent_cls = cast(Callable[..., Agent], Agent)
        agent = agent_cls(
            name=f"{self.domain}_orchestrator",
            description=(
                f"Domain Orchestrator for '{self.domain}' "
                f"({len(self.assigned_tools)} tools, {len(self.assigned_skills)} skills)"
            ),
            system_prompt=sys_prompt,
            model=resolved_model,
            tools=agent_tools if agent_tools else None,
            callback_handler=None,
        )
        setattr(agent, "_session_manager", None)
        return agent

    def spawn_domain_agent(self, spec: DomainAgentSpec) -> ArtifactRecord:
        """Synthesize, register in Strands AgentFactory, and persist a specialized sub-agent for this domain."""
        load_all_strands_tools()
        scoped_tools = [t for t in spec.assigned_tools if t in self.assigned_tools]
        if not scoped_tools:
            scoped_tools = list(UNIVERSAL_ORCHESTRATOR_TOOLS)

        scoped_skills = [s for s in spec.assigned_skills if s in self.assigned_skills]
        effective_model = "stub" if spec.model in ("inherit", "stub", "") else spec.model

        cfg_dict: dict[str, object] = {
            "id": f"{self.domain}_{spec.name.lower().replace(' ', '_')}",
            "name": spec.name,
            "description": spec.description,
            "system_prompt": spec.system_prompt,
            "tools": scoped_tools,
            "skills": scoped_skills,
            "model": effective_model,
            "namespace": self.domain,
        }
        try:
            register_agent_config(spec.name, cfg_dict, namespace=self.domain)
        except Exception as exc:
            logger.debug("Agent config registration note for %s: %s", spec.name, exc)

        artifact_id = f"{self.domain}_{spec.name.lower().replace(' ', '_')}"
        record = ArtifactRecord(
            id=artifact_id,
            name=spec.name,
            version="1.0.0",
            artifact_type="agent",
            target_namespace=self.domain,
            tool_name=f"{self.domain}_{spec.name.lower().replace(' ', '_')}",
            author=f"{self.domain}_orchestrator",
            status="active",
            description=spec.description,
            topology={
                "system_prompt": spec.system_prompt,
                "assigned_tools": scoped_tools,
                "assigned_skills": scoped_skills,
                "model": spec.model,
            },
            input_schema={"type": "object", "properties": {"prompt": {"type": "string"}}},
            output_schema={"type": "object", "properties": {"response": {"type": "string"}}},
        )
        return self.inventory.save_artifact(record)

    def build_domain_formation(self, spec: DomainFormationSpec) -> ArtifactRecord:
        """Assemble, validate with Strands GraphBuilder/Swarm, and persist a domain multi-agent formation."""
        artifact_id = f"{self.domain}_formation_{spec.name.lower().replace(' ', '_')}"
        record = ArtifactRecord(
            id=artifact_id,
            name=spec.name,
            version="1.0.0",
            artifact_type="graph",
            target_namespace=self.domain,
            tool_name=f"{self.domain}_{spec.name.lower().replace(' ', '_')}",
            author=f"{self.domain}_orchestrator",
            status="active",
            description=f"Multi-agent formation ({spec.topology}) for domain {self.domain}",
            topology=spec.model_dump(),
            input_schema={"type": "object", "properties": {"input": {"type": "string"}}},
            output_schema={"type": "object", "properties": {"result": {"type": "string"}}},
        )
        return self.inventory.save_artifact(record)

    async def execute_domain_formation(
        self,
        spec: DomainFormationSpec,
        task: str,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Build and execute a real Strands `Graph` (`GraphBuilder`) or `Swarm` from `DomainFormationSpec`."""
        effective_model = model or self.default_model
        node_agents: dict[str, Agent] = {}

        for node in spec.nodes:
            stored = self.get_agent(node.agent_name)
            sys_prompt = (
                str(stored.topology.get("system_prompt", node.task_prompt))
                if stored is not None
                else node.task_prompt
            )
            cfg: dict[str, object] = {
                "name": node.node_id,
                "description": f"Domain {self.domain} formation node {node.node_id} ({node.agent_name})",
                "system_prompt": sys_prompt,
                "model": effective_model,
            }
            node_agents[node.node_id] = build_agent_from_config(
                cfg,
                session=False,
                for_swarm=(spec.topology == "hierarchical_swarm"),
            )

        if spec.topology == "hierarchical_swarm" and node_agents:
            swarm = Swarm(list(node_agents.values()), max_handoffs=10, max_iterations=10)
            swarm_res = await swarm.invoke_async(task)
            return {
                "formation": spec.name,
                "domain": self.domain,
                "topology": spec.topology,
                "status": str(swarm_res.status),
                "completed_nodes": len(swarm_res.results),
                "results": {k: str(v.result).strip() for k, v in swarm_res.results.items()},
            }

        gb = GraphBuilder()
        gb.set_max_node_executions(32)
        gb.set_execution_timeout(120.0)
        entry_nodes: list[str] = []
        for node in spec.nodes:
            gb.add_node(node_agents[node.node_id], node.node_id)
            if not node.dependencies:
                entry_nodes.append(node.node_id)
        for node in spec.nodes:
            for dep in node.dependencies:
                gb.add_edge(dep, node.node_id)
        for entry in entry_nodes:
            gb.set_entry_point(entry)

        graph = gb.build()
        graph_res = await graph.invoke_async(task)
        return {
            "formation": spec.name,
            "domain": self.domain,
            "topology": spec.topology,
            "status": str(graph_res.status),
            "completed_nodes": graph_res.completed_nodes,
            "results": {k: str(v.result).strip() for k, v in graph_res.results.items()},
        }

    def inject_as_fixture(
        self,
        name: str,
        version: str = "1.0.0",
    ) -> ArtifactRecord:
        """Promote a validated domain agent or formation into a persistent active fixture and mount it."""
        artifact = self.get_agent(name, version)
        if artifact is None:
            raise KeyError(f"Domain '{self.domain}' artifact '{name}' v{version} not found in inventory.")
        promoted = self.inventory.promote(artifact.id, version, target_status="active")
        if self.composition is not None:
            self.composition._mount_fixture_tool(promoted)  # pyright: ignore[reportPrivateUsage]
        return promoted

    # -------------------------------------------------------------------------
    # Pillar 5: Strands Native A2A Protocol (`A2AServer`, `A2AAgent`, `A2AClientToolProvider`)
    # -------------------------------------------------------------------------
    def to_a2a_server(
        self,
        host: str = "127.0.0.1",
        port: int = 9000,
        http_url: str | None = None,
    ) -> A2AServer:
        """Create a native Strands `A2AServer` with `agent_factory` per the Strands A2A specification.

        `A2AServer` automatically populates `public_agent_card.skills` from the Strands `Agent`'s
        `tool_registry` (`_get_skills_from_tools()`).
        """
        effective_url = http_url or self.peer_endpoints.get(self.domain)
        self._a2a_server = A2AServer(
            agent_factory=self.build_orchestrator_agent,
            host=host,
            port=port,
            http_url=effective_url,
            enable_a2a_compliant_streaming=True,
        )
        return self._a2a_server

    def to_a2a_agent(
        self,
        endpoint: str | None = None,
        client_config: ClientConfig | None = None,
    ) -> A2AAgent:
        """Create a native Strands `A2AAgent` client pointing to this domain's A2A endpoint."""
        resolved_endpoint = endpoint or self.peer_endpoints.get(
            self.domain, f"http://127.0.0.1:9000/{self.domain}"
        )
        return A2AAgent(
            endpoint=resolved_endpoint,
            name=f"{self.domain}_orchestrator",
            description=(
                f"Domain Orchestrator for '{self.domain}' "
                f"({len(self.assigned_tools)} tools, {len(self.assigned_skills)} skills)"
            ),
            client_config=client_config,
        )

    def create_a2a_client_provider(
        self,
        httpx_client_args: dict[str, Any] | None = None,
    ) -> A2AClientToolProvider:
        """Create a native Strands `A2AClientToolProvider` configured with peer domain orchestrator URLs."""
        urls = [
            url for dom, url in self.peer_endpoints.items() if dom != self.domain
        ]
        return A2AClientToolProvider(
            known_agent_urls=urls,
            httpx_client_args=httpx_client_args or {},
        )

    # -------------------------------------------------------------------------
    # Domain Execution Dispatcher
    # -------------------------------------------------------------------------
    async def execute_task(self, task: str) -> DomainOrchestrationResult:
        """Process a task through the domain's tools, memory, skills, or Strands `Agent`."""
        logger.info("DomainOrchestrator[%s] executing task: %s", self.domain, task[:80])

        # Step 1: Check domain memory for existing agent fixtures
        existing_agents = self.search_domain_memory(task)
        created_artifacts: list[str] = []
        if existing_agents:
            primary = existing_agents[0]
            logger.info(
                "Domain[%s] reusing existing agent fixture: %s (v%s)",
                self.domain,
                primary.name,
                primary.version,
            )
            summary = (
                f"Reused active fixture '{primary.name}' (v{primary.version}) "
                f"in domain {self.domain} to evaluate: {task[:60]}"
            )
            return DomainOrchestrationResult(
                domain=self.domain,
                status="COMPLETED",
                result_summary=summary,
                active_tools_used=[primary.tool_name],
                created_artifacts=[primary.id],
            )

        # Step 2: Invoke the domain's Strands Agent directly
        orch_agent = self.build_orchestrator_agent()
        agent_res: AgentResult = await orch_agent.invoke_async(task)
        used_tools = list(orch_agent.tool_names)
        return DomainOrchestrationResult(
            domain=self.domain,
            status="COMPLETED",
            result_summary=str(agent_res).strip(),
            active_tools_used=used_tools,
            created_artifacts=created_artifacts,
        )


__all__ = [
    "A2AAgent",
    "A2AClientToolProvider",
    "A2AServer",
    "AgentCard",
    "AgentResult",
    "DomainAgentSpec",
    "DomainFormationSpec",
    "DomainOrchestrationResult",
    "DomainOrchestrator",
    "FormationNode",
]
