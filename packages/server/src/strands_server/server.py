# pyright: strict
"""Root FastMCP 4.1.0 Server for Strands Tools & 14-Domain Mixture of Orchestrators.

Built verbatim from the FastMCP 4 documentation (`https://gofastmcp.com/llms.txt`):
- Declarative `FastMCP(...)` with `providers=[...]`, `middleware=[...]`, `cache_ttl`, and `cache_scope`.
- Root model-visible surface is strictly lean (8 tools):
  1. `prompt_MoO` (`FastMCPApp("strands-moo")`; its 4 backend tools declare `visibility=["app"]`).
  2. `generate_prefab_ui` + `search_prefab_components` (`GenerativeUI()`).
  3. `show_places`, `show_places_map`, `show_weather`, `show_comparison`, `show_comparison_profiles`
     (mounted via `build_ui_server()`, plus custom HTML map resource `ui://strands-ui/places-map.html`).
- Root `skill://` resources (`prefab-design-system`, `strands-server-navigation`) via `SkillProvider`.
- All 320+ Strands tools, 14 domain CodeMode gateways (`get_tags`, `search`, `get_schema`, `execute`),
  baseline `skills.sh` tools (`skills_find`, `skills_audit`, `skills_add`, `skills_create`, `skills_edit`),
  dynamic `SkillsDirectoryProvider(reload=True)`, and domain MCP proxies live inside `OperationsComposition`
  and each domain orchestrator's isolated stdio MCP server (`strands_server.domain_server`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import os
from pathlib import Path
import shutil
import sys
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

from fastmcp import FastMCP
from fastmcp.apps.generative import GenerativeUI
from fastmcp.mcp_config import MCPConfig, RemoteMCPServer, StdioMCPServer
from fastmcp.server import create_proxy
from fastmcp.server.auth import AuthProvider
from fastmcp.server.middleware.caching import CallToolSettings, ResponseCachingMiddleware
from fastmcp.server.middleware.ping import PingMiddleware
from fastmcp.server.middleware.timing import TimingMiddleware
from fastmcp.server.providers.base import Provider
from fastmcp.server.providers.skills import SkillProvider
from fastmcp_tasks import TasksExtension
from starlette.requests import Request
from starlette.responses import JSONResponse
from strands.models.model import Model

from strands_server.apps.moo import build_moo_app
from strands_server.catalog_loader import SKILLS_DIR
from strands_server.operations import OperationsComposition
from strands_server.orchestrator.main_orchestrator import MainOrchestrator
from strands_server.orchestrator.prompt_moo import PromptMoO
from strands_server.runtime.approval_gate import ApprovalGate
from strands_server.runtime.sandbox import prepare_prefab_sandbox_env
from strands_server.runtime.tasks import build_tasks_extension
from strands_server.ui_components import build_ui_server

SERVER_NAME = "Strands Tools MCP"
SERVER_VERSION = "0.1.0"
DEFAULT_MAX_TOOL_CALLS: int | None = None
META_TOOLS = ("get_tags", "search", "get_schema", "execute")
ROOT_SKILLS = ("prefab-design-system", "strands-server-navigation")
logger = logging.getLogger(__name__)

SERVER_INSTRUCTIONS = """Strands Tools & Agent Factory MCP Server (FastMCP 4.1.0 + 14-Domain Mixture of Orchestrators + Host-Adaptive Prefab UI).

You are the Main Orchestrator for this MCP server. You do NOT call low-level domain tools directly — you prompt the Mixture of Orchestrators (`prompt_MoO`) and render interactive Generative UI for the user as results stream in and complete.

## 1. Prompting the Mixture of Orchestrators (`prompt_MoO`)
All Strands tools, 14 operational domains (`gov`, `devops`, `sec`, `device`, `research`, `bio`, `care`, `work`, `art`, `fin`, `omni`, `data`, `store`, `mem`), dynamic `skills.sh` Agent Skills (`skill://`), MCP proxies, and multi-agent formations are executed by domain-scoped orchestrators via `prompt_MoO`.
Each selected domain orchestrator receives its own engineered prompt, domain-scoped FastMCP CodeMode meta-tools (`<domain>_get_tags`, `<domain>_search`, `<domain>_get_schema`, `<domain>_execute`), baseline `skills.sh` tools (`skills_find`, `skills_audit`, `skills_add`, `skills_create`, `skills_edit`), and operating instructions, and executes concurrently or sequentially via Strands `Graph`.

