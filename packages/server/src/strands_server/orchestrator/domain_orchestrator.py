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
import os
from pathlib import Path
import sys
import uuid
from typing import TYPE_CHECKING, Any, Final, Literal, cast

from a2a.client import ClientConfig
from a2a.types import AgentCard
from agentskills import create_skill_agent_tool
from fastmcp import Client, FastMCP
from pydantic import BaseModel, Field
from strands import Agent
from strands.agent.a2a_agent import A2AAgent
from strands.agent.agent_result import AgentResult
from strands.models.litellm import LiteLLMModel
from strands.models.model import Model
from strands.models.openai import OpenAIModel
from strands.multiagent.a2a import A2AServer
from strands.vended_plugins.skills import Skill
from strands_harness import create_harness
from strands_tools.a2a_client import A2AClientToolProvider

from strands_graph_tool.agent_factory import register_agent_config
from strands_graph_tool.formation import Formation, stream_formation
from strands_graph_tool.graph import registered_skills
from strands_server.catalog_loader import (
    CODEMODE_SUBAGENT_INSTRUCTIONS,
    SAMPLE_SKILLS_DIR,
    SKILLS_DIR,
    get_codemode_meta_tools_for_server,
    load_all_strands_tools,
)
from strands_server.domain_registry import (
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


def build_domain_meta_instructions(domain: DomainName) -> str:
    """Return the mandatory CodeMode meta-tool protocol shared by a domain orchestrator and all its subagents."""
    return (
        f"## `{domain}` Domain CodeMode Meta-Tool Protocol\n"
        f"1. **Meta Tools**: You are equipped with `{domain}_get_tags`, `{domain}_search`, "
        f"`{domain}_get_schema`, and `{domain}_execute`.\n"
        f"2. **Always Inspect Schemas First**: Discover tools with `{domain}_get_tags` or `{domain}_search`, "
        f"and ALWAYS call `{domain}_get_schema(tools=[...], detail=\"detailed\")` before calling "
        f"`{domain}_execute` on any unfamiliar tool (never pass `detail=\"brief\"`, which omits parameter schemas).\n"
        f"3. **Monty Sandbox Execution**: `{domain}_execute` runs async Python in a restricted Monty sandbox "
        f"where ONLY `await call_tool(\"<tool_name>\", {{...}})` (always two arguments: unprefixed tool name "
        f"and parameter dict — pass `{{}}` for zero-arg tools) exists. Standard library shell/network/OS modules "
        f"(`subprocess`, `urllib`, `os`, `importlib`) do NOT exist inside `{domain}_execute`.\n"
        f"4. **Agent Skills & Dynamic `skills.sh` Baseline**: Inspect installed skills with `list_available_skills` "
        f"or `read_resource(uri=\"skill://<name>/SKILL.md\")`, and run script/reference skills via `use_skill` "
        f"(`await call_tool(\"use_skill\", {{\"skill_name\": \"...\", \"request\": \"...\"}})`). When a domain "
        f"procedure is not yet installed, use your baseline `skills.sh` tools inside `{domain}_execute`: "
        f"`skills_find` (search registry), `skills_audit` (check security partner verdicts), `skills_add` "
        f"(install into the live skills folder), `skills_create` (author a new `SKILL.md` + supporting files), "
        f"and `skills_edit` (update an existing skill in place). Newly added or created skills are immediately "
        f"readable via `list_available_skills` and `skill://<name>/SKILL.md`.\n"
        f"5. **Subagent Delegation**: Every `subagent`, `use_skill`, `use_agent`, `graph` node, `swarm` member, "
        f"and `workflow` task automatically inherits the parent LLM model and `{domain}` CodeMode meta tools. "
        f"When calling `subagent`, leave `tools` and `mcp_servers` unset so the child inherits everything, and "
        f"include recommended tool names plus the `{domain}_get_schema(..., detail=\"detailed\")` rule in `task` "
        f"or `instructions` (because `subagent` starts from a blank conversation by default)."
    )


class DomainAgentSpec(BaseModel):
    """Specification for synthesizing a focused domain sub-agent."""

    name: str = Field(..., description="Unique name of the domain agent")
    description: str = Field(..., description="Role and specialization description")
    system_prompt: str = Field(..., description="Instructions and domain guardrails")
    assigned_skills: list[str] = Field(default_factory=list, description="Names of skills available")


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
        default_model: str | None = None,
        model_factory: Callable[[], Model] | None = None,
    ) -> None:
        self.domain: Final[DomainName] = domain
        self.composition: OperationsComposition | None = composition
        self.inventory: Final[InventoryEngine] = (
            inventory
            or (composition.inventory if composition is not None else InventoryEngine())
        )
        self.peer_endpoints: Final[dict[DomainName, str]] = peer_endpoints or {}
        self.peer_orchestrators: dict[DomainName, DomainOrchestrator] = peer_orchestrators or {}
        self.default_model: str | None = default_model
        # The model the orchestrator runs on. Each call returns a fresh instance.
        self.model_factory: Callable[[], Model] | None = model_factory or (
            composition.model_factory if composition is not None else None
        )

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
        detail: Literal["brief", "detailed"] = "detailed",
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
        if self.composition is not None and self.domain in self.composition.domain_use_skill_tools:
            self._use_skill_callable = self.composition.domain_use_skill_tools[self.domain]
            return self._use_skill_callable

        load_all_strands_tools()
        skills_map = get_discovered_skills_map()
        domain_skills = [
            skills_map[s] for s in sorted(self.assigned_skills) if s in skills_map
        ]
        primary_dir = SKILLS_DIR if SKILLS_DIR.exists() else SAMPLE_SKILLS_DIR
        self._use_skill_callable = cast(
            Callable[..., Any],
            create_skill_agent_tool(
                domain_skills,
                primary_dir,
                base_agent_model=self.model_factory() if self.model_factory is not None else None,
                additional_tools_provider=lambda: get_codemode_meta_tools_for_server(
                    self.get_codemode_server()
                ),
                include_skill_allowed_tools=False,
            ),
        )
        return self._use_skill_callable

    async def execute_skill(
        self,
        skill_name: str,
        request: str,
    ) -> dict[str, Any]:
        """Execute a domain skill in an isolated Pattern #3 sub-agent via `create_skill_agent_tool`."""
        if skill_name not in self.assigned_skills:
            logger.warning(
                "Skill '%s' is not in domain '%s' curated skill catalog (%d skills). Proceeding with domain context.",
                skill_name,
                self.domain,
                len(self.assigned_skills),
            )

        use_skill_fn = self._get_domain_use_skill_tool()
        subagent_tools: list[str] = []
        final_output = ""

        stream_obj = use_skill_fn(
            skill_name=skill_name,
            request=request,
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

        return {
            "skill_name": skill_name,
            "domain": self.domain,
            "status": "EXECUTED",
            "subagent_effective_tools": subagent_tools,
            "result": final_output,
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
    def build_orchestrator_agent(self, context_id: str = "default", assignment: str | None = None) -> Agent:
        """Build this domain's orchestrator: a native `create_harness()` agent (the `A2AServer` `agent_factory`).

        The agent's tools are the domain's own meta tools (`get_tags`, `search`, `get_schema`,
        `execute`), served by the domain's MCP server space over stdio through the harness's
        `mcp_servers` option, plus the harness's `subagent` tool for its team.

        `assignment` is the engineered prompt the Prompt Agent wrote for this orchestrator for one
        `prompt_MoO` run. It is added to the orchestrator's instructions for that run.
        """
        _ = context_id
        domain_meta_instructions = build_domain_meta_instructions(self.domain)
        instructions = (
            f"You are the `{self.domain}` Domain Orchestrator in the 14-Domain Mixture of Orchestrators.\n\n"
            f"{domain_meta_instructions}"
        )
        if assignment:
            instructions = f"{instructions}\n\n# Your assignment for this run\n{assignment}"
        domain_skills: list[str | Path | Skill] = list(registered_skills().values())
        resolved_model = self.model_factory() if self.model_factory is not None else None
        sub_env = dict(os.environ)
        repo_root = Path(__file__).resolve().parents[5]
        extra_py_paths = [
            str(repo_root / "packages" / "server" / "src"),
            str(repo_root / "packages" / "client" / "src"),
            str(repo_root / "src"),
            str(repo_root / "src" / "tools"),
        ]
        existing_py = sub_env.get("PYTHONPATH", "")
        sub_env["PYTHONPATH"] = os.pathsep.join(
            [*extra_py_paths, *([existing_py] if existing_py else [])]
        )
        sub_env["STRANDS_INVENTORY_DB_PATH"] = str(self.inventory.db_path)
        if resolved_model is not None:
            raw_cfg: object = resolved_model.get_config()
            if isinstance(raw_cfg, Mapping):
                cfg_map = cast(Mapping[str, object], raw_cfg)
                raw_model_id = cfg_map.get("model_id")
                if isinstance(raw_model_id, str) and raw_model_id:
                    if isinstance(resolved_model, OpenAIModel) and not isinstance(resolved_model, LiteLLMModel):
                        sub_env["STRANDS_MODEL_ID"] = raw_model_id
                        sub_env["STRANDS_PROVIDER"] = "openai"
                        client_args_obj: object = getattr(resolved_model, "client_args", None)
                        if isinstance(client_args_obj, Mapping):
                            base_url = cast(Mapping[str, object], client_args_obj).get("base_url")
                            if isinstance(base_url, str) and base_url:
                                sub_env["STRANDS_MODEL_API_BASE"] = base_url
                    else:
                        cls_name = type(resolved_model).__name__
                        provider_prefix_by_cls = {
                            "GeminiModel": "gemini",
                            "MistralModel": "mistral",
                            "AnthropicModel": "anthropic",
                        }
                        prefix = provider_prefix_by_cls.get(cls_name)
                        effective_model_id = (
                            f"{prefix}/{raw_model_id}"
                            if prefix is not None and "/" not in raw_model_id
                            else raw_model_id
                        )
                        sub_env["STRANDS_MODEL_ID"] = effective_model_id
                        sub_env.setdefault("STRANDS_PROVIDER", "litellm")
            if isinstance(resolved_model, LiteLLMModel):
                client_args: object = getattr(resolved_model, "client_args", None)
                if isinstance(client_args, Mapping):
                    api_base = cast(Mapping[str, object], client_args).get("api_base")
                    if isinstance(api_base, str) and api_base:
                        sub_env["STRANDS_MODEL_API_BASE"] = api_base

        return create_harness(
            model=resolved_model,
            instructions=instructions,
            mcp_servers={
                self.domain: {
                    "command": sys.executable,
                    "args": ["-m", "strands_server.domain_server", self.domain],
                    "env": sub_env,
                    "continue_on_error": False,
                }
            },
            builtin_tools=["subagent"],
            skills=domain_skills if domain_skills else False,
            session=False,
            memory=False,
            name=f"{self.domain}_orchestrator",
            description=(
                f"Domain Orchestrator for '{self.domain}' "
                f"({len(self.assigned_tools)} tools, {len(self.assigned_skills)} skills)"
            ),
            callback_handler=None,
        )

    def spawn_domain_agent(self, spec: DomainAgentSpec) -> ArtifactRecord:
        """Synthesize, register in Strands AgentFactory, and persist a specialized sub-agent for this domain."""
        load_all_strands_tools()
        scoped_skills = [s for s in spec.assigned_skills if s in self.assigned_skills]
        base_prompt = spec.system_prompt.strip()
        effective_prompt = (
            f"{base_prompt}\n\n{CODEMODE_SUBAGENT_INSTRUCTIONS}"
            if base_prompt and "## CodeMode Meta-Tool Protocol" not in base_prompt
            else (base_prompt or CODEMODE_SUBAGENT_INSTRUCTIONS)
        )

        cfg_dict: dict[str, object] = {
            "id": f"{self.domain}_{spec.name.lower().replace(' ', '_')}",
            "name": spec.name,
            "description": spec.description,
            "system_prompt": effective_prompt,
            "skills": scoped_skills,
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
                "system_prompt": effective_prompt,
                "assigned_skills": scoped_skills,
            },
            input_schema={"type": "object", "properties": {"prompt": {"type": "string"}}},
            output_schema={"type": "object", "properties": {"response": {"type": "string"}}},
        )
        return self.inventory.save_artifact(record)

    def build_domain_formation(self, name: str, formation: Formation) -> ArtifactRecord:
        """Persist a formation for this domain. Promoted to a fixture, it runs as a native Strands Graph."""
        slug = name.lower().replace(" ", "_")
        record = ArtifactRecord(
            id=f"{self.domain}_formation_{slug}",
            name=name,
            version="1.0.0",
            artifact_type="graph",
            target_namespace=self.domain,
            tool_name=f"{self.domain}_{slug}",
            author=f"{self.domain}_orchestrator",
            status="active",
            description=f"Multi-agent formation for domain {self.domain}",
            topology=formation.model_dump(by_alias=True, exclude_none=True),
            input_schema={"type": "object", "properties": {"task": {"type": "string"}}},
            output_schema={"type": "object", "properties": {"output": {"type": "string"}}},
        )
        return self.inventory.save_artifact(record)

    async def execute_domain_formation(self, formation: Formation, task: str) -> dict[str, Any]:
        """Run a formation on this domain's model with `Graph.stream_async` and return its final frame."""
        domain_meta_tools = get_codemode_meta_tools_for_server(self.get_codemode_server())
        outcome: dict[str, Any] = {}
        async for frame in stream_formation(
            task,
            formation,
            run_id=f"{self.domain}-{uuid.uuid4().hex[:8]}",
            model_factory=self.model_factory,
            tools={t.tool_name: t for t in domain_meta_tools},
            skills=registered_skills(),
        ):
            if "status" in frame:
                outcome = frame
        return outcome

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

        orch_agent = self.build_orchestrator_agent()
        try:
            agent_res: AgentResult = await orch_agent.invoke_async(task)
            used_tools = list(orch_agent.tool_names)
        finally:
            orch_agent.cleanup()
        return DomainOrchestrationResult(
            domain=self.domain,
            status="COMPLETED",
            result_summary=str(agent_res).strip(),
            active_tools_used=used_tools,
        )


__all__ = [
    "A2AAgent",
    "A2AClientToolProvider",
    "A2AServer",
    "AgentCard",
    "AgentResult",
    "DomainAgentSpec",
    "DomainOrchestrationResult",
    "DomainOrchestrator",
]
