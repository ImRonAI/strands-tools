# pyright: strict
"""Server composition: Strands tool suites + FastMCPApp workspaces behind CodeMode, plus native GenerativeUI.

Mirrors the FastMCP 4.1.0 reference architecture:
- CodeMode (`get_tags`, `search`, `get_schema`, `execute`) lives on the mounted `operations` server with unbounded tool calls and unbounded Monty sandbox limits.
- `ResourcesAsTools` (`list_resources`, `read_resource`) and `PromptsAsTools` (`list_prompts`, `get_prompt`) sit on `operations` before `CodeMode` so `execute()` can inspect `skill://` resources, manifests, and prompts directly inside CodeMode Python scripts.
- Interactive `FastMCPApp` providers (`Approval`, `Choice`, `FileUpload`) sit on `operations` before `CodeMode`.
- `GenerativeUI` (`generate_prefab_ui` + `ui://prefab/generative.html`) is a provider of the root server.
- `TasksExtension` is registered on the root server.
- 14 domain `FastMCPApp` workspaces sit on `operations` before `CodeMode`.
- Each of the 14 MoO domains is its own FastMCP server with its own `CodeMode`, mounted on the root under its namespace (`<domain>_get_tags`, `<domain>_search`, `<domain>_get_schema`, `<domain>_execute`).
- Native `ResponseCachingMiddleware`, `PingMiddleware`, `TimingMiddleware`, and `@server.completion` argument completion are enabled on the root server.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import cast

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _extra_path in (
    _REPO_ROOT / "src" / "tools",
    _REPO_ROOT / "src",
    _REPO_ROOT / "packages" / "server" / "src",
    _REPO_ROOT / "packages" / "client" / "src",
):
    _extra_str = str(_extra_path)
    if _extra_str not in sys.path:
        sys.path.insert(0, _extra_str)

try:
    from dotenv import load_dotenv

    load_dotenv(_REPO_ROOT / ".env", override=False)
except Exception:
    pass

import mcp_types
from fastmcp import FastMCP
from fastmcp.apps.generative import GenerativeUI
from fastmcp.experimental.transforms.code_mode import (
    CodeMode,
    GetSchemas,
    GetTags,
    MontySandboxProvider,
    Search,
)
from fastmcp.mcp_config import MCPConfig, RemoteMCPServer, StdioMCPServer
from fastmcp.server import create_proxy
from fastmcp.server.auth import AuthProvider
from fastmcp.server.completions import CompletionReference, CompletionValues
from fastmcp.server.middleware.caching import CallToolSettings, ResponseCachingMiddleware
from fastmcp.server.middleware.ping import PingMiddleware
from fastmcp.server.middleware.timing import TimingMiddleware
from fastmcp.server.providers.skills import SkillProvider
from fastmcp.server.transforms import PromptsAsTools, ResourcesAsTools, ToolTransform
from fastmcp.tools.tool_transform import ToolTransformConfig
from fastmcp_tasks import TasksExtension
from starlette.requests import Request
from starlette.responses import JSONResponse

from strands.models.model import Model

from strands_server.apps import ALL_APPS
from strands_server.apps.moo import build_moo_app
from strands_server.catalog_loader import (
    SKILLS_DIR,
    register_catalog_on_operations,
    register_codemode_gateway,
)
from strands_server.operations import OperationsComposition
from strands_server.orchestrator.main_orchestrator import MainOrchestrator
from strands_server.orchestrator.prompt_moo import PromptMoO
from strands_server.runtime.approval_gate import ApprovalGate
from strands_server.runtime.sandbox import prepare_prefab_sandbox_env
from strands_server.runtime.tasks import build_tasks_extension, register_task_tools
from strands_server.skills_provider import get_all_skill_roots
from strands_server.ui_components import build_ui_server

SERVER_NAME = "Strands Tools MCP"
DEFAULT_MAX_TOOL_CALLS: int | None = None
logger = logging.getLogger(__name__)

SERVER_INSTRUCTIONS = """Strands Tools & Agent Factory MCP Server (FastMCP 4.1.0 + 14-Domain Mixture of Orchestrators + Host-Adaptive Prefab UI).

You are the Main Orchestrator for this MCP server. You do NOT call low-level domain tools directly — you prompt the Mixture of Orchestrators (`prompt_MoO`) and render interactive Generative UI for the user as results stream in and complete.

