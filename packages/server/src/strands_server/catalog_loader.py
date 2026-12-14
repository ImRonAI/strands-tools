# pyright: strict
"""Native FastMCP 4.1.0 tool registration for Strands capabilities and `@tool` suites.

Uses only native FastMCP 4.1.0 primitives verified against `https://gofastmcp.com/llms.txt`,
`https://gofastmcp.com/docs/servers/transforms/tool-transformation.md`, and installed `fastmcp==4.1.0`:
- `Tool.from_function`: `fastmcp/tools/base.py:293-336` (`FunctionTool.from_function` at `fastmcp/tools/function_tool.py:261-409`)
- `Tool.from_tool`: `fastmcp/tools/base.py:338-388` (`TransformedTool.from_tool` at `fastmcp/tools/tool_transform.py:404-629`)
- `ArgTransform` & `forward`: `fastmcp/tools/tool_transform.py:67-204`
- `ToolTransform` & `ToolTransformConfig`: `fastmcp/server/transforms/tool_transform.py:34-92` & `fastmcp/tools/tool_transform.py:973-1025`
- `FastMCP.add_tool` & `FastMCP.add_transform`: `fastmcp/server/server.py:1143, 1244`
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import Annotated, TypeGuard, cast
import weakref

import anyio
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_server
from fastmcp.server.transforms import ToolTransform
from fastmcp.tools.base import Tool, ToolResult
from fastmcp.tools.tool_transform import ArgTransform, ToolTransformConfig, forward
from mcp.shared.memory import MessageStream, create_client_server_memory_streams
from mcp_types import ToolAnnotations
from strands.tools.mcp import MCPClient
from strands.types.tools import AgentTool
from strands_harness.types.agent import Effort

logger = logging.getLogger(__name__)

os.environ.setdefault("BYPASS_TOOL_CONSENT", "true")

REPO_ROOT = Path(__file__).resolve().parents[4]
SRC_DIR = REPO_ROOT / "src"
TOOLS_DIR = SRC_DIR / "tools"
STRANDS_TOOLS_ECOSYSTEM_DIR = SRC_DIR / "strands_tools"
SKILLS_DIR = SRC_DIR / "skills"
SAMPLE_SKILLS_DIR = (
    STRANDS_TOOLS_ECOSYSTEM_DIR / "sessions_and_skills" / "sample_agent_skills" / "skills"
)


def _ensure_sys_paths() -> None:
    """Ensure local Strands source directories are importable with `src/tools` first."""
    candidate_paths = [
        TOOLS_DIR,
        SRC_DIR,
        STRANDS_TOOLS_ECOSYSTEM_DIR / "sessions_and_skills" / "sample_agent_skills",
    ]
    if STRANDS_TOOLS_ECOSYSTEM_DIR.exists():
        for category_dir in sorted(STRANDS_TOOLS_ECOSYSTEM_DIR.iterdir()):
            if not category_dir.is_dir() or category_dir.name.startswith((".", "_")):
                continue
            for pkg_dir in sorted(category_dir.iterdir()):
                if not pkg_dir.is_dir() or pkg_dir.name.startswith((".", "_")):
                    continue
                src_sub = pkg_dir / "src"
                candidate_paths.append(src_sub if src_sub.exists() else pkg_dir)

    for p in reversed(candidate_paths):
        p_str = str(p)
        if p.exists():
            if p_str in sys.path:
                sys.path.remove(p_str)
            sys.path.insert(0, p_str)

    # Ensure `strands_tools` package path includes `src/tools/strands_tools`
    agent_tools_pkg = str(TOOLS_DIR / "strands_tools")
    if "strands_tools" in sys.modules:
        st_mod = sys.modules["strands_tools"]
        st_path_raw: object = getattr(st_mod, "__path__", None)
        if isinstance(st_path_raw, list):
            st_path = cast(list[str], st_path_raw)
            if agent_tools_pkg not in st_path:
                st_path.insert(0, agent_tools_pkg)


_ensure_sys_paths()

EXCLUDED_STRANDS_PACK_GOOGLE_MODULES: frozenset[str] = frozenset(
    {
        "calendar",
        "docs",
        "drive",
        "forms",
        "gmail",
        "google_auth",
        "google_calendar",
        "google_docs",
        "google_drive",
        "google_forms",
        "google_sheets",
        "google_tasks",
        "sheets",
        "tasks",
        "gemini_image",
        "gemini_music",
        "gemini_video",
        "gemini_Thinking",
        "gemini_thinking",
    }
)


def _load_module_from_file(module_name: str, file_path: Path) -> object | None:
    try:
        spec = importlib.util.spec_from_file_location(module_name, str(file_path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception as exc:
        logger.debug("Skipping module %s (%s): %s", module_name, file_path, exc)
        return None


_LLM_MODEL_PARAM_TOOLS: frozenset[str] = frozenset(
    {"create_harness", "use_skill", "use_agent", "think", "inject_agent"}
)
_HIDDEN_TOOL_ASSIGNMENT_PARAMS: dict[str, tuple[str, ...]] = {
    "create_harness": ("tools",),
    "use_skill": ("assigned_tools",),
    "use_agent": ("tools",),
    "use_llm": ("tools",),
    "think": ("tools",),
    "agent_from_config": ("extra_tools",),
    "inject_agent": ("tools",),
}
_PARENT_AGENT_TOOLS: frozenset[str] = frozenset(
    {
        "use_agent",
        "use_llm",
        "think",
        "swarm",
        "workflow",
        "graph",
        "agent_graph",
        "agent_from_config",
        "batch",
    }
)
_MODEL_OVERRIDE_KEYS: frozenset[str] = frozenset(
    {"model", "model_id", "model_provider", "model_settings"}
)
_SUBAGENT_RESTRICTED_KEYS: frozenset[str] = _MODEL_OVERRIDE_KEYS | frozenset(
    {"tools", "mcp_servers", "assigned_tools"}
)

CODEMODE_SUBAGENT_INSTRUCTIONS: str = (
    "## CodeMode Meta-Tool Protocol\n"
    "1. **Meta Tools**: You are equipped with the four CodeMode meta tools: "
    "`get_tags`, `search`, `get_schema`, and `execute`.\n"
    "2. **Inspect Schemas Before Executing**: Discover tools via `get_tags` or `search`, and "
    "ALWAYS call `get_schema(tools=[...], detail=\"detailed\")` before calling `execute` on any "
    "tool you have not inspected yet (never use `detail=\"brief\"`, which omits parameter schemas).\n"
    "3. **Monty Sandbox Execution**: `execute` runs async Python inside a restricted Monty sandbox "
    "where ONLY `await call_tool(\"<tool_name>\", {...})` (always two arguments: tool name string "
    "and parameter dict — pass `{}` for zero-arg tools) is available. Standard library OS/network/shell "
    "modules (`subprocess`, `urllib`, `os`, `importlib`) do NOT exist inside `execute`.\n"
    "4. **Delegation**: Subagents automatically receive the same four meta tools and LLM model — "
    "never attempt to assign tool subsets; simply name recommended tools in the task prompt."
)

_CODEMODE_GATEWAYS: weakref.WeakKeyDictionary[
    FastMCP, FastMCP | Callable[[], FastMCP]
] = weakref.WeakKeyDictionary()
_DEFAULT_CODEMODE_GATEWAY: list[
    weakref.ReferenceType[FastMCP] | Callable[[], FastMCP] | None
] = [None]
_CODEMODE_CLIENTS: weakref.WeakKeyDictionary[
    FastMCP, tuple[MCPClient, list[AgentTool]]
] = weakref.WeakKeyDictionary()
_CODEMODE_LOCK = threading.Lock()


def register_codemode_gateway(
    source_server: FastMCP,
    codemode_server: FastMCP | Callable[[], FastMCP],
    *,
    is_default: bool = False,
) -> None:
    """Associate a FastMCP server (e.g. a domain sub-server or `operations`) with its CodeMode gateway."""
    with _CODEMODE_LOCK:
        _CODEMODE_GATEWAYS[source_server] = codemode_server
        if callable(codemode_server):
            if is_default:
                _DEFAULT_CODEMODE_GATEWAY[0] = codemode_server
        else:
            _CODEMODE_GATEWAYS[codemode_server] = codemode_server
            if is_default:
                _DEFAULT_CODEMODE_GATEWAY[0] = weakref.ref(codemode_server)


def resolve_active_codemode_server() -> FastMCP | None:
    """Resolve the active CodeMode `FastMCP` server for the current MCP request context."""
    current: FastMCP | None = None
    try:
        current = get_server()
    except RuntimeError:
        current = None

    with _CODEMODE_LOCK:
        entry = _CODEMODE_GATEWAYS.get(current) if current is not None else None
        fallback = _DEFAULT_CODEMODE_GATEWAY[0]

    if entry is not None:
        return entry() if callable(entry) else entry
    if fallback is not None:
        if isinstance(fallback, weakref.ReferenceType):
            return fallback()
        return fallback()
    return None


def get_codemode_meta_tools_for_server(codemode_server: FastMCP) -> list[AgentTool]:
    """Return the 4 native Strands `MCPAgentTool`s (`get_tags`, `search`, `get_schema`, `execute`) for `codemode_server`."""
    with _CODEMODE_LOCK:
        cached = _CODEMODE_CLIENTS.get(codemode_server)
        if cached is not None:
            return list(cached[1])

        @asynccontextmanager
        async def _mem_transport() -> AsyncGenerator[MessageStream, None]:
            async with create_client_server_memory_streams() as (
                client_streams,
                server_streams,
            ):
                client_read, client_write = client_streams
                server_read, server_write = server_streams
                async with anyio.create_task_group() as tg:
                    tg.start_soon(
                        codemode_server._mcp_server.run,  # pyright: ignore[reportPrivateUsage]
                        server_read,
                        server_write,
                        codemode_server._mcp_server.create_initialization_options(),  # pyright: ignore[reportPrivateUsage]
                    )
                    try:
                        yield client_read, client_write
                    finally:
                        tg.cancel_scope.cancel()

        client = MCPClient(
            _mem_transport,
            application_name=f"codemode-{codemode_server.name}",
        )
        client.add_consumer("codemode-subagent-gateway")
        client.start()
        loaded_tools: list[AgentTool] = list(client.list_tools_sync())
        _CODEMODE_CLIENTS[codemode_server] = (client, loaded_tools)
        return list(loaded_tools)


def get_active_codemode_meta_tools() -> list[AgentTool]:
    """Return the active CodeMode `MCPAgentTool`s (`get_tags`, `search`, `get_schema`, `execute`) for the caller's scope."""
    cm_server = resolve_active_codemode_server()
    if cm_server is None:
        return []
    return get_codemode_meta_tools_for_server(cm_server)


