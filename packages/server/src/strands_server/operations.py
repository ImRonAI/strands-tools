# pyright: strict
"""14-Domain FastMCP Operations Server & CodeMode Gateway.

Composes 14 modular FastMCP sub-servers mounted with native `Namespace` transforms:
1.  `gov`:        Persistent SQLite inventory, semver, budget gate, OpenTelemetry
2.  `devops`:     Shell execution, cron, batch runners, sandboxes, runners
3.  `sec`:        AppSec, HackerOne, Cloudflare WAF, vulnerability scans
4.  `device`:     Android ADB, iOS, hardware lab, screen drivers
5.  `research`:   Web intelligence, Tavily, Exa, Bright Data, YouTube, BM25 docs
6.  `bio`:        Bioinformatics, genomics, PubChem, ClinVar, OpenFDA, AlphaFold
7.  `care`:       Care coordination, CMS coverage, healthcare MCPs, EHR/DICOM
8.  `work`:       Google Workspace OAuth, PDFs, Excel workbooks, local office docs
9.  `art`:        3D CAD/slicing, Diffusers, Nova Reels, Strudel audio, RenderCV
10. `fin`:        CCXT crypto exchanges, order books, Web3 ERC8004, Bitchat
11. `omni`:       Telegram, Slack, Telnyx telephony/SMS, TTS voice, A2A client
12. `data`:       Relational SQL queries, SQLAlchemy/SQLGlot dialect tools
13. `store`:      S3, GCS, FastMCP FileUpload, async encrypted key-value store
14. `mem`:        Short-term memory, Mem0, Agent Core, vector/MongoDB recall

Every domain inherits native Meta tools (agent/DAG synthesis, fixture injection, UTCP),
domain-scoped `SkillProvider`s, a dedicated domain `use_skill` sub-agent, and per-domain
as well as root FastMCP `CodeMode` (`get_tags`, `search`, `get_schema`, `execute`).
"""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
from pathlib import Path
import shutil
import sys
from typing import Annotated, Any, Final, cast
import uuid

from agentskills import create_skill_agent_tool, create_skill_tool, discover_skills
from agentskills.models import SkillProperties
from fastmcp import FastMCP
from fastmcp.apps.approval import Approval
from fastmcp.apps.choice import Choice
from fastmcp.apps.file_upload import FileUpload
from fastmcp.experimental.transforms.code_mode import (
    CodeMode,
    GetSchemas,
    GetTags,
    MontySandboxProvider,
    Search,
)
from fastmcp.mcp_config import MCPConfig, StdioMCPServer
from fastmcp.server import create_proxy
from fastmcp.server.middleware.caching import CallToolSettings, ResponseCachingMiddleware
from fastmcp.server.providers.aggregate import AggregateProvider
from fastmcp.server.providers.skills import SkillProvider
from fastmcp.server.transforms import PromptsAsTools, ResourcesAsTools, ToolTransform
from fastmcp.tools.base import Tool
from fastmcp.tools.tool_transform import ToolTransformConfig
from mcp_types import ToolAnnotations
from pydantic import Field
from strands.models.model import Model
import yaml

from strands_server.catalog_loader import (
    CODEMODE_SUBAGENT_INSTRUCTIONS,
    SAMPLE_SKILLS_DIR,
    SKILLS_DIR,
    build_core_capability_transforms,
    build_native_tool,
    get_codemode_meta_tools_for_server,
    load_all_strands_tools,
    register_codemode_gateway,
)
from strands_graph_tool.formation import Formation, stream_formation
from strands_graph_tool.graph import configure_session_model, registered_skills
from strands_server.domain_registry import (
    DOMAIN_MCP_SERVERS,
    DOMAIN_OPENAPI_SPECS,
    DOMAINS,
    DomainName,
    get_domain_skills,
    get_domain_tools,
)
from strands_server.runtime.approval_gate import ApprovalGate
from strands_server.runtime.inventory import (
    ArtifactRecord,
    ArtifactStatus,
    ArtifactType,
    InventoryEngine,
)
from strands_server.skills_provider import (
    get_all_skill_roots,
    get_skills_directory_provider,
)