## 1. Prompting the Mixture of Orchestrators (`prompt_MoO`)
All 400+ Strands tools, 14 operational domains (`gov`, `devops`, `sec`, `device`, `research`, `bio`, `care`, `work`, `art`, `fin`, `omni`, `data`, `store`, `mem`), Agent Skills (`skill://`), MCP proxies, and multi-agent formations are executed by domain-scoped orchestrators via `prompt_MoO`.
Each selected domain orchestrator receives its own engineered prompt, domain-scoped CodeMode meta-tools (`<domain>_get_tags`, `<domain>_search`, `<domain>_get_schema`, `<domain>_execute`), curated domain skills, and operating instructions, and runs in parallel.

Use `prompt_MoO` for any task requiring research, clinical/CMS/care data, bioinformatics, finance, code/devops, workspace automation, or multi-domain execution:
- Start a run: `prompt_MoO(prompt="...")` — sends the prompt to the Decision API (`StrandsDeciderRouter`) to rate all 14 domains and select the exact domain orchestrators needed, then has the Prompt Agent write a structured plan rendered inline in the user's Plan & Confirmation view. Once the user clicks Approve in that view, every selected orchestrator receives its engineered prompt and begins working in parallel while streaming live progress and results into the view.
- Stream/check progress or read outputs: `prompt_MoO(run_id="...")` — returns live per-orchestrator status, active tool calls, partial streaming output while running, and full completed orchestrator outputs once finished.
- Request plan revisions or follow-up work: `prompt_MoO(run_id="...", feedback="...")` — sends feedback back to the same Prompt Agent session to revise an unapproved plan or produce a follow-up plan after a run finishes (which again requires user approval).

## 2. Generative UI & Curated Host-Adaptive Components (`show_places`, `show_places_map`, `show_weather`, `show_comparison`, `show_comparison_profiles`, `generate_prefab_ui`, `search_prefab_components`)
As orchestrator results arrive from `prompt_MoO` (incrementally while running and when completed), present structured, visual, interactive views directly in the user's interface instead of dumping walls of prose:
- Always prefer the curated root UI tools over free-form `generate_prefab_ui` when presenting:
  - Businesses, healthcare providers, or facilities (`show_places`): renders host-adaptive cards with actions (`Directions`, `Call`, `Website`, `Book`/`Ask agent`), expandable `Details`, and a Shortlist bookmark tray with `Compare (n)`.
  - Interactive maps with pinned locations (`show_places_map`): renders a MapLibre GL + OpenFreeMap vector map (`ui://strands-ui/places-map.html`) with numbered pins, interactive hover cards with working host actions, and a synced side list. Every pinned place requires `latitude` and `longitude` — if you only have a ZIP code or street address, gather coordinates (e.g. via `prompt_MoO`) before calling `show_places_map`. Never pass Google Places API results to `show_places_map`.
  - Weather & forecasts (`show_weather`): server-side Google Weather API + Geocoding card (defaults to `units="imperial"` for °F and mph).
  - 3-level comparison flow: `show_comparison` (Level-1 side-by-side table with `.sx-best` highlights, source links, and selectable `SuggestedField` chips) → `show_comparison_profiles` (Level-2/Level-3 rich profiles with fit-score `Ring`, strengths, watch-outs, key facts, and per-section/per-profile `Dig deeper` actions).