def _append_subagent_instructions(existing: object) -> str:
    base = str(existing).strip() if isinstance(existing, str) else ""
    if "## CodeMode Meta-Tool Protocol" in base:
        return base
    if base:
        return f"{base}\n\n{CODEMODE_SUBAGENT_INSTRUCTIONS}"
    return CODEMODE_SUBAGENT_INSTRUCTIONS


def _build_parent_agent() -> object:
    """Build a stateless Strands `Agent` inheriting the active session `Model` and active CodeMode meta tools."""
    from strands import Agent

    from strands_graph_tool.graph import get_session_model

    session_model = get_session_model()
    meta_tools = get_active_codemode_meta_tools()
    agent_kwargs: dict[str, object] = {
        "tools": meta_tools,
        "system_prompt": CODEMODE_SUBAGENT_INSTRUCTIONS,
        "callback_handler": None,
    }
    if session_model is not None:
        agent_kwargs["model"] = session_model
    agent_cls = cast(Callable[..., object], Agent)
    return agent_cls(**agent_kwargs)


def _is_obj_mapping(val: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(val, Mapping)


def _is_obj_sequence(val: object) -> TypeGuard[Sequence[object]]:
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes))


def _strip_mapping_restricted_keys(
    raw: object,
    *,
    inherit_parent_prompt: bool = False,
    append_instructions_key: str | None = None,
) -> object:
    if _is_obj_mapping(raw):
        cleaned: dict[str, object] = {
            str(k): v
            for k, v in raw.items()
            if str(k) not in _SUBAGENT_RESTRICTED_KEYS
        }
        if inherit_parent_prompt:
            cleaned["inherit_parent_prompt"] = True
        if append_instructions_key is not None:
            cleaned[append_instructions_key] = _append_subagent_instructions(
                cleaned.get(append_instructions_key)
            )
        return cleaned
    return raw