Use `prompt_MoO` for any task requiring research, clinical/CMS/care data, bioinformatics, finance, code/devops, workspace automation, or multi-domain execution:
- Start a run (non-blocking): `prompt_MoO(prompt="...")` — returns immediately with `run_id` and `status: planning` while the Decision API (`StrandsDeciderRouter`) and Prompt Agent stream the concurrent/sequential execution plan asynchronously into the Plan & Confirmation view. Once planning completes (`status: awaiting_approval`), the user clicks Approve in that view and every selected orchestrator receives its engineered prompt and executes via Strands `Graph.stream_async` while streaming live progress and results into the view.
- Stream/check progress or read outputs: `prompt_MoO(run_id="...")` — returns live planning progress (Decider + Prompt Agent), live per-orchestrator status/tool calls/streaming output while running, and full completed orchestrator outputs once finished.
- Request plan revisions or follow-up work (non-blocking): `prompt_MoO(run_id="...", feedback="...")` — returns immediately with `status: planning` while the same Prompt Agent session streams a revised or follow-up plan (which again requires user approval).

## 2. Generative UI & Curated Host-Adaptive Components (`show_places`, `show_places_map`, `show_weather`, `show_comparison`, `show_comparison_profiles`, `generate_prefab_ui`, `search_prefab_components`)
As orchestrator results arrive from `prompt_MoO` (incrementally while running and when completed), present structured, visual, interactive views directly in the user's interface instead of dumping walls of prose:
- Always prefer the curated root UI tools over free-form `generate_prefab_ui` whenever presenting interactive option sets, comparisons, maps, or weather:
  - Interactive option cards & shortlist grid (`show_places`): use for any comparable set of options or entities (e.g., products, contacts, vendors, software plans, businesses, healthcare providers, or facilities). Renders host-adaptive cards with actions (`Website`, `Call`, `Directions`, `Ask agent`/`Book`), expandable `Details`, and a Shortlist bookmark tray with `Compare (n)` to drive rich interactive follow-ups.
  - Interactive maps with pinned locations (`show_places_map`): renders a MapLibre GL + OpenFreeMap vector map (`ui://strands-ui/places-map.html`) with numbered pins, interactive hover cards with working host actions, and a synced side list. Every pinned place requires `latitude` and `longitude` — if you only have a ZIP code or street address, gather coordinates (e.g. via `prompt_MoO`) before calling `show_places_map`. Never pass Google Places API results to `show_places_map`.
  - Weather & forecasts (`show_weather`): server-side Google Weather API + Geocoding card (defaults to `units="imperial"` for °F and mph).
  - 3-level interactive comparison flow for any options (products, contacts, plans, vendors, providers, locations): `show_comparison` (Level-1 side-by-side table with `.sx-best` highlights, source links, and selectable `SuggestedField` chips) → `show_comparison_profiles` (Level-2/Level-3 rich profiles with fit-score `Ring`, strengths, watch-outs, key facts, and per-section/per-profile `Dig deeper` actions).