logger = logging.getLogger(__name__)

# Alias for backwards compatibility
NAMESPACE_DOMAINS: Final[tuple[DomainName, ...]] = DOMAINS

_DISCOVERED_SKILLS_CACHE: dict[str, SkillProperties] = {}


def get_discovered_skills_map() -> dict[str, SkillProperties]:
    """Discover and cache all workspace SkillProperties objects once."""
    if _DISCOVERED_SKILLS_CACHE:
        return _DISCOVERED_SKILLS_CACHE

    for folder in get_all_skill_roots():
        if folder.exists():
            for s in discover_skills(folder):
                if s.name not in _DISCOVERED_SKILLS_CACHE:
                    _DISCOVERED_SKILLS_CACHE[s.name] = s
    return _DISCOVERED_SKILLS_CACHE


class OperationsComposition:
    """Manages the 14-domain FastMCP Sub-Servers, Skills, OpenAPI schemas, dynamic fixtures, and CodeMode."""

    def __init__(
        self,
        inventory_db_path: Path | str | None = None,
        max_tool_calls: int | None = None,
        mask_error_details: bool | None = None,
        load_openapi_specs: bool = False,
        load_mcp_proxies: bool = False,
        attach_skill_providers: bool = True,
        model_factory: Callable[[], Model] | None = None,
    ) -> None:
        self.inventory = InventoryEngine(inventory_db_path)
        self.model_factory = model_factory
        # The `graph` tool runs its nodes on this model when no Strands agent is the caller.
        configure_session_model(model_factory)
        self.max_tool_calls = max_tool_calls
        self.mask_error_details = mask_error_details

        self.sub_servers: dict[DomainName, FastMCP] = {}
        self._domain_codemode_servers: dict[DomainName, FastMCP] = {}
        self.domain_use_skill_tools: dict[DomainName, Callable[..., Any]] = {}
        self.domain_skill_properties: dict[DomainName, list[SkillProperties]] = {}

        for ns in DOMAINS:
            sub_server = FastMCP(f"Strands {ns.title()}", mask_error_details=mask_error_details)
            sub_server.add_middleware(ApprovalGate())
            self.sub_servers[ns] = sub_server

        self._register_governance_tools()
        self._register_universal_meta_tools()
        self._distribute_catalog_tools()
        self._register_domain_skill_tools()
        if attach_skill_providers:
            self._register_domain_skill_providers()
        if load_openapi_specs:
            self._mount_openapi_specs()
        if load_mcp_proxies:
            self._mount_mcp_proxies()
        self._load_active_fixtures()

        self.operations = self._build_operations_server()
        for ns in DOMAINS:
            def _make_gateway_resolver(domain_name: DomainName) -> Callable[[], FastMCP]:
                return lambda: self.get_domain_codemode_server(domain_name)

            register_codemode_gateway(self.sub_servers[ns], _make_gateway_resolver(ns))
        register_codemode_gateway(self.operations, self.operations, is_default=True)

    def get_sub_server(self, namespace: DomainName) -> FastMCP:
        if namespace not in self.sub_servers:
            raise KeyError(f"Unknown namespace: '{namespace}'. Valid domains: {DOMAINS}")
        return self.sub_servers[namespace]

    def get_domain_codemode_server(self, namespace: DomainName) -> FastMCP:
        """Return a FastMCP CodeMode gateway scoped strictly to a single domain sub-server."""
        if namespace not in self.sub_servers:
            raise KeyError(f"Unknown namespace: '{namespace}'. Valid domains: {DOMAINS}")
        if namespace not in self._domain_codemode_servers:
            sub = self.sub_servers[namespace]
            cm_server = FastMCP(
                f"Strands {namespace.title()} CodeMode",
                mask_error_details=self.mask_error_details,
            )
            cm_server.mount(sub)
            cm_server.add_transform(ResourcesAsTools(cm_server))
            cm_server.add_transform(PromptsAsTools(cm_server))
            cm_server.add_transform(build_core_capability_transforms())
            cm_server.add_transform(
                ToolTransform(
                    {
                        "list_resources": ToolTransformConfig(
                            description="List domain MCP resources and `skill://` resource templates.",
                            tags={namespace, "skills", "resources", "discovery"},
                        ),
                        "read_resource": ToolTransformConfig(
                            description="Read a domain MCP resource or `skill://` URI.",
                            tags={namespace, "skills", "resources", "read"},
                        ),
                        "list_prompts": ToolTransformConfig(
                            description="List domain MCP prompts.",
                            tags={namespace, "prompts", "discovery"},
                        ),
                        "get_prompt": ToolTransformConfig(
                            description="Render a domain MCP prompt by name and arguments.",
                            tags={namespace, "prompts"},
                        ),
                    }
                )
            )
            cm_server.add_transform(
                CodeMode(
                    discovery_tools=[GetTags(name="get_tags"), Search(), GetSchemas()],
                    max_tool_calls=self.max_tool_calls,
                    sandbox_provider=MontySandboxProvider(),
                )
            )
            register_codemode_gateway(sub, cm_server)
            self._domain_codemode_servers[namespace] = cm_server
        return self._domain_codemode_servers[namespace]

    def _register_governance_tools(self) -> None:
        gov = self.sub_servers["gov"]

        @gov.tool(
            name="version_fixture",
            description="Manage versions of a saved fixture (branch, promote, rollback, diff, list).",
            tags={"gov", "semver", "fixture"},
        )
        def version_fixture(
            action: str,
            artifact_id: str = "",
            source_version: str = "1.0.0",
            new_version: str = "1.1.0",
            v1: str = "",
            v2: str = "",
        ) -> dict[str, Any]:
            act = action.strip().lower()
            if act == "list":
                items = self.inventory.list_artifacts()
                return {"status": "success", "count": len(items), "artifacts": [a.model_dump() for a in items]}
            if act == "branch":
                record = self.inventory.branch(artifact_id, source_version, new_version)
                return {"status": "success", "action": "branch", "record": record.model_dump()}
            if act == "promote":
                record = self.inventory.promote(artifact_id, new_version, target_status="active")
                return {"status": "success", "action": "promote", "record": record.model_dump()}
            if act == "rollback":
                record = self.inventory.rollback(artifact_id, target_version=source_version)
                return {"status": "success", "action": "rollback", "record": record.model_dump()}
            if act == "diff":
                return self.inventory.diff(artifact_id, v1 or source_version, v2 or new_version)
            return {"status": "error", "error": f"Unknown action '{action}'"}

        @gov.tool(
            name="list_inventory",
            description="Query persistent SQLite inventory of agents, graphs, workflows, and fixtures.",
            tags={"gov", "inventory", "sqlite"},
        )
        def list_inventory(
            artifact_type: str | None = None,
            namespace: str | None = None,
            status: str | None = None,
        ) -> dict[str, Any]:
            a_type: ArtifactType | None = (
                artifact_type
                if artifact_type in ("agent", "graph", "workflow", "swarm", "utcp", "fixture")
                else None
            )
            a_status: ArtifactStatus | None = (
                status if status in ("draft", "active", "archived", "deprecated") else None
            )
            records = self.inventory.list_artifacts(
                artifact_type=a_type, target_namespace=namespace, status=a_status
            )
            return {
                "count": len(records),
                "artifacts": [r.model_dump() for r in records],
            }

        @gov.tool(
            name="check_budget",
            description="Verify financial and compute constraints for an operation before high spend execution.",
            tags={"gov", "budget", "approval"},
        )
        def check_budget(
            tool_name: str,
            complexity_tier: str = "standard",
            payload: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            _ = payload
            requires_approval = complexity_tier == "critical_high_spend"
            return {
                "status": "approved" if not requires_approval else "requires_approval",
                "tool_name": tool_name,
                "complexity_tier": complexity_tier,
                "approval_required": requires_approval,
            }

    def _register_universal_meta_tools(self) -> None:
        """Register Meta & Domain Storage tools across all 14 domain sub-servers."""
        for d in DOMAINS:
            sub = self.sub_servers[d]

            def make_inject_tool(domain_name: DomainName) -> Any:
                def inject_as_fixture(
                    artifact_id: str,
                    tool_name: str,
                    version: str = "1.0.0",
                    description: str = "",
                    topology: dict[str, Any] | None = None,
                    author: str = "agent",
                ) -> dict[str, Any]:
                    top = topology or {}
                    if not top:
                        existing = self.inventory.get_artifact(artifact_id)
                        if existing is not None:
                            top = existing.topology

                    record = ArtifactRecord(
                        id=artifact_id,
                        name=f"{domain_name}_{tool_name}",
                        version=version,
                        artifact_type="fixture",
                        target_namespace=domain_name,
                        tool_name=tool_name,
                        author=author,
                        status="active",
                        description=description or f"Promoted fixture tool {tool_name} under {domain_name}",
                        topology=top,
                        input_schema={"type": "object", "properties": {"task": {"type": "string"}}},
                        output_schema={"type": "object", "properties": {"output": {"type": "string"}}},
                    )

                    saved = self.inventory.save_artifact(record)
                    self._mount_fixture_tool(saved)

                    return {
                        "status": "success",
                        "action": "fixture_injected",
                        "namespace": domain_name,
                        "tool_name": f"{domain_name}_{tool_name}",
                        "version": saved.version,
                        "artifact_id": saved.id,
                    }

                return inject_as_fixture

            def make_list_domain_inventory(domain_name: DomainName) -> Any:
                def list_domain_inventory(
                    artifact_type: str | None = None,
                    status: str | None = "active",
                ) -> dict[str, Any]:
                    a_type: ArtifactType | None = (
                        artifact_type
                        if artifact_type in ("agent", "graph", "workflow", "swarm", "utcp", "fixture")
                        else None
                    )
                    a_status: ArtifactStatus | None = (
                        status if status in ("draft", "active", "archived", "deprecated") else None
                    )
                    records = self.inventory.list_domain_artifacts(
                        domain=domain_name,
                        artifact_type=a_type,
                        status=a_status,
                    )
                    return {
                        "domain": domain_name,
                        "count": len(records),
                        "artifacts": [r.model_dump() for r in records],
                    }

                return list_domain_inventory

            def make_search_domain_inventory(domain_name: DomainName) -> Any:
                def search_domain_inventory(query: str) -> dict[str, Any]:
                    records = self.inventory.search_domain_artifacts(domain=domain_name, query=query)
                    return {
                        "domain": domain_name,
                        "query": query,
                        "count": len(records),
                        "artifacts": [r.model_dump() for r in records],
                    }

                return search_domain_inventory

            sub.tool(
                name="inject_as_fixture",
                description=f"Persist a verified agent/graph/workflow into domain '{d}' inventory and mount it live.",
                tags={d, "meta", "fixture", "inject_as_fixture"},
            )(make_inject_tool(d))

            sub.tool(
                name="list_domain_inventory",
                description=f"List stored agents, formations, and fixtures in domain '{d}' SQLite storage.",
                tags={d, "meta", "inventory", "storage"},
            )(make_list_domain_inventory(d))

            sub.tool(
                name="search_domain_inventory",
                description=f"Search domain '{d}' SQLite storage for matching agents, tools, or formations.",
                tags={d, "meta", "inventory", "search"},
            )(make_search_domain_inventory(d))

    def _mount_fixture_tool(self, record: ArtifactRecord) -> None:
        """Wrap an ArtifactRecord into a native FastMCP Tool and add to the target domain sub-server."""
        target_ns = record.target_namespace
        domain_key: DomainName = target_ns if target_ns in DOMAINS else "devops"
        target_server = self.sub_servers[domain_key]

        async def fixture_runner(task: str) -> dict[str, Any]:
            """Run a promoted domain fixture on `task` and return its answer."""
            domain_meta_tools = get_codemode_meta_tools_for_server(
                self.get_domain_codemode_server(domain_key)
            )
            if "nodes" in record.topology:
                # A formation: compiled onto the SDK's Graph and Swarm and run with `Graph.stream_async`.
                formation = Formation.model_validate(record.topology)
                outcome: dict[str, Any] = {}
                async for frame in stream_formation(
                    task,
                    formation,
                    run_id=f"fixture-{record.id}-{uuid.uuid4().hex[:8]}",
                    model_factory=self.model_factory,
                    tools={t.tool_name: t for t in domain_meta_tools},
                    skills=registered_skills(),
                ):
                    if "status" in frame:
                        outcome = frame
                return {
                    "status": outcome["status"],
                    "fixture_id": record.id,
                    "version": record.version,
                    "task": task,
                    "output": outcome["content"][0]["text"],
                }
            if "system_prompt" not in record.topology and record.artifact_type != "agent":
                raise ValueError(
                    f"Fixture {record.id} has neither a formation ('nodes') nor an agent ('system_prompt') to run."
                )
            from strands_graph_tool.agent_factory import build_agent_from_config

            base_prompt = str(record.topology.get("system_prompt", record.description)).strip()
            effective_prompt = (
                f"{base_prompt}\n\n{CODEMODE_SUBAGENT_INSTRUCTIONS}"
                if base_prompt and "## CodeMode Meta-Tool Protocol" not in base_prompt
                else (base_prompt or CODEMODE_SUBAGENT_INSTRUCTIONS)
            )
            cfg: dict[str, object] = {
                "name": record.tool_name,
                "description": record.description,
                "system_prompt": effective_prompt,
            }
            agent_obj = build_agent_from_config(cfg, extra_tools=domain_meta_tools, session=False)
            res = await agent_obj.invoke_async(task)
            return {
                "status": "success",
                "fixture_id": record.id,
                "version": record.version,
                "task": task,
                "output": str(res).strip(),
            }

        fixture_tool = Tool.from_function(
            fixture_runner,
            name=record.tool_name,
            description=record.description,
            tags={record.target_namespace, "fixture"},
            version=record.version,
        )
        target_server.add_tool(fixture_tool)
        logger.info(
            "Mounted fixture tool '%s' (v%s) on sub-server '%s'",
            record.tool_name,
            record.version,
            record.target_namespace,
        )

    def _load_active_fixtures(self) -> None:
        """Auto-mount all active fixtures on server startup."""
        for rec in self.inventory.get_active_fixtures():
            try:
                self._mount_fixture_tool(rec)
            except Exception as exc:
                logger.error("Failed to re-mount fixture %s: %s", rec.id, exc)

    def _distribute_catalog_tools(self) -> None:
        """Distribute the 320 tools into the 14 domain sub-servers using DOMAIN_TOOLS mapping with domain tags."""
        all_tools = load_all_strands_tools()
        tools_by_name = {t.name: t for t in all_tools}
        counts: dict[DomainName, int] = {ns: 0 for ns in DOMAINS}
        # Domain-specific skill tools are registered by `_register_domain_skill_tools`
        per_domain_overridden = {"use_skill", "skill", "list_available_skills"}

        for d in DOMAINS:
            assigned = get_domain_tools(d)
            server = self.sub_servers[d]
            for t_name in assigned:
                if t_name in per_domain_overridden:
                    continue
                t = tools_by_name.get(t_name)
                if t is not None:
                    try:
                        tagged_tool = Tool.from_tool(t, tags={*(t.tags or set()), d})
                        server.add_tool(tagged_tool)
                        counts[d] += 1
                    except Exception as exc:
                        logger.debug("Skipping tool %s on %s: %s", t_name, d, exc)

        logger.info("Distributed %d tools across 14 domains: %s", len(all_tools), counts)

    def _register_domain_skill_tools(self) -> None:
        """Build and register domain-scoped `use_skill`, `skill`, and `list_available_skills` on each domain server."""
        skills_map = get_discovered_skills_map()
        primary_dir = SKILLS_DIR if SKILLS_DIR.exists() else SAMPLE_SKILLS_DIR

        for d in DOMAINS:
            sub = self.sub_servers[d]
            domain_skill_names = get_domain_skills(d)
            domain_skills: list[SkillProperties] = [
                skills_map[s_name] for s_name in sorted(domain_skill_names) if s_name in skills_map
            ]
            self.domain_skill_properties[d] = domain_skills

            if domain_skills:
                def _make_domain_meta_provider(domain_name: DomainName) -> Callable[[], list[Any]]:
                    return lambda: get_codemode_meta_tools_for_server(
                        self.get_domain_codemode_server(domain_name)
                    )

                use_skill_obj: Any = create_skill_agent_tool(
                    domain_skills,
                    primary_dir,
                    base_agent_model=self.model_factory() if self.model_factory is not None else None,
                    additional_tools_provider=_make_domain_meta_provider(d),
                    include_skill_allowed_tools=False,
                )
                skill_tool_obj: Any = create_skill_tool(domain_skills, primary_dir)
                self.domain_use_skill_tools[d] = cast(Callable[..., Any], use_skill_obj)

                use_skill_native = build_native_tool(
                    use_skill_obj,
                    name="use_skill",
                    domain_suite="skills",
                    description=(
                        f"Execute a specialized '{d}' domain AgentSkill in an isolated sub-agent (Pattern #3) "
                        f"with its own context, system prompt, `references/` KB, `scripts/` sandbox, "
                        f"`assets/` tools, and the four `{d}` CodeMode meta tools (`get_tags`, `search`, "
                        f"`get_schema`, `execute`) on the parent's LLM model ({len(domain_skills)} domain skills)."
                    ),
                    tags={d, "skills", "agent_skills", "subagent", "pattern3", "use_skill"},
                )
                if use_skill_native is not None:
                    sub.add_tool(use_skill_native)

                skill_native = build_native_tool(
                    skill_tool_obj,
                    name="skill",
                    domain_suite="skills",
                    description=(
                        f"Load instructions and metadata for a '{d}' domain AgentSkill on-demand (Pattern #2)."
                    ),
                    tags={d, "skills", "agent_skills", "pattern2", "skill"},
                    annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
                )
                if skill_native is not None:
                    sub.add_tool(skill_native)

            def make_list_domain_skills(
                domain_name: DomainName,
                scoped_skills: list[SkillProperties],
            ) -> Any:
                def list_available_skills(
                    query: Annotated[
                        str | None,
                        Field(description="Optional substring filter on skill name or description."),
                    ] = None,
                ) -> dict[str, object]:
                    """List curated AgentSkills assigned to this domain orchestrator."""
                    q = (query or "").strip().lower()
                    rows: list[dict[str, object]] = []
                    for s in scoped_skills:
                        s_name = str(s.name)
                        s_desc = str(s.description)
                        s_dir = str(s.skill_dir)
                        s_dir_name = Path(s_dir).name
                        if q and q not in s_name.lower() and q not in s_desc.lower():
                            continue
                        rows.append(
                            {
                                "name": s_name,
                                "domain": domain_name,
                                "description": s_desc,
                                "skill_dir": s_dir,
                                "allowed_tools": s.allowed_tools,
                                "skill_md_uri": f"skill://{s_dir_name}/SKILL.md",
                                "manifest_uri": f"skill://{s_dir_name}/_manifest",
                                "template_uri": f"skill://{s_dir_name}/{{path*}}",
                            }
                        )
                    return {"domain": domain_name, "count": len(rows), "skills": rows}

                return list_available_skills

            list_tool = Tool.from_function(
                make_list_domain_skills(d, domain_skills),
                name="list_available_skills",
                tags={d, "skills", "agent_skills", "discovery"},
                annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
                meta={"domain_suite": "skills", "domain": d},
            )
            sub.add_tool(list_tool)

    def _register_domain_skill_providers(self) -> None:
        """Attach domain-scoped FastMCP `SkillProvider`s (`skill://` resources) to each domain sub-server."""
        try:
            base_provider = get_skills_directory_provider()
            providers_by_name: dict[str, SkillProvider] = {}
            for p in base_provider.providers:
                if isinstance(p, SkillProvider):
                    providers_by_name[p.skill_info.name] = p
                    providers_by_name[p.skill_info.name.replace("_", "-")] = p

            for d in DOMAINS:
                agg = AggregateProvider()
                seen_provider_names: set[str] = set()
                for s_prop in self.domain_skill_properties.get(d, []):
                    dir_name = Path(s_prop.skill_dir).name
                    sp = providers_by_name.get(dir_name) or providers_by_name.get(s_prop.name)
                    if sp is not None and sp.skill_info.name not in seen_provider_names:
                        agg.add_provider(sp)
                        seen_provider_names.add(sp.skill_info.name)
                self.sub_servers[d].add_provider(agg)
        except Exception as exc:
            logger.warning("Failed to attach domain SkillProviders: %s", exc)

    def _mount_openapi_specs(self) -> None:
        """Mount OpenAPI specification sub-servers onto corresponding domains via FastMCP.from_openapi."""
        for d in DOMAINS:
            specs = DOMAIN_OPENAPI_SPECS.get(d, ())
            server = self.sub_servers[d]
            for spec_path_str in specs:
                path = Path(spec_path_str)
                if not path.exists():
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                    spec_dict: object = (
                        yaml.safe_load(text) if path.suffix in (".yaml", ".yml") else json.loads(text)
                    )
                    if isinstance(spec_dict, dict):
                        typed_dict = cast(dict[str, Any], spec_dict)
                        spec_name = path.stem.replace(".", "_").replace("-", "_")
                        openapi_server = FastMCP.from_openapi(
                            typed_dict,
                            name=spec_name,
                            tags={d, spec_name},
                        )
                        server.mount(openapi_server, namespace=spec_name)
                        logger.info("Mounted OpenAPI spec '%s' onto domain '%s'", spec_name, d)
                except Exception as exc:
                    logger.debug("Could not mount OpenAPI spec %s: %s", path.name, exc)

    def _mount_mcp_proxies(self) -> None:
        """Mount external MCP servers onto their respective domain sub-servers via FastMCP create_proxy."""
        repo_root = Path(__file__).resolve().parents[4]
        has_node = shutil.which("node") is not None
        for d in DOMAINS:
            mcp_rel_paths = DOMAIN_MCP_SERVERS.get(d, ())
            server = self.sub_servers[d]
            for rel_path in mcp_rel_paths:
                abs_dir = repo_root / rel_path
                if not abs_dir.exists():
                    continue
                server_slug = abs_dir.name.replace("-", "_").replace(".", "_")
                stdio_cfg: StdioMCPServer | None = None
                py_entry = abs_dir / "server.py"
                node_server_entry = abs_dir / "server" / "index.js"
                rea_entry = abs_dir / "scripts" / "rea.mjs"
                if py_entry.exists():
                    stdio_cfg = StdioMCPServer(
                        command=sys.executable,
                        args=[str(py_entry.resolve())],
                        cwd=str(abs_dir),
                        keep_alive=False,
                    )
                elif has_node and node_server_entry.exists() and (abs_dir / "server" / "node_modules").exists():
                    stdio_cfg = StdioMCPServer(
                        command="node",
                        args=[str(node_server_entry.resolve())],
                        cwd=str(abs_dir),
                        keep_alive=False,
                    )
                elif has_node and rea_entry.exists() and (abs_dir / "node_modules").exists():
                    stdio_cfg = StdioMCPServer(
                        command="node",
                        args=[str(rea_entry.resolve()), "mcp"],
                        cwd=str(abs_dir),
                        keep_alive=False,
                    )
                if stdio_cfg is not None:
                    try:
                        cfg = MCPConfig(mcpServers={server_slug: stdio_cfg})
                        proxy = create_proxy(cfg, mode="auto")
                        proxy.add_middleware(
                            ResponseCachingMiddleware(
                                call_tool_settings=CallToolSettings(enabled=False),
                                max_item_size=100 * 1024 * 1024,
                            )
                        )
                        server.mount(proxy, namespace=server_slug)
                        logger.info("Mounted MCP proxy '%s' onto domain '%s'", server_slug, d)
                    except Exception as exc:
                        logger.debug("Could not mount MCP proxy %s on %s: %s", server_slug, d, exc)

    def _build_operations_server(self) -> FastMCP:
        """Mount all 14 sub-servers with native FastMCP Namespace transforms and wrap with CodeMode."""
        operations = FastMCP("Strands Operations", mask_error_details=self.mask_error_details)

        # Mount all 14 sub-servers with explicit namespaces
        for ns in DOMAINS:
            sub = self.sub_servers[ns]
            operations.mount(sub, namespace=ns)

        # Interactive app providers
        operations.add_provider(Approval())
        operations.add_provider(Choice())
        operations.add_provider(FileUpload(max_file_size=1024 * 1024 * 1024))

        # Expose resources and prompts as tools and enrich via native ToolTransform
        operations.add_transform(ResourcesAsTools(operations))
        operations.add_transform(PromptsAsTools(operations))
        operations.add_transform(build_core_capability_transforms())
        operations.add_transform(
            ToolTransform(
                {
                    "list_resources": ToolTransformConfig(
                        description=(
                            "List all MCP resources and `skill://` resource templates (including `skill://{name}/SKILL.md`, "
                            "`skill://{name}/_manifest`, and `skill://{name}/{path*}`)."
                        ),
                        tags={"skills", "resources", "agent_skills", "discovery"},
                    ),
                    "read_resource": ToolTransformConfig(
                        description=(
                            "Read any MCP resource or `skill://` URI (e.g. `skill://file-processing/SKILL.md`, "
                            "`skill://file-processing/_manifest`, or `skill://file-processing/references/guide.md`)."
                        ),
                        tags={"skills", "resources", "agent_skills", "read"},
                    ),
                    "list_prompts": ToolTransformConfig(
                        description="List all reusable MCP prompts.",
                        tags={"prompts", "skills", "orchestration", "discovery"},
                    ),
                    "get_prompt": ToolTransformConfig(
                        description="Render an MCP prompt by `name` and optional `arguments` dict.",
                        tags={"prompts", "skills", "orchestration"},
                    ),
                }
            )
        )

        # Add CodeMode discovery and execute gateway
        operations.add_transform(
            CodeMode(
                discovery_tools=[GetTags(name="get_tags"), Search(), GetSchemas()],
                max_tool_calls=self.max_tool_calls,
                sandbox_provider=MontySandboxProvider(),
            )
        )
        return operations


def build_14_domain_operations(
    *,
    inventory_db_path: Path | str | None = None,
    max_tool_calls: int | None = None,
    mask_error_details: bool | None = None,
    load_openapi_specs: bool = False,
    load_mcp_proxies: bool = False,
    attach_skill_providers: bool = True,
    model_factory: Callable[[], Model] | None = None,
) -> tuple[FastMCP, OperationsComposition]:
    """Factory creating the 14-domain operations server and its composition manager."""
    composition = OperationsComposition(
        inventory_db_path=inventory_db_path,
        max_tool_calls=max_tool_calls,
        mask_error_details=mask_error_details,
        load_openapi_specs=load_openapi_specs,
        load_mcp_proxies=load_mcp_proxies,
        attach_skill_providers=attach_skill_providers,
        model_factory=model_factory,
    )
    return composition.operations, composition


# Alias for backward compatibility
build_15_domain_operations = build_14_domain_operations

__all__ = [
    "DOMAINS",
    "NAMESPACE_DOMAINS",
    "OperationsComposition",
    "build_14_domain_operations",
    "build_15_domain_operations",
    "get_discovered_skills_map",
]