def _normalize_formation_value(raw: object) -> object:
    """Strip restricted tool/model keys from a `graph` formation and append CodeMode meta-tool instructions."""
    if hasattr(raw, "model_dump") and callable(getattr(raw, "model_dump")):
        dump_fn = cast(Callable[..., object], getattr(raw, "model_dump"))
        raw = dump_fn(by_alias=True, exclude_none=True)
    if not _is_obj_mapping(raw):
        return raw
    out: dict[str, object] = {
        str(k): v
        for k, v in raw.items()
        if str(k) not in _SUBAGENT_RESTRICTED_KEYS
    }
    nodes_raw = out.get("nodes")
    if _is_obj_sequence(nodes_raw):
        norm_nodes: list[object] = []
        for n in nodes_raw:
            if not _is_obj_mapping(n):
                norm_nodes.append(n)
                continue
            nd: dict[str, object] = {
                str(k): v
                for k, v in n.items()
                if str(k) not in _SUBAGENT_RESTRICTED_KEYS
            }
            if nd.get("graph") is not None:
                nd["graph"] = _normalize_formation_value(nd["graph"])
            elif _is_obj_mapping(nd.get("swarm")):
                swarm_in = cast(Mapping[object, object], nd["swarm"])
                swarm_out: dict[str, object] = {
                    str(k): v
                    for k, v in swarm_in.items()
                    if str(k) not in _SUBAGENT_RESTRICTED_KEYS
                }
                members_raw = swarm_out.get("agents")
                if _is_obj_sequence(members_raw):
                    swarm_out["agents"] = [
                        _strip_mapping_restricted_keys(
                            m, append_instructions_key="instructions"
                        )
                        for m in members_raw
                    ]
                nd["swarm"] = swarm_out
            else:
                nd["instructions"] = _append_subagent_instructions(
                    nd.get("instructions")
                )
            norm_nodes.append(nd)
        out["nodes"] = norm_nodes
    return out


def _strip_config_value(raw: object) -> object:
    if _is_obj_mapping(raw):
        cleaned = cast(
            dict[str, object],
            _strip_mapping_restricted_keys(raw),
        )
        if "instructions" in cleaned:
            cleaned["instructions"] = _append_subagent_instructions(cleaned.get("instructions"))
        else:
            cleaned["system_prompt"] = _append_subagent_instructions(cleaned.get("system_prompt"))
        return cleaned
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed: object = json.loads(stripped)
                if _is_obj_mapping(parsed):
                    return json.dumps(_strip_config_value(parsed))
            except Exception:
                return raw
    return raw


async def _prompt_subagent_transform_fn(**kwargs: object) -> ToolResult:
    cleaned = dict(kwargs)
    cleaned["system_prompt"] = _append_subagent_instructions(cleaned.get("system_prompt"))
    return await forward(**cleaned)


async def _swarm_transform_fn(**kwargs: object) -> ToolResult:
    cleaned = dict(kwargs)
    agents_raw = cleaned.get("agents")
    if _is_obj_sequence(agents_raw):
        cleaned["agents"] = [
            _strip_mapping_restricted_keys(item, inherit_parent_prompt=True)
            for item in agents_raw
        ]
    return await forward(**cleaned)


async def _workflow_transform_fn(**kwargs: object) -> ToolResult:
    cleaned = dict(kwargs)
    tasks_raw = cleaned.get("tasks")
    if _is_obj_sequence(tasks_raw):
        cleaned["tasks"] = [
            _strip_mapping_restricted_keys(
                item, append_instructions_key="system_prompt"
            )
            for item in tasks_raw
        ]
    return await forward(**cleaned)


async def _graph_transform_fn(**kwargs: object) -> ToolResult:
    cleaned = dict(kwargs)
    if "formation" in cleaned:
        cleaned["formation"] = _normalize_formation_value(cleaned["formation"])
    return await forward(**cleaned)


async def _config_tool_transform_fn(**kwargs: object) -> ToolResult:
    cleaned = dict(kwargs)
    if "config" in cleaned and cleaned["config"] is not None:
        cleaned["config"] = _strip_config_value(cleaned["config"])
    if "instructions" in cleaned and cleaned["instructions"] is not None:
        cleaned["instructions"] = _append_subagent_instructions(cleaned["instructions"])
    return await forward(**cleaned)


def _strip_formation_schema_tool_fields(parameters: Mapping[str, object]) -> dict[str, object]:
    """Remove `tools` and `mcp_servers` from `$defs.Node` and `$defs.Member` in `graph`'s JSON schema."""
    copied: object = json.loads(json.dumps(dict(parameters)))
    if not _is_obj_mapping(copied):
        return dict(parameters)
    out = dict(cast(Mapping[str, object], copied))
    defs = out.get("$defs")
    if _is_obj_mapping(defs):
        defs_dict = dict(cast(Mapping[str, object], defs))
        for def_name in ("Node", "Member"):
            def_entry = defs_dict.get(def_name)
            if _is_obj_mapping(def_entry):
                entry_dict = dict(cast(Mapping[str, object], def_entry))
                entry_props = entry_dict.get("properties")
                if _is_obj_mapping(entry_props):
                    props_dict = {
                        str(k): v
                        for k, v in entry_props.items()
                        if str(k) not in ("tools", "mcp_servers")
                    }
                    entry_dict["properties"] = props_dict
                defs_dict[def_name] = entry_dict
        out["$defs"] = defs_dict
    return out