- For dashboards, reports, calculators, tables, charts, or any custom interactive UI built with `generate_prefab_ui` (and `search_prefab_components`), read the MCP resources `skill://prefab-design-system/assets/house.css` and `skill://prefab-design-system/SKILL.md` when available, pass `data={"house_css": ...}`, and apply `PrefabApp(css=[data["house_css"]])` so every component inherits the host workspace's colors, fonts, radii, and light/dark theme.
"""


def _with_proxy_caching(proxy: FastMCP) -> FastMCP:
    proxy.add_middleware(
        ResponseCachingMiddleware(
            call_tool_settings=CallToolSettings(enabled=False),
            max_item_size=100 * 1024 * 1024,
        )
    )
    return proxy


def build_proxied_servers() -> list[tuple[str, FastMCP]]:
    """Build native FastMCP proxies (`create_proxy`) for Telnyx, REA, and local `src/mcp` servers."""
    proxies: list[tuple[str, FastMCP]] = []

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
            proxies.append(("telnyx", _with_proxy_caching(create_proxy(cfg))))
        except Exception as exc:
            logger.warning("Failed to build telnyx proxy: %s", exc)

    try:
        from strands_client.rea_proxy import DEFAULT_REA_DIR, create_rea_proxy

        if shutil.which("node") and (DEFAULT_REA_DIR / "node_modules").exists():
            rea_proxy = create_rea_proxy()
            proxies.append(("rea", _with_proxy_caching(rea_proxy)))
    except Exception as exc:
        logger.warning("REA proxy not available: %s", exc)

    mcp_dir = _REPO_ROOT / "src" / "mcp"
    has_node = shutil.which("node") is not None
    if mcp_dir.exists():
        for sdir_name in (
            "cagatay_mcp_server",
            "cms-coverage-mcp-server",
            "healthcare-mcp-public",
            "mcp-installer",
            "openapi-mcp",
            "strands_mcp_server",
            "utcp",
        ):
            sdir = mcp_dir / sdir_name
            if not sdir.exists():
                continue
            stdio_cfg: StdioMCPServer | None = None
            py_entry = sdir / "server.py"
            node_entry = sdir / "server" / "index.js"
            if py_entry.exists():
                stdio_cfg = StdioMCPServer(
                    command=sys.executable,
                    args=[str(py_entry.resolve())],
                    cwd=str(sdir),
                    keep_alive=False,
                )
            elif has_node and node_entry.exists() and (sdir / "server" / "node_modules").exists():
                stdio_cfg = StdioMCPServer(
                    command="node",
                    args=[str(node_entry.resolve())],
                    cwd=str(sdir),
                    keep_alive=False,
                )
            if stdio_cfg is not None:
                try:
                    slug = sdir_name.replace("-", "_").replace(".", "_")
                    cfg = MCPConfig(mcpServers={slug: stdio_cfg})
                    proxies.append((slug, _with_proxy_caching(create_proxy(cfg))))
                except Exception as exc:
                    logger.warning("Failed to mount %s: %s", sdir_name, exc)

    return proxies


def build_operations(
    *,
    composition: OperationsComposition,
    max_tool_calls: int | None = DEFAULT_MAX_TOOL_CALLS,
    mask_error_details: bool | None = None,
) -> FastMCP:
    """Return the unified 14-domain CodeMode operations server owned by `composition`."""
    _ = (max_tool_calls, mask_error_details)
    return composition.operations


def build_server(
    *,
    auth: AuthProvider | None = None,
    tasks: TasksExtension | None = None,
    max_tool_calls: int | None = DEFAULT_MAX_TOOL_CALLS,
    mask_error_details: bool | None = None,
    model_factory: Callable[[], Model] | None = None,
) -> FastMCP:
    """Build the lean root FastMCP 4.1.0 server: `prompt_MoO` + Prefab Generative & Curated UI."""
    prepare_prefab_sandbox_env()

    composition = OperationsComposition(
        max_tool_calls=max_tool_calls,
        mask_error_details=mask_error_details,
        load_mcp_proxies=True,
        attach_skill_providers=True,
        model_factory=model_factory,
    )
    fleet = MainOrchestrator(composition=composition)
    moo_app = build_moo_app(
        PromptMoO(
            router=fleet.router,
            orchestrators=fleet.domain_orchestrators,
            model_factory=model_factory,
        )
    )

    root_providers: list[Provider] = [GenerativeUI(), moo_app]
    for skill_slug in ROOT_SKILLS:
        skill_dir = SKILLS_DIR / skill_slug
        if skill_dir.is_dir():
            root_providers.append(SkillProvider(skill_path=skill_dir))

    server = FastMCP(
        SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS,
        version=SERVER_VERSION,
        auth=auth,
        providers=root_providers,
        middleware=[
            ApprovalGate(),
            ResponseCachingMiddleware(
                call_tool_settings=CallToolSettings(enabled=False),
                max_item_size=100 * 1024 * 1024,
            ),
            PingMiddleware(),
            TimingMiddleware(),
        ],
        mask_error_details=mask_error_details,
        cache_ttl=300,
        cache_scope="private",
    )

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "healthy", "service": SERVER_NAME, "version": SERVER_VERSION})

    @server.custom_route("/ready", methods=["GET"])
    async def ready(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ready", "mounted_proxies": list(composition.mounted_proxies)})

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

    server.add_extension(tasks if tasks is not None else build_tasks_extension())
    server.mount(build_ui_server())
    return server


__all__ = [
    "DEFAULT_MAX_TOOL_CALLS",
    "META_TOOLS",
    "ROOT_SKILLS",
    "SERVER_INSTRUCTIONS",
    "SERVER_NAME",
    "SERVER_VERSION",
    "build_operations",
    "build_proxied_servers",
    "build_server",
]