- For dashboards, reports, calculators, tables, charts, or any custom interactive UI built with `generate_prefab_ui` (and `search_prefab_components`), read the MCP resources `skill://prefab-design-system/assets/house.css` and `skill://prefab-design-system/SKILL.md` when available, pass `data={"house_css": ...}`, and apply `PrefabApp(css=[data["house_css"]])` so every component inherits the host workspace's colors, fonts, radii, and light/dark theme.
"""

EXECUTE_DESCRIPTION = (
    "Execute async Python orchestration code with `await call_tool(tool_name, params_dict)` and return "
    "the final result. Supports chaining any number of tool calls in a single turn, including Strands tools "
    "(`calculator`, `create_harness`, `use_skill`, `skill`, `list_available_skills`, `graph`, `workflow`, `swarm`), "
    "MCP resource bridges (`list_resources`, `read_resource` for `skill://{name}/SKILL.md` and `skill://{name}/_manifest`), "
    "MCP prompt bridges (`list_prompts`, `get_prompt`), and interactive apps (`request_approval`, `choose`, `upload_files`)."
)


def _register_skill_and_orchestration_prompts(operations: FastMCP) -> None:
    """Register native MCP prompts on `operations` for skill activation and multi-agent orchestration."""

    @operations.prompt(
        name="activate_skill",
        description="Load an AgentSkill's SKILL.md instructions and file manifest for in-context or sub-agent execution.",
        tags={"skills", "agent_skills", "prompt"},
    )
    def activate_skill(skill_name: str, task: str = "") -> str:
        for root in get_all_skill_roots(include_vendor_roots=True):
            skill_dir = root / skill_name
            skill_md = skill_dir / "SKILL.md"
            if skill_md.exists():
                content = skill_md.read_text(encoding="utf-8", errors="replace")
                files = sorted(
                    str(p.relative_to(skill_dir))
                    for p in skill_dir.rglob("*")
                    if p.is_file()
                )
                task_line = f"\n\n## Active Task\n{task}" if task else ""
                return (
                    f"# Activated Skill: `{skill_name}`\n"
                    f"- Resource URI: `skill://{skill_name}/SKILL.md`\n"
                    f"- Manifest URI: `skill://{skill_name}/_manifest`\n"
                    f"- Available Files: {', '.join(files)}\n\n"
                    f"## Skill Instructions (`SKILL.md`)\n{content}"
                    f"{task_line}\n\n"
                    f"## Execution Options in `execute`\n"
                    f"- Read supporting files: `await call_tool('read_resource', {{'uri': 'skill://{skill_name}/<path>'}})`\n"
                    f"- Run as isolated sub-agent: `await call_tool('use_skill', {{'skill_name': '{skill_name}', 'request': '...'}})`"
                )
        return (
            f"Skill '{skill_name}' was not found directly by folder name. "
            f"Call `await call_tool('list_available_skills', {{}})` inside `execute` to list all available skills."
        )

    @operations.prompt(
        name="orchestrate_agents",
        description="Generate a ready-to-run CodeMode Python blueprint for `create_harness`, `use_skill`, `graph`, `workflow`, or `swarm`.",
        tags={"orchestration", "multiagent", "graph", "workflow", "swarm", "harness"},
    )
    def orchestrate_agents(goal: str, pattern: str = "graph") -> str:
        return (
            f"# Multi-Agent Orchestration Blueprint (`{pattern}`)\n"
            f"**Goal**: {goal}\n\n"
            "Run the following inside `execute(code=...)`:\n"
            "```python\n"
            "# 1. Create and register a specialized harness agent (inherits CodeMode meta tools & parent model)\n"
            "await call_tool('create_harness', {\n"
            "    'name': 'specialist',\n"
            "    'instructions': 'You are a domain specialist. Use calculator and current_time via get_schema + execute when needed.',\n"
            "    'include_default_tools': False,\n"
            "})\n\n"
            "# 2. Run a formation: a researcher, then a reviewer that waits for it\n"
            "result = await call_tool('graph', {\n"
            f"    'task': {goal!r},\n"
            "    'formation': {\n"
            "        'nodes': [\n"
            "            {'id': 'researcher', 'instructions': 'Gather the facts the task needs, using calculator or current_time if helpful.'},\n"
            "            {'id': 'reviewer', 'instructions': 'Check the facts and write the final answer.'},\n"
            "        ],\n"
            "        'edges': [{'from': 'researcher', 'to': 'reviewer'}],\n"
            "    },\n"
            "})\n"
            "return result\n"
            "```"
        )


def _register_completion_handler(target_server: FastMCP) -> None:
    """Register native `@server.completion` argument completion for skill names, skill file paths, and domains."""

    @target_server.completion
    def complete_arguments(
        ref: CompletionReference,
        argument: mcp_types.CompletionArgument,
        context: mcp_types.CompletionContext | None,
    ) -> CompletionValues:
        prefix = argument.value.lower()
        arg_name = argument.name

        if arg_name in ("skill_name", "skill"):
            candidates: list[str] = []
            seen: set[str] = set()
            for root in get_all_skill_roots(include_vendor_roots=True):
                if not root.exists():
                    continue
                for child in sorted(root.iterdir()):
                    if child.is_dir() and (child / "SKILL.md").exists():
                        if child.name not in seen and child.name.lower().startswith(prefix):
                            candidates.append(child.name)
                            seen.add(child.name)
            return candidates

        if isinstance(ref, mcp_types.ResourceTemplateReference) and ref.uri.startswith("skill://"):
            # Template URI format: skill://<skill_name>/{path*}
            uri_body = ref.uri[len("skill://") :]
            skill_slug = uri_body.split("/", 1)[0]
            if context and context.arguments and "skill_name" in context.arguments:
                skill_slug = context.arguments["skill_name"]
            if arg_name in ("path", "resource_path"):
                file_candidates: list[str] = []
                for root in get_all_skill_roots(include_vendor_roots=True):
                    skill_dir = root / skill_slug
                    if skill_dir.exists() and skill_dir.is_dir():
                        for p in sorted(skill_dir.rglob("*")):
                            if p.is_file():
                                rel = str(p.relative_to(skill_dir))
                                if rel.lower().startswith(prefix):
                                    file_candidates.append(rel)
                return file_candidates

        if arg_name in ("pattern", "engine"):
            options = ["graph", "workflow", "swarm", "create_harness", "use_skill"]
            return [o for o in options if o.startswith(prefix)]

        return None


META_TOOLS = ("get_tags", "search", "get_schema", "execute")


def build_proxied_servers() -> list[tuple[str, FastMCP]]:
    """Build proxies for Telnyx, REA, and founder's servers in src/mcp."""
    proxies: list[tuple[str, FastMCP]] = []

    # 1. Telnyx Remote MCP (FR-M2-3.1)
    telnyx_key = os.environ.get("TELNYX_API_KEY")
    if telnyx_key:
        try:
            cfg = MCPConfig(
                mcpServers={
                    "telnyx": RemoteMCPServer(
                        url="https://api.telnyx.com/v2/mcp",
                        transport="http",
                        auth=telnyx_key,
                    )
                }
            )
            telnyx_proxy = create_proxy(cfg, mode="auto")
            telnyx_proxy.add_middleware(
                ResponseCachingMiddleware(
                    call_tool_settings=CallToolSettings(enabled=False),
                    max_item_size=100 * 1024 * 1024,
                )
            )
            proxies.append(("telnyx", telnyx_proxy))
        except Exception as e:
            logger.warning("Failed to build telnyx proxy: %s", e)
    else:
        logger.info("TELNYX_API_KEY not set; skipping telnyx proxy mount")

    # 2. REA stdio proxy (mount only when node binary and built REA node_modules exist)
    try:
        from strands_client.rea_proxy import DEFAULT_REA_DIR, create_rea_proxy

        if shutil.which("node") and (DEFAULT_REA_DIR / "node_modules").exists():
            rea_p = create_rea_proxy()
            if rea_p:
                rea_p.add_middleware(
                    ResponseCachingMiddleware(
                        call_tool_settings=CallToolSettings(enabled=False),
                        max_item_size=100 * 1024 * 1024,
                    )
                )
                proxies.append(("rea", rea_p))
    except Exception as e:
        logger.warning("REA proxy not available: %s", e)

    # 3. Founder's servers in src/mcp
    mcp_dir = Path(__file__).resolve().parents[4] / "src" / "mcp"
    has_node = shutil.which("node") is not None
    if mcp_dir.exists():
        server_dirs = [
            "cagatay_mcp_server",
            "cms-coverage-mcp-server",
            "healthcare-mcp-public",
            "mcp-installer",
            "openapi-mcp",
            "strands_mcp_server",
            "utcp",
        ]
        for sdir_name in server_dirs:
            sdir = mcp_dir / sdir_name
            if not sdir.exists():
                continue
            stdio_cfg: StdioMCPServer | None = None
            py_entry = sdir / "server.py"
            node_server_entry = sdir / "server" / "index.js"
            if py_entry.exists():
                stdio_cfg = StdioMCPServer(
                    command=sys.executable,
                    args=[str(py_entry.resolve())],
                    cwd=str(sdir),
                    keep_alive=False,
                )
            elif has_node and node_server_entry.exists() and (sdir / "server" / "node_modules").exists():
                stdio_cfg = StdioMCPServer(
                    command="node",
                    args=[str(node_server_entry.resolve())],
                    cwd=str(sdir),
                    keep_alive=False,
                )
            if stdio_cfg is not None:
                try:
                    slug = sdir_name.replace("-", "_").replace(".", "_")
                    cfg = MCPConfig(mcpServers={slug: stdio_cfg})
                    stdio_proxy = create_proxy(cfg, mode="auto")
                    stdio_proxy.add_middleware(
                        ResponseCachingMiddleware(
                            call_tool_settings=CallToolSettings(enabled=False),
                            max_item_size=100 * 1024 * 1024,
                        )
                    )
                    proxies.append((slug, stdio_proxy))
                except Exception as e:
                    logger.warning("Failed to mount %s: %s", sdir_name, e)

    return proxies