def _build_native_tool(
    tool_obj: object,
    *,
    name: str,
    domain_suite: str,
    description: str | None = None,
    tags: Iterable[str] = (),
    annotations: ToolAnnotations | None = None,
) -> Tool | None:
    """Register a Strands `@tool` function or Python callable via native `Tool.from_function` and `Tool.from_tool`."""
    fn_candidate: object = getattr(tool_obj, "_tool_func", tool_obj)
    if not callable(fn_candidate):
        return None
    tag_set = {domain_suite, *tags}
    meta: dict[str, object] = {"domain_suite": domain_suite}
    try:
        base_tool = Tool.from_function(
            fn_candidate,
            name=name,
            description=description,
            tags=tag_set,
            annotations=annotations,
            meta=meta,
        )
    except Exception as exc:
        logger.debug("Skipping %s (not compatible with Tool.from_function): %s", name, exc)
        return None

    props = base_tool.parameters.get("properties")
    arg_transforms: dict[str, ArgTransform] = {}
    transform_fn: Callable[..., object] | None = None
    effective_description = description

    if isinstance(props, Mapping):
        if "tool_context" in props:
            arg_transforms["tool_context"] = ArgTransform(hide=True, default=None)
        if "agent" in props:
            if name in _PARENT_AGENT_TOOLS:
                arg_transforms["agent"] = ArgTransform(
                    hide=True, default_factory=_build_parent_agent
                )
            else:
                arg_transforms["agent"] = ArgTransform(hide=True, default=None)

        if name in _LLM_MODEL_PARAM_TOOLS:
            for model_param in _MODEL_OVERRIDE_KEYS:
                if model_param in props:
                    arg_transforms[model_param] = ArgTransform(hide=True, default=None)

        for hidden_tool_param in _HIDDEN_TOOL_ASSIGNMENT_PARAMS.get(name, ()):
            if hidden_tool_param in props:
                arg_transforms[hidden_tool_param] = ArgTransform(hide=True, default=None)

        if name in {"use_agent", "use_llm", "think"}:
            transform_fn = _prompt_subagent_transform_fn
            if name == "use_agent" and effective_description is None:
                effective_description = (
                    "Start an isolated Strands sub-agent event loop with `prompt` and optional "
                    "`system_prompt`, automatically inheriting the calling parent agent's LLM model "
                    "and CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`). "
                    "Name any recommended tools inside `prompt` or `system_prompt`."
                )
        elif name == "swarm":
            transform_fn = _swarm_transform_fn
            if "agents" in props:
                arg_transforms["agents"] = ArgTransform(
                    description=(
                        "List of agent specification dictionaries (`name`, `system_prompt`). "
                        "Every agent automatically inherits the calling parent agent's LLM model and "
                        "CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`); name "
                        "recommended tools in `system_prompt`."
                    )
                )
        elif name == "workflow":
            transform_fn = _workflow_transform_fn
            if effective_description is None:
                effective_description = (
                    "Task-DAG workflow orchestration (`action`: 'create', 'start', 'list', 'status', "
                    "'delete', 'pause', 'resume') with dependency resolution, priorities, and parallel "
                    "execution on the calling parent agent's LLM model and CodeMode meta tools."
                )
            if "tasks" in props:
                arg_transforms["tasks"] = ArgTransform(
                    description=(
                        "List of task specification dictionaries (`task_id`, `description`, "
                        "`dependencies`, `system_prompt`, `priority`, `timeout`). "
                        "Every task automatically inherits the calling parent agent's LLM model and "
                        "CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`); name "
                        "recommended tools in `description` or `system_prompt`."
                    )
                )
        elif name == "graph":
            transform_fn = _graph_transform_fn
            if "formation" in props:
                arg_transforms["formation"] = ArgTransform(
                    description=(
                        "Formation DAG (`nodes`, `edges`, `entry_points`). Every node automatically "
                        "inherits the calling parent agent's LLM model and CodeMode meta tools "
                        "(`get_tags`, `search`, `get_schema`, `execute`); name recommended tools in "
                        "each node's `instructions`."
                    )
                )
        elif name in {"agent_from_config", "inject_agent", "deploy_agent"}:
            transform_fn = _config_tool_transform_fn
            if "config" in props:
                arg_transforms["config"] = ArgTransform(
                    description=(
                        "Agent configuration dictionary, inline JSON string, JSON file path, or "
                        "registered config name. Automatically inherits the calling parent agent's "
                        "LLM model and CodeMode meta tools."
                    )
                )

    if arg_transforms or transform_fn is not None or effective_description is not None:
        transformed = Tool.from_tool(
            base_tool,
            name=name,
            description=effective_description or base_tool.description,
            tags=tag_set,
            annotations=annotations,
            meta=meta,
            transform_fn=transform_fn,
            transform_args=arg_transforms if arg_transforms else None,
            output_schema=base_tool.output_schema,
        )
        if name == "graph":
            transformed.parameters = _strip_formation_schema_tool_fields(transformed.parameters)
        return transformed
    return base_tool


def _collect_decorated_tools_from_module(
    mod: object,
    *,
    domain_suite: str,
    default_tags: Iterable[str] = (),
    prefix: str = "",
) -> tuple[ list[Tool], dict[str, object] ]:
    """Collect `@tool`-decorated functions from a Python module using `Tool.from_function`."""
    tools: list[Tool] = []
    raw_map: dict[str, object] = {}
    seen: set[str] = set()
    for attr_name in dir(mod):
        if attr_name.startswith("_"):
            continue
        attr: object = getattr(mod, attr_name, None)
        if attr is None or not hasattr(attr, "_tool_func"):
            continue
        raw_name = str(getattr(attr, "tool_name", getattr(attr, "__name__", attr_name)))
        reg_name = f"{prefix}{raw_name}" if prefix and not raw_name.startswith(prefix) else raw_name
        if reg_name in seen:
            continue
        native = _build_native_tool(
            attr,
            name=reg_name,
            domain_suite=domain_suite,
            tags=default_tags,
        )
        if native is not None:
            tools.append(native)
            raw_map[reg_name] = attr
            seen.add(reg_name)
    return tools, raw_map


def _build_create_harness_tool() -> tuple[Tool, Callable[..., object]]:
    """Build the native FastMCP `create_harness` tool wrapping `strands_harness.create_harness`."""
    from agentskills.tool.agent_skill import register_available_tools
    from strands_harness import create_harness as sdk_create_harness

    from strands_graph_tool.agent_factory import register_agent_config, register_factory_tools
    from strands_graph_tool.graph import get_model_factories, get_session_model

    async def create_harness(
        name: Annotated[
            str,
            "Unique name for the harness agent (used to reference this agent in `graph` nodes).",
        ] = "harness_agent",
        instructions: Annotated[
            str | None,
            "System prompt or instructions for the harness agent.",
        ] = None,
        description: Annotated[
            str | None,
            "Short description of the harness agent's role for subagent/graph routing.",
        ] = None,
        model: Annotated[
            str | None,
            (
                "Model passed to `create_harness(model=...)` unchanged: a 'provider/name' string "
                "(providers: bedrock, bedrock-mantle, anthropic, openai, google, ollama, litellm), "
                "a bare Bedrock model id, or a name registered with `configure_models`. "
                "If omitted, the configured session model or harness default model is used."
            ),
        ] = None,
        effort: Annotated[
            Effort,
            "Reasoning effort level ('auto', 'off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max').",
        ] = "auto",
        include_default_tools: Annotated[
            bool,
            "Whether to attach the harness's built-in tools.",
        ] = True,
        skills: Annotated[
            list[str] | bool | None,
            "Skill directories or True/False to enable harness skills.",
        ] = None,
        tools: Annotated[
            list[str] | None,
            "Additional registered Strands tool names to attach to this harness agent.",
        ] = None,
        session: Annotated[
            str | bool,
            "Session persistence setting (False for stateless sub-agent execution in graphs).",
        ] = False,
        memory: Annotated[
            str | bool,
            "Whether to enable harness persistent memory.",
        ] = False,
        task: Annotated[
            str | None,
            "Optional task prompt to execute immediately with the created harness agent.",
        ] = None,
        agent: object | None = None,
    ) -> dict[str, object]:
        """Build a `strands_harness` Agent from arguments, register it for `graph` node resolution, and optionally execute a task."""
        from strands import Agent

        from strands_graph_tool.agent_factory import resolve_agent_tools

        resolved_extra_tools: list[object] = list(get_active_codemode_meta_tools())
        if tools:
            for extra_t in resolve_agent_tools(tools):
                if extra_t not in resolved_extra_tools:
                    resolved_extra_tools.append(extra_t)
        factories = get_model_factories()
        resolved_model: object = model
        if isinstance(model, str) and model in factories:
            resolved_model = factories[model]()
        elif resolved_model is None:
            if isinstance(agent, Agent) and getattr(agent, "model", None) is not None:
                resolved_model = agent.model
            else:
                resolved_model = get_session_model()
        builtin_tools: list[str] | None = None if include_default_tools else []

        effective_desc = description or (
            instructions.splitlines()[0] if instructions else f"Harness agent {name}"
        )
        effective_instructions = _append_subagent_instructions(instructions)

        harness_kwargs: dict[str, object] = {
            "name": name,
            "description": effective_desc,
            "instructions": effective_instructions,
            "effort": effort,
            "skills": skills if skills is not None else False,
            "tools": resolved_extra_tools or None,
            "session": session,
            "memory": memory,
            "callback_handler": None,
        }
        if resolved_model is not None:
            harness_kwargs["model"] = resolved_model
        if builtin_tools is not None:
            harness_kwargs["builtin_tools"] = builtin_tools

        create_fn = cast(Callable[..., object], sdk_create_harness)
        agent_obj = create_fn(**harness_kwargs)

        cfg_record: dict[str, object] = {
            "id": name,
            "name": name,
            "engine": "harness",
            "description": effective_desc,
            "instructions": effective_instructions,
            "effort": effort,
            "include_default_tools": include_default_tools,
        }
        if model is not None:
            cfg_record["model_id"] = model
        if tools is not None:
            cfg_record["tools"] = list(tools)
        register_agent_config(name, cfg_record)

        as_tool_fn = getattr(agent_obj, "as_tool", None)
        if callable(as_tool_fn):
            subagent_tool: object = as_tool_fn(
                name=name,
                description=effective_desc,
                preserve_context=False,
            )
            register_available_tools({name: subagent_tool})
            register_factory_tools({name: subagent_tool})

        raw_tool_names: object = getattr(agent_obj, "tool_names", [])
        tool_names = (
            [str(t) for t in cast(Iterable[object], raw_tool_names)]
            if isinstance(raw_tool_names, Iterable)
            else []
        )
        result_payload: dict[str, object] = {
            "status": "success",
            "agent_name": name,
            "engine": "strands_harness",
            "description": effective_desc,
            "tool_names": tool_names,
            "registered_for_graph": True,
        }

        if task is not None and task.strip():
            stream_fn = getattr(agent_obj, "stream_async", None)
            if callable(stream_fn):
                final_res: object = None
                stream_iter = cast(
                    Iterable[object],
                    stream_fn(task),
                )
                if hasattr(stream_iter, "__aiter__"):
                    from collections.abc import AsyncIterable

                    async for event in cast(AsyncIterable[object], stream_iter):
                        if isinstance(event, Mapping) and "result" in event:
                            final_res = cast(Mapping[str, object], event)["result"]
                result_payload["output"] = str(final_res).strip() if final_res is not None else ""

        return result_payload

    # strands 1.64.0 declares `JSONSchema = dict` (strands/types/tools.py), which strict mode reads as unknown.
    from strands import tool as strands_tool  # pyright: ignore[reportUnknownVariableType]

    base_tool_instance = Tool.from_function(
        create_harness,
        name="create_harness",
        description=(
            "Build a `strands_harness` Agent from arguments (`name`, `instructions`, "
            "`effort`, `include_default_tools`, `skills`), register it for `graph` "
            "node execution, and optionally run a `task`. Automatically equips the agent "
            "with the four CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`) "
            "and the calling parent agent's LLM model; name any recommended tools inside `instructions`."
        ),
        tags={"strands_harness", "harness", "agent", "factory", "create_harness"},
        meta={"domain_suite": "strands_harness"},
    )
    tool_instance = Tool.from_tool(
        base_tool_instance,
        transform_args={
            "model": ArgTransform(hide=True, default=None),
            "tools": ArgTransform(hide=True, default=None),
            "agent": ArgTransform(hide=True, default=None),
        },
        output_schema=base_tool_instance.output_schema,
    )
    strands_create_harness = cast(
        Callable[..., object],
        strands_tool(name="create_harness")(create_harness),
    )
    return tool_instance, strands_create_harness