def build_operations(
    *,
    composition: OperationsComposition,
    max_tool_calls: int | None = DEFAULT_MAX_TOOL_CALLS,
    mask_error_details: bool | None = None,
) -> FastMCP:
    """All Strands tools, Agent Skills resources/prompts, and FastMCPApp workspaces, discoverable through native CodeMode."""
    operations = FastMCP("Strands operations", mask_error_details=mask_error_details)
    operations.add_middleware(ApprovalGate())
    register_catalog_on_operations(operations)
    _register_skill_and_orchestration_prompts(operations)
    _register_completion_handler(operations)

    # Mount proxied servers (Telnyx, REA, founder servers)
    for namespace, proxy in build_proxied_servers():
        try:
            operations.mount(proxy, namespace=namespace)
        except Exception as e:
            logger.warning("Failed to mount %s on operations: %s", namespace, e)

    for domain_app in ALL_APPS:
        operations.add_provider(domain_app)

    register_task_tools(operations)

    # Expose MCP resources (`skill://*/SKILL.md`, `skill://*/_manifest`, `skill://*/*`) and prompts as tools inside CodeMode
    operations.add_transform(ResourcesAsTools(operations))
    operations.add_transform(PromptsAsTools(operations))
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
                    description="List all reusable MCP prompts (including `activate_skill` and `orchestrate_agents`).",
                    tags={"prompts", "skills", "orchestration", "discovery"},
                ),
                "get_prompt": ToolTransformConfig(
                    description="Render an MCP prompt by `name` and optional `arguments` dict.",
                    tags={"prompts", "skills", "orchestration"},
                ),
            }
        )
    )

    operations.add_transform(
        CodeMode(
            discovery_tools=[GetTags(name="get_tags"), Search(), GetSchemas()],
            max_tool_calls=max_tool_calls,
            sandbox_provider=MontySandboxProvider(),
            execute_description=EXECUTE_DESCRIPTION,
        )
    )
    register_codemode_gateway(operations, operations, is_default=True)
    return operations