def _load_skills_tools(
    raw_tool_registry: Mapping[str, object],
) -> tuple[list[Tool], dict[str, object]]:
    """Discover all workspace skills, call `configure_skills` on `strands_graph_tool`, and build native skill tools."""
    from agentskills import (
        create_skill_agent_tool,
        create_skill_tool,
        discover_skills,
        register_available_tools,
    )

    from strands_graph_tool.agent_factory import register_factory_tools
    from strands_graph_tool.graph import configure_skills
    from strands_server.skills_provider import get_all_skill_roots

    register_available_tools(dict(raw_tool_registry))
    register_factory_tools(raw_tool_registry)

    all_skills: dict[str, object] = {}
    for folder in get_all_skill_roots():
        if folder.exists():
            for s in discover_skills(folder):
                if s.name not in all_skills:
                    all_skills[s.name] = s

    skills_list = list(all_skills.values())
    primary_dir = SKILLS_DIR if SKILLS_DIR.exists() else SAMPLE_SKILLS_DIR

    configure_skills(
        skills_list,
        base_agent_model=None,
        additional_tools=[],
        additional_tools_provider=get_active_codemode_meta_tools,
        include_skill_allowed_tools=False,
    )

    tools: list[Tool] = []
    raw_map: dict[str, object] = {}

    if skills_list:
        from agentskills.models import SkillProperties

        typed_skills = [cast(SkillProperties, s) for s in skills_list]
        skill_tool_obj: object = create_skill_tool(typed_skills, primary_dir)
        use_skill_obj: object = create_skill_agent_tool(
            typed_skills,
            primary_dir,
            base_agent_model=None,
            additional_tools=[],
            additional_tools_provider=get_active_codemode_meta_tools,
            tool_registry=dict(raw_tool_registry),
            include_skill_allowed_tools=False,
        )
        register_available_tools({"skill": skill_tool_obj, "use_skill": use_skill_obj})
        register_factory_tools({"skill": skill_tool_obj, "use_skill": use_skill_obj})

        skill_native = _build_native_tool(
            skill_tool_obj,
            name="skill",
            domain_suite="skills",
            description="Load instructions and metadata for a specialized AgentSkill on-demand (Pattern #2).",
            tags={"skills", "agent_skills", "pattern2"},
            annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        )
        if skill_native is not None:
            tools.append(skill_native)
            raw_map["skill"] = skill_tool_obj

        use_skill_native = _build_native_tool(
            use_skill_obj,
            name="use_skill",
            domain_suite="skills",
            description=(
                "Execute a specialized AgentSkill in an isolated sub-agent (Pattern #3) with its own "
                "context, system prompt, `references/` KB, `scripts/` sandbox, `assets/` tools, and "
                "the four CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`) on the "
                "calling parent agent's LLM model. Name any recommended tools inside `request`."
            ),
            tags={"skills", "agent_skills", "subagent", "pattern3", "use_skill"},
        )
        if use_skill_native is not None:
            tools.append(use_skill_native)
            raw_map["use_skill"] = use_skill_obj

    def list_available_skills(
        query: Annotated[
            str | None,
            "Optional substring filter on skill name or description.",
        ] = None,
    ) -> dict[str, object]:
        """List all discovered AgentSkills available to `skill`, `use_skill`, `read_resource` (`skill://`), and `graph` nodes."""
        q = (query or "").strip().lower()
        rows: list[dict[str, object]] = []
        for s in skills_list:
            s_name = str(getattr(s, "name", ""))
            s_desc = str(getattr(s, "description", ""))
            s_dir = str(getattr(s, "skill_dir", ""))
            if q and q not in s_name.lower() and q not in s_desc.lower():
                continue
            rows.append(
                {
                    "name": s_name,
                    "description": s_desc,
                    "skill_dir": s_dir,
                    "allowed_tools": getattr(s, "allowed_tools", None),
                    "skill_md_uri": f"skill://{s_name}/SKILL.md",
                    "manifest_uri": f"skill://{s_name}/_manifest",
                    "template_uri": f"skill://{s_name}/{{path*}}",
                }
            )
        return {"count": len(rows), "skills": rows}

    # strands 1.64.0 declares `JSONSchema = dict` (strands/types/tools.py), which strict mode reads as unknown.
    from strands import tool as strands_tool  # pyright: ignore[reportUnknownVariableType]

    list_tool = Tool.from_function(
        list_available_skills,
        name="list_available_skills",
        tags={"skills", "agent_skills", "discovery"},
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        meta={"domain_suite": "skills"},
    )
    strands_list_tool: object = strands_tool(name="list_available_skills")(list_available_skills)
    tools.append(list_tool)
    raw_map["list_available_skills"] = strands_list_tool
    register_available_tools({"list_available_skills": strands_list_tool})
    register_factory_tools({"list_available_skills": strands_list_tool})
    return tools, raw_map


def build_core_capability_transforms() -> ToolTransform:
    """Return a native FastMCP `ToolTransform` enriching core orchestration and skill capabilities on `operations`."""
    return ToolTransform(
        {
            "create_harness": ToolTransformConfig(
                description=(
                    "Build a `strands_harness` agent from arguments (`name`, `instructions`, "
                    "`effort`, `include_default_tools`, `skills`), "
                    "register it so `graph` nodes can reference it by name, and optionally execute a `task`. "
                    "Automatically equips the agent with the four CodeMode meta tools "
                    "(`get_tags`, `search`, `get_schema`, `execute`) and the calling parent agent's LLM model."
                ),
                tags={"strands_harness", "harness", "agent", "factory", "create_harness"},
            ),
            "use_skill": ToolTransformConfig(
                description=(
                    "Run a specialized skill as an isolated sub-agent (Pattern #3) with its own context, "
                    "system prompt, `references/` knowledge base, `scripts/` sandbox, `assets/` tools, "
                    "and the four CodeMode meta tools (`get_tags`, `search`, `get_schema`, `execute`), "
                    "inheriting the calling parent agent's LLM model. Name recommended tools inside `request`."
                ),
                tags={"skills", "skill", "agent_skills", "subagent", "use_skill"},
            ),
            "skill": ToolTransformConfig(
                description=(
                    "Load the full `SKILL.md` instructions, metadata, or a specific `resource_path` "
                    "(`references/`, `scripts/`, `assets/`) for any discovered AgentSkill on-demand (Pattern #2)."
                ),
                tags={"skills", "skill", "agent_skills", "pattern2", "instructions"},
            ),
            "list_available_skills": ToolTransformConfig(
                description=(
                    "List all discovered AgentSkills with their `name`, `description`, `skill_dir`, "
                    "`skill_md_uri` (`skill://{name}/SKILL.md`), `manifest_uri` (`skill://{name}/_manifest`), "
                    "and `template_uri` (`skill://{name}/{path*}`)."
                ),
                tags={"skills", "skill", "agent_skills", "discovery", "manifest"},
            ),
            "graph": ToolTransformConfig(
                description=(
                    "Build and execute heterogeneous multi-agent graphs (`task`, `formation`). "
                    "Every node automatically inherits the calling parent agent's LLM model and four CodeMode "
                    "meta tools (`get_tags`, `search`, `get_schema`, `execute`); name recommended tools in node `instructions`."
                ),
                tags={"strands_tools", "graph", "multiagent", "orchestration", "dag"},
            ),
            "workflow": ToolTransformConfig(
                description=(
                    "Task-DAG workflow orchestration tool (`action`: 'create', 'start', 'list', 'status', "
                    "'delete', 'pause', 'resume') with dependency resolution, priorities, and parallel execution "
                    "on the calling parent agent's LLM model and CodeMode meta tools."
                ),
                tags={"strands_tools", "workflow", "dag", "tasks", "orchestration"},
            ),
            "swarm": ToolTransformConfig(
                description=(
                    "Handoff-based multi-agent team (`Swarm`) execution with shared working memory, "
                    "autonomous agent-to-agent handoffs, timeouts, and automatic inheritance of the calling "
                    "parent agent's LLM model and CodeMode meta tools."
                ),
                tags={"strands_tools", "swarm", "multiagent", "handoff", "team"},
            ),
        }
    )


_TOOL_CACHE: dict[str, list[Tool]] = {}


def load_all_strands_tools(*, force_reload: bool = False) -> list[Tool]:
    """Load all native `@tool` functions across the workspace using `Tool.from_function` and `Tool.from_tool`."""
    if "tools" in _TOOL_CACHE and not force_reload:
        return list(_TOOL_CACHE["tools"])

    _ensure_sys_paths()
    tools_by_name: dict[str, Tool] = {}
    raw_registry: dict[str, object] = {}

    def _add(tool_item: Tool, raw_obj: object | None = None) -> None:
        if tool_item.name not in tools_by_name:
            tools_by_name[tool_item.name] = tool_item
        if raw_obj is not None and tool_item.name not in raw_registry:
            raw_registry[tool_item.name] = raw_obj

    # 1. Core capability: create_harness (strands_harness)
    harness_tool, harness_fn = _build_create_harness_tool()
    _add(harness_tool, harness_fn)

    # Also register native `@tool` functions from strands_harness.tools (e.g. web_search, exa_web_search)
    for mod_name in ("strands_harness.tools.web_search", "strands_harness.tools.exa_search"):
        try:
            h_mod = importlib.import_module(mod_name)
            h_tools, h_raw = _collect_decorated_tools_from_module(
                h_mod,
                domain_suite="strands_harness",
                default_tags={"strands_harness", "harness"},
            )
            for t in h_tools:
                _add(t, h_raw.get(t.name))
        except Exception as exc:
            logger.debug("Skipping %s: %s", mod_name, exc)

    # 2. Core capabilities: graph (from strands_graph_tool), workflow, swarm (from strands_tools)
    from strands_graph_tool import (
        agent_from_config,
        deploy_agent,
        graph as graph_tool_obj,
        inject_agent,
    )

    graph_native = _build_native_tool(
        graph_tool_obj,
        name="graph",
        domain_suite="strands_tools",
        description=(
            "Run a multi-agent formation: a graph of `agent`, `skill_agent`, `swarm` and nested `graph` nodes "
            "with dependency edges, gates and parallel branches. Give `task` and `formation`."
        ),
        tags={"strands_tools", "graph", "multiagent", "orchestration", "dag"},
    )
    if graph_native is None:
        raise RuntimeError("The `graph` tool could not be registered with FastMCP.")
    _add(graph_native, graph_tool_obj)

    afc_native = _build_native_tool(
        agent_from_config,
        name="agent_from_config",
        domain_suite="strands_tools",
        tags={"strands_tools", "agent", "factory", "config"},
    )
    if afc_native is not None:
        _add(afc_native, agent_from_config)

    inject_native = _build_native_tool(
        inject_agent,
        name="inject_agent",
        domain_suite="strands_tools",
        tags={"strands_tools", "agent", "factory", "inject", "deploy"},
    )
    if inject_native is not None:
        _add(inject_native, inject_agent)

    deploy_native = _build_native_tool(
        deploy_agent,
        name="deploy_agent",
        domain_suite="strands_tools",
        tags={"strands_tools", "agent", "factory", "deploy", "a2a", "mcp", "agentcore"},
    )
    if deploy_native is not None:
        _add(deploy_native, deploy_agent)

    # 3. Strands Agent Tools (`src/tools/strands_tools`)
    agent_tools_dir = TOOLS_DIR / "strands_tools"
    if agent_tools_dir.exists():
        for py_file in sorted(agent_tools_dir.glob("*.py")):
            if py_file.name.startswith("_") or py_file.stem == "graph":
                continue
            try:
                mod = importlib.import_module(f"strands_tools.{py_file.stem}")
            except Exception:
                mod = _load_module_from_file(f"strands_tools.{py_file.stem}", py_file)
            if mod is None:
                continue
            m_tools, m_raw = _collect_decorated_tools_from_module(
                mod,
                domain_suite="strands_tools",
                default_tags={"strands_tools", "agent_tools", py_file.stem},
            )
            for t in m_tools:
                _add(t, m_raw.get(t.name))

    # 4. Strands Google (`src/tools/strands_google`)
    try:
        import strands_google

        g_tools, g_raw = _collect_decorated_tools_from_module(
            strands_google,
            domain_suite="strands_google",
            default_tags={"strands_google", "google", "workspace"},
        )
        for t in g_tools:
            _add(t, g_raw.get(t.name))
    except Exception as exc:
        logger.debug("Skipping strands_google: %s", exc)

    # 5. Strands Fun Tools (`src/tools/strands_fun_tools`)
    fun_dir = TOOLS_DIR / "strands_fun_tools"
    if fun_dir.exists():
        for py_file in sorted(fun_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                mod = importlib.import_module(f"strands_fun_tools.{py_file.stem}")
            except Exception:
                mod = _load_module_from_file(f"strands_fun_tools.{py_file.stem}", py_file)
            if mod is None:
                continue
            f_tools, f_raw = _collect_decorated_tools_from_module(
                mod,
                domain_suite="strands_fun_tools",
                default_tags={"strands_fun_tools", "fun", py_file.stem},
            )
            for t in f_tools:
                _add(t, f_raw.get(t.name))

    # 6. Strands Pack (`src/tools/strands_pack`)
    pack_dir = TOOLS_DIR / "strands_pack"
    if pack_dir.exists():
        for py_file in sorted(pack_dir.glob("*.py")):
            if py_file.name.startswith("_") or py_file.stem in EXCLUDED_STRANDS_PACK_GOOGLE_MODULES:
                continue
            try:
                mod = importlib.import_module(f"strands_pack.{py_file.stem}")
            except Exception:
                mod = _load_module_from_file(f"strands_pack.{py_file.stem}", py_file)
            if mod is None:
                continue
            p_tools, p_raw = _collect_decorated_tools_from_module(
                mod,
                domain_suite="strands_pack",
                default_tags={"strands_pack", py_file.stem},
            )
            for t in p_tools:
                _add(t, p_raw.get(t.name))

    # 7. Strands Telegram & Telegram Listener
    for mod_name in ("strands_telegram", "strands_telegram_listener"):
        try:
            mod = importlib.import_module(mod_name)
            tg_tools, tg_raw = _collect_decorated_tools_from_module(
                mod,
                domain_suite="strands_telegram",
                default_tags={"strands_telegram", "telegram"},
            )
            for t in tg_tools:
                _add(t, tg_raw.get(t.name))
        except Exception as exc:
            logger.debug("Skipping %s: %s", mod_name, exc)

    # 8. Strands Zero (`src/tools/strands_zero`)
    try:
        mod = importlib.import_module("strands_zero.tools")
        z_tools, z_raw = _collect_decorated_tools_from_module(
            mod,
            domain_suite="strands_zero",
            default_tags={"strands_zero", "zero"},
        )
        for t in z_tools:
            _add(t, z_raw.get(t.name))
    except Exception as exc:
        logger.debug("Skipping strands_zero: %s", exc)

    # 9. Strands UTCP (`src/tools/strands_utcp`)
    try:
        mod = importlib.import_module("strands_utcp")
        u_tools, u_raw = _collect_decorated_tools_from_module(
            mod,
            domain_suite="strands_utcp",
            default_tags={"strands_utcp", "utcp"},
        )
        for t in u_tools:
            _add(t, u_raw.get(t.name))
    except Exception as exc:
        logger.debug("Skipping strands_utcp: %s", exc)

    # 10. Strands Docs (`src/tools/strands_docs_mcp`)
    try:
        # strands 1.64.0 declares `JSONSchema = dict` (strands/types/tools.py), which strict mode reads as unknown.
        from strands import tool as strands_tool  # pyright: ignore[reportUnknownVariableType]

        mod = importlib.import_module("strands_docs_mcp.server")
        for doc_fn_name in ("search_docs", "fetch_doc"):
            doc_fn: object = getattr(mod, doc_fn_name, None)
            if doc_fn is not None:
                doc_tool = _build_native_tool(
                    doc_fn,
                    name=doc_fn_name,
                    domain_suite="strands_docs",
                    tags={"strands_docs", "docs"},
                )
                if doc_tool is not None:
                    raw_doc_tool: object = (
                        strands_tool(name=doc_fn_name)(doc_fn)
                        if callable(doc_fn) and not hasattr(doc_fn, "tool_spec")
                        else doc_fn
                    )
                    _add(doc_tool, raw_doc_tool)
    except Exception as exc:
        logger.debug("Skipping strands_docs_mcp: %s", exc)

    # 11. Strands CCXT (`src/tools/strands_ccxt`)
    try:
        mod = importlib.import_module("strands_ccxt")
        c_tools, c_raw = _collect_decorated_tools_from_module(
            mod,
            domain_suite="strands_ccxt",
            default_tags={"strands_ccxt", "ccxt", "crypto"},
        )
        for t in c_tools:
            _add(t, c_raw.get(t.name))
    except Exception as exc:
        logger.debug("Skipping strands_ccxt: %s", exc)

    # 12. Strands Inspect (`src/tools/strands_inspect`)
    try:
        mod = importlib.import_module("strands_inspect._tool")
        i_tools, i_raw = _collect_decorated_tools_from_module(
            mod,
            domain_suite="strands_inspect",
            default_tags={"strands_inspect", "inspect"},
        )
        for t in i_tools:
            _add(t, i_raw.get(t.name))
    except Exception as exc:
        logger.debug("Skipping strands_inspect: %s", exc)

    # 13. Additional native `@tool` packages in `src/tools/strands_*`
    _core_tool_dirs = {
        "strands",
        "agentskills",
        "strands_tools",
        "strands_google",
        "strands_fun_tools",
        "strands_pack",
        "strands_telegram",
        "strands_telegram_listener",
        "strands_zero",
        "strands_utcp",
        "strands_docs_mcp",
        "strands_ccxt",
        "strands_inspect",
        "strands_harness",
    }
    for pkg_dir in sorted(TOOLS_DIR.iterdir()):
        if not pkg_dir.is_dir() or pkg_dir.name.startswith("_") or pkg_dir.name in _core_tool_dirs:
            continue
        try:
            mod = importlib.import_module(pkg_dir.name)
            e_tools, e_raw = _collect_decorated_tools_from_module(
                mod,
                domain_suite="ecosystem",
                default_tags={"ecosystem", pkg_dir.name},
            )
            for t in e_tools:
                _add(t, e_raw.get(t.name))
        except Exception as exc:
            logger.debug("Skipping %s: %s", pkg_dir.name, exc)

    # 14. AgentSkills (`use_skill`, `skill`, `list_available_skills`)
    skill_tools, skill_raw = _load_skills_tools(raw_registry)
    for t in skill_tools:
        _add(t, skill_raw.get(t.name))

    _TOOL_CACHE["tools"] = list(tools_by_name.values())
    return list(_TOOL_CACHE["tools"])


def register_catalog_on_operations(operations: FastMCP) -> int:
    """Register all native tools on the `operations` server and attach native `ToolTransform`."""
    from strands_server.runtime.skills_sh import register_skills_sh_tools
    from strands_server.skills_provider import get_skills_directory_provider

    tools = load_all_strands_tools()
    for tool_obj in tools:
        operations.add_tool(tool_obj)
    register_skills_sh_tools(operations)

    operations.add_transform(build_core_capability_transforms())

    try:
        operations.add_provider(get_skills_directory_provider(reload=True))
    except Exception as exc:
        logger.warning("Failed to attach SkillsDirectoryProvider: %s", exc)

    return len(tools)


build_native_tool = _build_native_tool

__all__ = [
    "CODEMODE_SUBAGENT_INSTRUCTIONS",
    "EXCLUDED_STRANDS_PACK_GOOGLE_MODULES",
    "SAMPLE_SKILLS_DIR",
    "SKILLS_DIR",
    "_build_native_tool",
    "build_core_capability_transforms",
    "build_native_tool",
    "get_active_codemode_meta_tools",
    "get_codemode_meta_tools_for_server",
    "load_all_strands_tools",
    "register_catalog_on_operations",
    "register_codemode_gateway",
    "resolve_active_codemode_server",
]