def build_server(
    *,
    auth: AuthProvider | None = None,
    tasks: TasksExtension | None = None,
    max_tool_calls: int | None = DEFAULT_MAX_TOOL_CALLS,
    mask_error_details: bool | None = None,
    model_factory: Callable[[], Model] | None = None,
) -> FastMCP:
    """Build the model-facing server: `get_tags`, `search`, `get_schema`, `execute`, `generate_prefab_ui`.

    `model_factory` builds the model the server's agents run on (formation nodes and fixtures).
    Each call returns a fresh instance. `None` leaves the SDK default.
    """
    prepare_prefab_sandbox_env()
    server = FastMCP(
        SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS,
        auth=auth,
        providers=[GenerativeUI()],
        mask_error_details=mask_error_details,
        cache_ttl=300,
        cache_scope="private",
    )

    # Register root Money Approval Gate middleware (CAT-115) + FastMCP 4.1.0 performance/connection middlewares
    server.add_middleware(ApprovalGate())
    server.add_middleware(
        ResponseCachingMiddleware(
            call_tool_settings=CallToolSettings(enabled=False),
            max_item_size=100 * 1024 * 1024,
        )
    )
    server.add_middleware(PingMiddleware())
    server.add_middleware(TimingMiddleware())

    _register_completion_handler(server)

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "healthy"})

    @server.custom_route("/ready", methods=["GET"])
    async def ready(_: Request) -> JSONResponse:
        proxied_names = [ns for ns, _ in build_proxied_servers()]
        return JSONResponse({"status": "ready", "mounted_proxies": proxied_names})

    composition = OperationsComposition(
        max_tool_calls=max_tool_calls,
        mask_error_details=mask_error_details,
        load_mcp_proxies=True,
        attach_skill_providers=True,
        model_factory=model_factory,
    )
    fleet = MainOrchestrator(composition=composition)

    @server.custom_route("/v1/moo/route", methods=["POST"])
    async def moo_route(request: Request) -> JSONResponse:
        body: object = await request.json()
        task_str = (
            str(cast(Mapping[str, object], body).get("task", ""))
            if isinstance(body, Mapping)
            else ""
        )
        plan = await fleet.route_and_plan(task_str)
        return JSONResponse(plan.model_dump())

    # `prompt_MoO`: the main agent's one way to put the 14-domain Mixture of Orchestrators to work.
    # Each domain orchestrator receives its own domain-scoped FastMCP CodeMode meta-tools
    # (`get_tags`, `search`, `get_schema`, `execute`) inside its own MCP server (`domain_server.py`),
    # NOT on this root server — so the host agent only ever sees `prompt_MoO` + Prefab UI tools.
    server.add_provider(
        build_moo_app(
            PromptMoO(
                router=fleet.router,
                orchestrators=fleet.domain_orchestrators,
                model_factory=model_factory,
            )
        )
    )

    prefab_skill_dir = SKILLS_DIR / "prefab-design-system"
    if prefab_skill_dir.is_dir():
        server.add_provider(SkillProvider(skill_path=prefab_skill_dir))

    server.add_extension(tasks if tasks is not None else build_tasks_extension())
    server.mount(build_ui_server())
    return server
