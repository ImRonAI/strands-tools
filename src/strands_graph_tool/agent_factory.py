# pyright: strict
"""Grounded JSON/Dict Agent & Subagent Factory and Strands Tool (`agent_from_config`).

Supports creating Strands `Agent` instances, `_AgentAsTool` (`Agent.as_tool()`) subagent tools,
and `strands.multiagent.spec.Preset` specifications from JSON files, JSON strings, Python `dict`s,
or registered config names.

Grounded in:
1. `strands_harness.config.harness_agent_kwargs_from_config` + `strands_harness.agent.create_harness`
2. `strands.experimental.agent_config.AgentConfig` + `config_to_agent`
3. `strands.agent.Agent.as_tool()` (`_AgentAsTool`)
4. `strands.multiagent.spec.Preset` & `AgentSpec`
5. `agentskills.tool.agent_skill` (`use_skill` Pattern #3 isolated skill sub-agent tool)
6. `strands.models.gemini_interactions.GeminiInteractionsModel` + `ModelRouter`
   (`gemini-4-argon` -> `gemini-3.8-flash` -> `gemini-3.5-flash-lite`)
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from pathlib import Path
from typing import Literal, TypeGuard, cast

from pydantic import BaseModel
from strands import Agent, tool
from strands.models import Model, ModelRouter
from strands.models.gemini_interactions import GeminiInteractionsModel
from strands.multiagent.spec import Preset
from strands_harness import defaults as harness_defaults
from strands_harness.models import resolve_model
from strands_harness.types.agent import Effort

ConfigDict = dict[str, object]
ConfigMapping = Mapping[str, object]
GeminiToolSpec = str | Mapping[str, object] | BaseModel
XaiToolSpec = str | Mapping[str, object]
ModelFactory = Callable[[], Model | ModelRouter | object]


def is_config_mapping(val: object) -> TypeGuard[ConfigMapping]:
    """Narrow an arbitrary object to `Mapping[str, object]`."""
    return isinstance(val, Mapping)


def is_object_sequence(val: object) -> TypeGuard[Sequence[object]]:
    """Narrow an arbitrary object to a non-string `Sequence[object]`."""
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes))


def coerce_gemini_tools(raw: object) -> list[GeminiToolSpec] | None:
    """Coerce a raw gemini_tools sequence into a typed `list[GeminiToolSpec]`."""
    if not is_object_sequence(raw):
        return None
    result: list[GeminiToolSpec] = []
    for item in raw:
        if isinstance(item, (str, BaseModel)):
            result.append(item)
        elif is_config_mapping(item):
            result.append(dict(item))
    return result


def coerce_xai_tools(raw: object) -> list[XaiToolSpec] | None:
    """Coerce a raw xai_tools sequence into a typed `list[XaiToolSpec]`."""
    if not is_object_sequence(raw):
        return None
    result: list[XaiToolSpec] = []
    for item in raw:
        if isinstance(item, str):
            result.append(item)
        elif is_config_mapping(item):
            result.append(dict(item))
    return result

# Registered named JSON/dict agent configurations for reuse across tools and formations
_REGISTERED_AGENT_CONFIGS: dict[str, tuple[ConfigDict, Path | None]] = {}
_NAMESPACED_AGENT_CONFIGS: dict[str, dict[str, tuple[ConfigDict, Path | None]]] = {
    "default": _REGISTERED_AGENT_CONFIGS,
}
_FACTORY_TOOL_REGISTRY: dict[str, object] = {}


def _sanitize_identifier(raw: str, *, field_name: str = "identifier") -> str:
    """Validate and normalize an identifier (agent name or namespace) to prevent path traversal."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned or "\x00" in cleaned:
        raise ValueError(
            f"Invalid {field_name} '{raw}': path separators and '..' are not allowed."
        )
    if not re.fullmatch(r"[A-Za-z0-9._-]+", cleaned):
        raise ValueError(
            f"Invalid {field_name} '{raw}': only alphanumeric characters, '.', '_', and '-' are allowed."
        )
    return cleaned


def _get_namespace_store(namespace: str = "default") -> dict[str, tuple[ConfigDict, Path | None]]:
    """Return the isolated in-memory config dictionary for the given namespace."""
    ns = _sanitize_identifier(namespace or "default", field_name="namespace")
    if ns not in _NAMESPACED_AGENT_CONFIGS:
        _NAMESPACED_AGENT_CONFIGS[ns] = {}
    return _NAMESPACED_AGENT_CONFIGS[ns]


def _get_persistent_config_root() -> Path:
    """Return the root directory for persisted namespaced agent configurations."""
    env_dir = os.environ.get("STRANDS_AGENT_CONFIG_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".strands" / "agents").resolve()


def _persistent_config_path(name: str, namespace: str = "default") -> Path:
    """Return the path-containment-verified file path for a persisted agent config."""
    root = _get_persistent_config_root()
    ns = _sanitize_identifier(namespace or "default", field_name="namespace")
    safe_name = _sanitize_identifier(name, field_name="agent name")
    target = (root / ns / f"{safe_name}.json").resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Persistent config path '{target}' escapes root '{root}'.")
    return target


def _atomic_write_text(target: Path, content: str) -> None:
    """Atomically write UTF-8 text to `target` using a temporary sibling file and `os.replace`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def register_factory_tools(tools: Mapping[str, object]) -> None:
    """Register tool objects by name for resolution in `agent_from_config` and `graph` nodes."""
    for name, tool_obj in tools.items():
        _FACTORY_TOOL_REGISTRY[str(name)] = tool_obj
    try:
        from agentskills.tool.agent_skill import register_available_tools

        register_available_tools(dict(tools))
    except Exception:
        pass


def get_factory_tool(name: str) -> object | None:
    """Return a registered tool object by name if present."""
    return _FACTORY_TOOL_REGISTRY.get(name.strip())

_HARNESS_SPECIFIC_KEYS: frozenset[str] = frozenset(
    {
        "skills",
        "workspace",
        "prompt_mode",
        "extra_prompt",
        "include_default_tools",
        "builtin_tools",
        "builtinTools",
        "mcp_servers",
        "mcpServers",
        "memory",
        "memoryStores",
        "subagent",
        "session",
        "plugins",
        "builtinPlugins",
        "interventions",
        "hooks",
        "context_manager",
        "contextManager",
        "conversation_manager",
        "max_Concurrency",
        "max_concurrency",
    }
)


def register_agent_config(
    name: str,
    config: str | Path | ConfigMapping,
    *,
    base_path: Path | None = None,
    namespace: str = "default",
    persist: bool = False,
) -> ConfigDict:
    """Register a named JSON/dict agent configuration for use in subagents and multi-agent formations."""
    key = _sanitize_identifier(name, field_name="agent name")
    store = _get_namespace_store(namespace)
    cfg_dict, resolved_base = load_agent_config_dict(
        config,
        base_path=base_path,
        namespace=namespace,
    )
    cfg_dict.setdefault("name", key)
    store[key] = (dict(cfg_dict), resolved_base)
    if persist:
        p_path = _persistent_config_path(key, namespace=namespace)
        _atomic_write_text(p_path, json.dumps(cfg_dict, indent=2) + "\n")
    return dict(cfg_dict)


def get_agent_config(name: str, *, namespace: str = "default") -> ConfigDict | None:
    """Retrieve a copy of a registered agent configuration by name within `namespace`."""
    key = name.strip()
    if not key:
        return None
    store = _get_namespace_store(namespace)
    entry = store.get(key)
    if entry is not None:
        return dict(entry[0])
    try:
        p_path = _persistent_config_path(key, namespace=namespace)
        if p_path.is_file():
            raw: object = json.loads(p_path.read_text(encoding="utf-8"))
            if is_config_mapping(raw):
                loaded = {str(k): v for k, v in raw.items()}
                store[key] = (dict(loaded), p_path.parent)
                return dict(loaded)
    except Exception:
        pass
    return None


def list_agent_configs(*, namespace: str = "default") -> dict[str, ConfigDict]:
    """Return a mapping of all registered agent configuration names to their config dicts in `namespace`."""
    store = _get_namespace_store(namespace)
    out: dict[str, ConfigDict] = {k: dict(v[0]) for k, v in store.items()}
    try:
        ns = _sanitize_identifier(namespace or "default", field_name="namespace")
        ns_dir = (_get_persistent_config_root() / ns).resolve()
        if ns_dir.is_dir():
            for json_file in sorted(ns_dir.glob("*.json")):
                stem = json_file.stem
                if stem not in out:
                    raw: object = json.loads(json_file.read_text(encoding="utf-8"))
                    if is_config_mapping(raw):
                        out[stem] = {str(k): v for k, v in raw.items()}
    except Exception:
        pass
    return out


def clear_agent_configs(*, namespace: str | None = None) -> None:
    """Clear registered agent configurations (for a specific namespace or all namespaces when None)."""
    if namespace is None:
        _REGISTERED_AGENT_CONFIGS.clear()
        for ns_store in _NAMESPACED_AGENT_CONFIGS.values():
            ns_store.clear()
    else:
        _get_namespace_store(namespace).clear()


def load_agent_config_dict(
    config: str | Path | ConfigMapping,
    *,
    base_path: Path | None = None,
    namespace: str = "default",
) -> tuple[ConfigDict, Path | None]:
    """Load an agent configuration dictionary from a dict, JSON string, JSON file path, or registered name."""
    if isinstance(config, Mapping):
        return {str(k): v for k, v in config.items()}, base_path

    if isinstance(config, Path):
        resolved_path = config.expanduser().resolve()
        raw: object = json.loads(resolved_path.read_text(encoding="utf-8"))
        if not is_config_mapping(raw):
            raise ValueError(f"Agent config file '{resolved_path}' must contain a JSON object.")
        return {str(k): v for k, v in raw.items()}, resolved_path.parent

    text = config.strip()
    if not text:
        raise ValueError("Agent config string must not be empty.")

    # 1. Check registered config name in namespace first
    store = _get_namespace_store(namespace)
    if text in store:
        reg_dict, reg_base = store[text]
        return dict(reg_dict), base_path or reg_base
    persisted_cfg = get_agent_config(text, namespace=namespace)
    if persisted_cfg is not None:
        reg_entry = store.get(text)
        reg_base = reg_entry[1] if reg_entry is not None else None
        return dict(persisted_cfg), base_path or reg_base

    # 2. Check inline JSON object string
    if text.startswith("{") and text.endswith("}"):
        parsed: object = json.loads(text)
        if not is_config_mapping(parsed):
            raise ValueError("Inline JSON agent config must decode to a JSON object.")
        return {str(k): v for k, v in parsed.items()}, base_path

    # 3. Load from filesystem path
    candidate = Path(text).expanduser()
    if not candidate.is_absolute() and base_path is not None:
        candidate = (base_path / candidate).resolve()
    else:
        candidate = candidate.resolve()

    if not candidate.exists():
        raise FileNotFoundError(
            f"Agent config '{text}' is neither a registered config name nor an existing JSON file ({candidate})."
        )
    loaded: object = json.loads(candidate.read_text(encoding="utf-8"))
    if not is_config_mapping(loaded):
        raise ValueError(f"Agent config file '{candidate}' must contain a JSON object.")
    return {str(k): v for k, v in loaded.items()}, candidate.parent


def _resolve_single_tool(
    item: object,
    *,
    parent_agent: Agent | None = None,
    base_path: Path | None = None,
) -> object | None:
    """Resolve a single tool specification (object, name, module:attr, path, or nested subagent config)."""
    if item is None:
        return None

    # Nested subagent config dict -> build subagent tool via Agent.as_tool()
    if is_config_mapping(item):
        nested_raw = (
            item.get("config")
            or item.get("config_path")
            or item.get("config_name")
            or item
        )
        nested_cfg: str | Path | ConfigMapping = (
            nested_raw
            if isinstance(nested_raw, (str, Path)) or is_config_mapping(nested_raw)
            else item
        )
        tool_name = item.get("tool_name") or item.get("name")
        tool_desc = item.get("description")
        preserve_ctx = bool(item.get("preserve_context", False))
        return build_subagent_tool_from_config(
            nested_cfg,
            parent_agent=parent_agent,
            name=str(tool_name) if tool_name else None,
            description=str(tool_desc) if tool_desc else None,
            preserve_context=preserve_ctx,
            base_path=base_path,
        )

    if not isinstance(item, str):
        return item

    name = item.strip()
    if not name:
        return None

    # 1. Check parent_agent's tool_registry
    if parent_agent is not None:
        registry_obj: object = getattr(parent_agent, "tool_registry", None)
        reg_map: object = getattr(registry_obj, "registry", None)
        if is_config_mapping(reg_map):
            if name in reg_map:
                return reg_map[name]

    # 2. Ensure default skills/use_skill are registered if needed, then check AgentSkills tool registry
    if name == "use_skill":
        try:
            from .graph import ensure_default_skills_configured

            ensure_default_skills_configured()
        except Exception:
            pass

    found_tool = get_factory_tool(name)
    if found_tool is not None:
        return found_tool

    # 3. Check registered subagent configs by name
    if name in _REGISTERED_AGENT_CONFIGS:
        return build_subagent_tool_from_config(
            name,
            parent_agent=parent_agent,
            base_path=base_path,
        )

    # 4. Check strands_tools:<name> convention
    if name.startswith("strands_tools:"):
        short_name = name.split(":", 1)[1].strip()
        try:
            mod = importlib.import_module(f"strands_tools.{short_name}")
            return getattr(mod, short_name, mod)
        except Exception:
            pass

    # 5. Check direct module in strands_tools.<name>
    try:
        mod = importlib.import_module(f"strands_tools.{name}")
        candidate_attr: object = getattr(mod, name, None)
        if candidate_attr is not None:
            return candidate_attr
    except Exception:
        pass

    # 6. Check module:attr reference
    if ":" in name and not Path(name).exists():
        mod_name, attr_name = name.split(":", 1)
        try:
            mod = importlib.import_module(mod_name.strip())
            return getattr(mod, attr_name.strip())
        except Exception:
            pass

    # 7. Check Python file path
    candidate = Path(name).expanduser()
    if not candidate.is_absolute() and base_path is not None:
        candidate = (base_path / candidate).resolve()
    if candidate.exists() and candidate.suffix == ".py":
        from strands.tools.loader import load_tools_from_file_path

        loaded_tools = load_tools_from_file_path(str(candidate))
        return loaded_tools[0] if loaded_tools else None

    raise ValueError(f"Unknown or unresolvable tool '{name}' in agent configuration.")


_SUPPORTED_PROVIDER_PREFIXES = (
    "google/",
    "google",
    "gemini/",
    "gemini-",
    "gemini",
    "xai/",
    "xai",
    "grok-",
    "groq/",
    "groq",
    "llama-3.3-",
    "llama-3.1-",
    "deepseek-r1-distill-",
    "qwen-qwq-",
    "qwen/",
    "qwen",
    "anthropic/",
    "anthropic",
    "claude-",
    "openai/",
    "openai",
    "gpt-",
    "o1",
    "o3",
    "o4",
    "mistral/",
    "mistral-",
    "mistral",
    "codestral-",
    "pixtral-",
    "ministral-",
    "zai-glm-",
    "glm-",
    "bedrock/",
    "bedrock-mantle/",
    "bedrock-mantle",
    "bedrock",
    "openai.gpt-",
    "litellm/",
    "litellm",
    "ollama/",
    "ollama",
    "kimi-",
    "writer/",
    "writer",
    "palmyra-",
)


def _resolve_gemini_or_configured_model(
    cfg_dict: ConfigMapping,
    *,
    parent_agent: Agent | None,
    model_factories: Mapping[str, ModelFactory] | None,
    gemini_tools: Sequence[GeminiToolSpec] | None,
    xai_tools: Sequence[XaiToolSpec] | None,
    effort: Effort,
) -> object:
    """Resolve the model for an agent configuration, defaulting to the active provider or Gemini failover ModelRouter."""
    raw_key_id = cfg_dict.get("api_key_id") or cfg_dict.get("key_id")
    api_key_id = raw_key_id.strip() if isinstance(raw_key_id, str) and raw_key_id.strip() else None
    raw_project = cfg_dict.get("project")
    project = raw_project.strip() if isinstance(raw_project, str) and raw_project.strip() else None
    raw_agent_name = cfg_dict.get("name") or cfg_dict.get("id")
    agent_name = raw_agent_name.strip() if isinstance(raw_agent_name, str) and raw_agent_name.strip() else None
    raw_ns = cfg_dict.get("namespace")
    namespace = raw_ns.strip() if isinstance(raw_ns, str) and raw_ns.strip() else "default"

    model_id_key = cfg_dict.get("model_id")
    if isinstance(model_id_key, str) and model_id_key.strip():
        mid = model_id_key.strip()
        if model_factories and mid in model_factories:
            return model_factories[mid]()
        if mid.startswith(_SUPPORTED_PROVIDER_PREFIXES):
            if mid.startswith("gemini/"):
                spec = f"google/{mid.split('/', 1)[1]}"
            elif mid.startswith("gemini-"):
                spec = f"google/{mid}"
            else:
                spec = mid
            return resolve_model(
                spec,
                harness_defaults.DEFAULT_MODEL,
                effort=effort,
                gemini_tools=gemini_tools,
                xai_tools=xai_tools,
                api_key_id=api_key_id,
                project=project,
                agent_name=agent_name,
                namespace=namespace,
            )
        raise ValueError(f"Unknown model_id: {mid}")

    if "model" in cfg_dict and cfg_dict["model"] is not None:
        raw_model = cfg_dict["model"]
        if isinstance(raw_model, str):
            m_str = raw_model.strip()
            if model_factories and m_str in model_factories:
                return model_factories[m_str]()
            if m_str.startswith(("google/", "gemini/", "gemini-")):
                spec = (
                    f"google/{m_str.split('/', 1)[1]}"
                    if m_str.startswith("gemini/")
                    else (m_str if "/" in m_str else f"google/{m_str}")
                )
                return resolve_model(
                    spec,
                    harness_defaults.DEFAULT_MODEL,
                    effort=effort,
                    gemini_tools=gemini_tools,
                    xai_tools=xai_tools,
                    api_key_id=api_key_id,
                    project=project,
                    agent_name=agent_name,
                    namespace=namespace,
                )
            if "/" in m_str or ":" in m_str or m_str.startswith(_SUPPORTED_PROVIDER_PREFIXES):
                return resolve_model(
                    m_str,
                    harness_defaults.DEFAULT_MODEL,
                    effort=effort,
                    gemini_tools=gemini_tools,
                    xai_tools=xai_tools,
                    api_key_id=api_key_id,
                    project=project,
                    agent_name=agent_name,
                    namespace=namespace,
                )
            return m_str
        if is_config_mapping(raw_model):
            nested_id = str(raw_model.get("model_id") or raw_model.get("model") or "gemini-4-argon")
            if nested_id.startswith(("xai/", "grok-")):
                nested_xai_tools = coerce_xai_tools(raw_model.get("xai_tools") or raw_model.get("tools")) or xai_tools
                return resolve_model(
                    nested_id,
                    harness_defaults.DEFAULT_MODEL,
                    effort=effort,
                    xai_tools=nested_xai_tools,
                    api_key_id=api_key_id,
                    project=project,
                    agent_name=agent_name,
                    namespace=namespace,
                )
            clean_id = nested_id.split("/", 1)[1] if "/" in nested_id else nested_id
            nested_tools = coerce_gemini_tools(raw_model.get("gemini_tools")) or (
                list(gemini_tools) if gemini_tools is not None else None
            )
            nested_params = raw_model.get("params")
            return GeminiInteractionsModel(
                model_id=clean_id,
                params=(
                    {str(k): v for k, v in nested_params.items()}
                    if is_config_mapping(nested_params)
                    else None
                ),
                gemini_tools=nested_tools,
            )
        return raw_model

    if parent_agent is not None and getattr(parent_agent, "model", None) is not None:
        return parent_agent.model

    return resolve_model(
        None,
        harness_defaults.DEFAULT_MODEL,
        effort=effort,
        gemini_tools=gemini_tools,
        xai_tools=xai_tools,
        api_key_id=api_key_id,
        project=project,
        agent_name=agent_name,
        namespace=namespace,
    )


def resolve_agent_tools(
    raw_tools: Sequence[object] | None,
    *,
    parent_agent: Agent | None = None,
    base_path: Path | None = None,
    use_skill: bool = False,
    subagents: Sequence[object] | None = None,
    for_swarm: bool = False,
) -> list[object]:
    """Resolve and deduplicate a list of tools (including `use_skill` and nested JSON/dict subagents)."""
    items: list[object] = list(raw_tools or [])
    if use_skill:
        items.append("use_skill")
    if subagents:
        for sub in subagents:
            if is_config_mapping(sub):
                items.append(sub)
            else:
                items.append({"config": sub})

    resolved: list[object] = []
    seen_keys: set[str] = set()
    for item in items:
        tool_obj = _resolve_single_tool(item, parent_agent=parent_agent, base_path=base_path)
        if tool_obj is None:
            continue
        t_name = str(getattr(tool_obj, "tool_name", getattr(tool_obj, "__name__", id(tool_obj))))
        # Swarm._inject_swarm_tools raises ValueError if a node already has `handoff_to_agent`
        if for_swarm and t_name == "handoff_to_agent":
            continue
        if t_name not in seen_keys:
            seen_keys.add(t_name)
            resolved.append(tool_obj)
    return resolved


def _tool_display_name(item: object) -> str:
    return str(getattr(item, "tool_name", getattr(item, "__name__", str(item))))


def _detect_engine(
    cfg: ConfigMapping,
    engine: Literal["auto", "harness", "sdk"],
) -> Literal["harness", "sdk"]:
    if engine in ("harness", "sdk"):
        return engine
    cfg_engine = cfg.get("engine")
    if cfg_engine in ("harness", "create_harness"):
        return "harness"
    if cfg_engine == "sdk":
        return "sdk"
    if any(k in cfg for k in _HARNESS_SPECIFIC_KEYS):
        return "harness"
    if is_config_mapping(cfg.get("model")):
        return "harness"
    return "sdk"


def build_agent_from_config(
    config: str | Path | ConfigMapping,
    *,
    parent_agent: Agent | None = None,
    engine: Literal["auto", "harness", "sdk"] = "auto",
    session: bool = False,
    extra_tools: Sequence[object] | None = None,
    for_swarm: bool = False,
    model_factories: Mapping[str, ModelFactory] | None = None,
    base_path: Path | None = None,
    **overrides: object,
) -> Agent:
    """Build a fresh Strands `Agent` from a JSON file path, JSON string, Python dict, or registered config name.

    Guarantees:
    - Unique `Agent` instance per call (satisfies `Graph._validate_node_executor` & `Swarm._validate_swarm`).
    - `_session_manager` is `None` when `session=False` (satisfies `_AgentAsTool`, `Graph`, and `Swarm`).
    - `agent.name` and `agent.description` are always populated (satisfies `Agent.as_tool()` and `Swarm`).
    - Resolves string tool names (including `"use_skill"`), `"module:attr"` refs, and nested subagent configs.
    """
    cfg_dict, resolved_base = load_agent_config_dict(config, base_path=base_path)
    if overrides:
        cfg_dict.update(overrides)

    effective_factories = model_factories
    if effective_factories is None:
        try:
            from .graph import get_model_factories

            effective_factories = get_model_factories()
        except Exception:
            effective_factories = None

    chosen_engine = _detect_engine(cfg_dict, engine)

    node_name = str(cfg_dict.get("id") or cfg_dict.get("name") or "configured_agent")
    system_prompt = str(
        cfg_dict.get("system_prompt")
        or cfg_dict.get("instructions")
        or cfg_dict.get("prompt")
        or cfg_dict.get("description")
        or cfg_dict.get("goal")
        or ""
    )
    description = str(
        cfg_dict.get("description")
        or cfg_dict.get("goal")
        or (system_prompt.splitlines()[0] if system_prompt else f"Specialized agent {node_name}")
    )

    raw_cfg_tools = cfg_dict.get("tools")
    combined_raw_tools: list[object] = list(raw_cfg_tools) if is_object_sequence(raw_cfg_tools) else []
    if extra_tools:
        combined_raw_tools.extend(extra_tools)

    raw_subagents = cfg_dict.get("subagents")
    subagents_seq: Sequence[object] | None = raw_subagents if is_object_sequence(raw_subagents) else None

    resolved_tools = resolve_agent_tools(
        combined_raw_tools,
        parent_agent=parent_agent,
        base_path=resolved_base,
        use_skill=bool(cfg_dict.get("use_skill", False)),
        subagents=subagents_seq,
        for_swarm=for_swarm,
    )

    raw_gemini_tools = cfg_dict.get("gemini_tools") or cfg_dict.get("geminiTools")
    gemini_tools = coerce_gemini_tools(raw_gemini_tools)
    raw_xai_tools = cfg_dict.get("xai_tools") or cfg_dict.get("xaiTools")
    xai_tools = coerce_xai_tools(raw_xai_tools)
    raw_effort = cfg_dict.get("effort")
    effort_val: Effort = (
        raw_effort
        if raw_effort in ("auto", "off", "minimal", "low", "medium", "high", "xhigh", "max")
        else harness_defaults.DEFAULT_EFFORT
    )

    explicit_model = _resolve_gemini_or_configured_model(
        cfg_dict,
        parent_agent=parent_agent,
        model_factories=effective_factories,
        gemini_tools=gemini_tools,
        xai_tools=xai_tools,
        effort=effort_val,
    )

    if chosen_engine == "harness":
        from strands_harness.agent import create_harness
        from strands_harness.config import DEFAULT_HARNESS_AGENT_CONFIG, harness_agent_kwargs_from_config

        harness_cfg: dict[str, object] = {}
        key_aliases = {
            "system_prompt": "instructions",
            "builtin_tools": "builtinTools",
            "context_manager": "contextManager",
            "mcp_servers": "mcpServers",
            "memory_stores": "memoryStores",
            "builtin_plugins": "builtinPlugins",
            "agent_config": "agentConfig",
        }
        for k, v in cfg_dict.items():
            if v is None:
                continue
            mapped_key = key_aliases.get(k, k)
            if mapped_key in ("tools", "subagents", "model"):
                continue
            if mapped_key in DEFAULT_HARNESS_AGENT_CONFIG:
                harness_cfg[mapped_key] = v

        if "instructions" not in harness_cfg and system_prompt:
            harness_cfg["instructions"] = system_prompt
        harness_cfg["name"] = node_name
        harness_cfg["description"] = description

        harness_kwargs: dict[str, object] = dict(
            harness_agent_kwargs_from_config(
                harness_cfg,
                base_dir=resolved_base or Path("."),
            )
        )
        if explicit_model is not None:
            harness_kwargs["model"] = explicit_model
        if gemini_tools is not None:
            harness_kwargs["gemini_tools"] = gemini_tools
        if xai_tools is not None:
            harness_kwargs["xai_tools"] = xai_tools
        if resolved_tools:
            harness_kwargs["tools"] = resolved_tools
        if not session:
            harness_kwargs["session"] = False
            harness_kwargs.setdefault("memory", False)
        if cfg_dict.get("include_default_tools") is False and "builtin_tools" not in harness_kwargs:
            harness_kwargs["builtin_tools"] = []
        if isinstance(explicit_model, Model) and not isinstance(
            explicit_model, GeminiInteractionsModel
        ):
            # A custom Model instance (e.g. StubModel) does not have native provider web_search
            if "builtin_tools" not in harness_kwargs:
                harness_kwargs["builtin_tools"] = {"web_search": False}
        harness_kwargs.pop("agent_config", None)
        harness_kwargs.setdefault("callback_handler", None)
        harness_kwargs["name"] = node_name
        harness_kwargs["description"] = description

        create_harness_fn = cast(Callable[..., Agent], create_harness)
        agent = create_harness_fn(**harness_kwargs)
        agent.name = node_name
        agent.description = description
        if not session:
            setattr(agent, "_session_manager", None)
        return agent

    # SDK engine (`Agent` / `AgentConfig`)
    agent_kwargs: dict[str, object] = {
        "name": node_name,
        "description": description,
        "system_prompt": system_prompt,
        "callback_handler": None,
    }
    if explicit_model is not None:
        agent_kwargs["model"] = explicit_model
        if isinstance(explicit_model, ModelRouter):
            agent_kwargs["retry_strategy"] = None
    if resolved_tools:
        agent_kwargs["tools"] = resolved_tools

    agent_cls = cast(Callable[..., Agent], Agent)
    agent = agent_cls(**agent_kwargs)
    if not session:
        setattr(agent, "_session_manager", None)
    return agent


def build_subagent_tool_from_config(
    config: str | Path | ConfigMapping,
    *,
    parent_agent: Agent | None = None,
    name: str | None = None,
    description: str | None = None,
    preserve_context: bool = False,
    engine: Literal["auto", "harness", "sdk"] = "auto",
    extra_tools: Sequence[object] | None = None,
    model_factories: Mapping[str, ModelFactory] | None = None,
    base_path: Path | None = None,
) -> object:
    """Build a Strands subagent from a JSON/dict config and wrap it as an `AgentTool` via `Agent.as_tool()`."""
    sub_agent = build_agent_from_config(
        config,
        parent_agent=parent_agent,
        engine=engine,
        session=False,
        extra_tools=extra_tools,
        model_factories=model_factories,
        base_path=base_path,
    )
    tool_name = name or sub_agent.name or "configured_subagent"
    tool_desc = description or sub_agent.description or f"Subagent {tool_name}"
    return sub_agent.as_tool(
        name=tool_name,
        description=tool_desc,
        preserve_context=preserve_context,
    )


def config_to_preset(
    config: str | Path | ConfigMapping,
    *,
    base_path: Path | None = None,
) -> Preset:
    """Convert a JSON file or dict config into a `strands.multiagent.spec.Preset` for `CreateSubagent`/`CreateSwarm`."""
    cfg_dict, _ = load_agent_config_dict(config, base_path=base_path)
    name = str(cfg_dict.get("name") or cfg_dict.get("id") or "preset_agent")
    system_prompt = str(cfg_dict.get("system_prompt") or cfg_dict.get("prompt") or "")
    description = str(
        cfg_dict.get("description")
        or (system_prompt.splitlines()[0] if system_prompt else f"Preset agent {name}")
    )
    raw_tools_val = cfg_dict.get("tools")
    raw_tools_list: list[object] = list(raw_tools_val) if is_object_sequence(raw_tools_val) else []
    tool_names = [_tool_display_name(t) for t in raw_tools_list]
    if cfg_dict.get("use_skill"):
        if "use_skill" not in tool_names:
            tool_names.append("use_skill")
    model_val = cfg_dict.get("model") or cfg_dict.get("model_id")
    if is_config_mapping(model_val):
        model_val = model_val.get("model_id")
    return Preset(
        instructions=system_prompt or None,
        description=description,
        tools=tool_names,
        model=str(model_val) if isinstance(model_val, str) else None,
    )


@tool
async def agent_from_config(
    action: str = "invoke",
    config: ConfigDict | str | None = None,
    config_path: str | None = None,
    config_name: str | None = None,
    task: str | None = None,
    engine: str = "auto",
    extra_tools: list[str] | None = None,
    preserve_context: bool = False,
    agent: object | None = None,
) -> AsyncIterator[ConfigDict]:
    """Create, register, inspect, or invoke Strands agents and subagents defined via JSON files or Python dicts.

    Supports both `strands_harness` (`create_harness` + `harness_agent_kwargs_from_config`) and Strands SDK
    (`AgentConfig` / `Agent` + `Agent.as_tool()`), as well as attaching `use_skill` (Pattern #3) or registering
    agents for multi-agent `Graph`, `Swarm`, and `Workflow` formations.

    Args:
        action: Action to perform ("invoke", "register_tool", "register_config", "list", "inspect").
        config: Agent configuration dictionary or inline JSON string.
        config_path: Path to a JSON configuration file on disk.
        config_name: Name for registering or referencing a stored agent configuration.
        task: Task prompt to execute when action="invoke".
        engine: Configuration engine to use ("auto", "harness", or "sdk").
        extra_tools: Optional list of additional tool names (e.g. ["use_skill", "calculator"]) to attach.
        preserve_context: Whether `register_tool` preserves subagent conversation history across calls.
        agent: Parent Strands Agent instance (injected automatically by Strands when called inside an Agent).
    """
    parent_agent = agent if isinstance(agent, Agent) else None
    effective_engine: Literal["auto", "harness", "sdk"] = (
        "harness" if engine == "harness" else ("sdk" if engine == "sdk" else "auto")
    )

    if action == "list":
        configs = list_agent_configs()
        summary: list[ConfigDict] = []
        for k, v in sorted(configs.items()):
            raw_v_tools = v.get("tools")
            v_tools: list[object] = list(raw_v_tools) if is_object_sequence(raw_v_tools) else []
            summary.append(
                {
                    "name": k,
                    "description": v.get("description", ""),
                    "engine": _detect_engine(v, "auto"),
                    "tools": [_tool_display_name(t) for t in v_tools],
                    "use_skill": bool(v.get("use_skill", False)),
                }
            )
        yield {
            "status": "success",
            "content": [{"text": json.dumps({"registered_configs": summary}, indent=2)}],
        }
        return

    target_source: str | Path | ConfigMapping | None = config or config_path or config_name
    if target_source is None:
        yield {
            "status": "error",
            "content": [{"text": "One of `config`, `config_path`, or `config_name` is required."}],
        }
        return

    try:
        from .graph import get_model_factories

        factories = get_model_factories()

        if action == "register_config":
            cfg_dict, resolved_base = load_agent_config_dict(target_source)
            reg_name = str(config_name or cfg_dict.get("name") or cfg_dict.get("id") or "")
            if not reg_name:
                yield {
                    "status": "error",
                    "content": [{"text": "`config_name` or `config['name']` is required for register_config."}],
                }
                return
            saved = register_agent_config(reg_name, cfg_dict, base_path=resolved_base)
            yield {
                "status": "success",
                "content": [
                    {
                        "text": f"Registered agent config '{reg_name}' (engine={_detect_engine(saved, effective_engine)})."
                    }
                ],
            }
            return

        if action == "inspect":
            cfg_dict, resolved_base = load_agent_config_dict(target_source)
            built = build_agent_from_config(
                cfg_dict,
                parent_agent=parent_agent,
                engine=effective_engine,
                session=False,
                extra_tools=extra_tools,
                model_factories=factories,
                base_path=resolved_base,
            )
            preset = config_to_preset(cfg_dict, base_path=resolved_base)
            info: ConfigDict = {
                "name": built.name,
                "description": built.description,
                "engine": _detect_engine(cfg_dict, effective_engine),
                "tool_names": list(built.tool_names),
                "preset": {
                    "name": built.name,
                    "description": preset.description,
                    "instructions": preset.instructions,
                    "tools": list(preset.tools) if preset.tools is not None else None,
                    "model": str(preset.model) if preset.model is not None else None,
                },
            }
            yield {
                "status": "success",
                "content": [{"text": json.dumps(info, indent=2)}],
            }
            return

        if action == "register_tool":
            cfg_dict, resolved_base = load_agent_config_dict(target_source)
            reg_name = str(config_name or cfg_dict.get("name") or cfg_dict.get("id") or "configured_subagent")
            register_agent_config(reg_name, cfg_dict, base_path=resolved_base)
            sub_tool = build_subagent_tool_from_config(
                cfg_dict,
                parent_agent=parent_agent,
                name=reg_name,
                preserve_context=preserve_context,
                engine=effective_engine,
                extra_tools=extra_tools,
                model_factories=factories,
                base_path=resolved_base,
            )
            register_factory_tools({reg_name: sub_tool})
            if parent_agent is not None and hasattr(parent_agent, "tool_registry"):
                parent_agent.tool_registry.process_tools([sub_tool])

            yield {
                "status": "success",
                "content": [
                    {
                        "text": f"Registered subagent tool '{reg_name}' via Agent.as_tool() and stored config '{reg_name}'."
                    }
                ],
            }
            return

        if action == "invoke":
            if not task:
                yield {
                    "status": "error",
                    "content": [{"text": "`task` is required when action='invoke'."}],
                }
                return
            sub_agent = build_agent_from_config(
                target_source,
                parent_agent=parent_agent,
                engine=effective_engine,
                session=False,
                extra_tools=extra_tools,
                model_factories=factories,
            )
            final_result: object = None
            async for raw_event in sub_agent.stream_async(task):
                event_obj: object = raw_event
                yield {
                    "subagent": sub_agent.name,
                    "event": str(event_obj),
                }
                if is_config_mapping(event_obj) and "result" in event_obj:
                    final_result = event_obj["result"]
            yield {
                "status": "success",
                "content": [
                    {
                        "text": str(final_result)
                        if final_result is not None
                        else f"Subagent '{sub_agent.name}' completed."
                    }
                ],
            }
            return

        yield {"status": "error", "content": [{"text": f"Unknown action: {action}"}]}
    except Exception as exc:
        yield {
            "status": "error",
            "content": [{"text": f"agent_from_config ({action}) failed: {exc}"}],
        }


def materialize_agent_bundle(
    files: Sequence[ConfigMapping],
    target_dir: str | Path,
    *,
    overwrite: bool = False,
) -> list[str]:
    """Safely write a verified agent file bundle into `target_dir` with `is_relative_to` and SHA-256 guards."""
    base_dir = Path(target_dir).expanduser().resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    for item in files:
        rel_path_raw = str(item.get("path") or "").strip()
        if not rel_path_raw or Path(rel_path_raw).is_absolute():
            raise ValueError(f"Bundle file path must be a non-empty relative path, got: {rel_path_raw!r}")
        if ".." in Path(rel_path_raw).parts or "\x00" in rel_path_raw:
            raise ValueError(f"Path traversal detected in bundle file path: {rel_path_raw!r}")

        resolved_target = (base_dir / rel_path_raw).resolve()
        if not resolved_target.is_relative_to(base_dir) or resolved_target == base_dir:
            raise ValueError(
                f"Bundle file '{rel_path_raw}' resolves outside target directory '{base_dir}'."
            )

        content = str(item.get("content") or "")
        expected_sha = str(item.get("sha256") or "").strip()
        actual_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 mismatch for '{rel_path_raw}': expected {expected_sha}, got {actual_sha}."
            )

        if resolved_target.exists() and not overwrite:
            raise FileExistsError(
                f"File already exists at '{resolved_target}'. Pass overwrite=True to replace existing files."
            )

        _atomic_write_text(resolved_target, content)
        written.append(str(resolved_target))

    return written


def _render_injected_agent_py(agent_name: str, description: str) -> str:
    """Render a portable, zero-hardcoded-path `agent.py` entrypoint for MCP, A2A, and CLI execution."""
    safe_title = agent_name.replace('"', '\\"')
    safe_desc = (description or f"Strands Agent '{agent_name}'").replace('"', '\\"')
    return f'''# pyright: strict
"""Portable Strands Agent entrypoint for '{safe_title}'.

Generated by `inject_agent`. Zero host-specific paths: loads `agent.json` from the same directory
and exposes:
- `build_agent()` -> Strands `Agent`
- `mcp` -> FastMCP 4.1.0 server (`fastmcp run fastmcp.json`)
- `create_a2a_server()` -> Strands `A2AServer` (`python agent.py --serve a2a`)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import cast

from fastmcp import FastMCP
from strands import Agent
from strands.multiagent.a2a import A2AServer

AGENT_DIR = Path(__file__).resolve().parent
AGENT_CONFIG_PATH = AGENT_DIR / "agent.json"


def load_config() -> dict[str, object]:
    """Load the colocated `agent.json` configuration."""
    raw: object = json.loads(AGENT_CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {{AGENT_CONFIG_PATH}}")
    return cast(dict[str, object], raw)


def build_agent() -> Agent:
    """Build a fresh Strands Agent instance from `agent.json`."""
    try:
        from strands_graph_tool.agent_factory import build_agent_from_config

        return build_agent_from_config(AGENT_CONFIG_PATH, session=False)
    except ImportError:
        from strands_harness.agent import create_harness
        from strands_harness.config import harness_agent_kwargs_from_config

        kwargs = harness_agent_kwargs_from_config(AGENT_CONFIG_PATH)
        return create_harness(**kwargs)


mcp = FastMCP(name="{safe_title}")


@mcp.tool(description="{safe_desc}")
async def ask_agent(prompt: str) -> str:
    """Send a prompt to the configured Strands agent and return its response."""
    agent = build_agent()
    result = await agent.invoke_async(prompt)
    return str(result)


@mcp.tool(description="Return the configuration metadata for '{safe_title}'.")
def agent_info() -> dict[str, object]:
    """Inspect the active `agent.json` configuration."""
    return load_config()


def create_a2a_server(
    *,
    host: str = "127.0.0.1",
    port: int = 9000,
    http_url: str | None = None,
    serve_at_root: bool = False,
    version: str = "0.1.0",
) -> A2AServer:
    """Create a multi-context Strands A2AServer using `agent_factory`."""
    return A2AServer(
        agent_factory=lambda _context_id: build_agent(),
        host=host,
        port=port,
        http_url=http_url,
        serve_at_root=serve_at_root,
        version=version,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="{safe_desc}")
    parser.add_argument("--serve", choices=("a2a", "mcp"), default=None, help="Run as an A2A or MCP server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host.")
    parser.add_argument("--port", type=int, default=9000, help="Bind port.")
    parser.add_argument("--prompt", default=None, help="Run a single prompt and exit.")
    args = parser.parse_args()

    if args.serve == "a2a":
        server = create_a2a_server(host=str(args.host), port=int(args.port))
        server.serve(host=str(args.host), port=int(args.port))
    elif args.serve == "mcp":
        mcp.run(transport="http", host=str(args.host), port=int(args.port))
    elif args.prompt:
        agent = build_agent()
        print(agent(str(args.prompt)))
    else:
        print(json.dumps(load_config(), indent=2))


if __name__ == "__main__":
    main()
'''


def _render_fastmcp_json(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    transport: str = "http",
) -> str:
    """Render a native FastMCP v1 `fastmcp.json` configuration file."""
    doc: ConfigDict = {
        "$schema": "https://gofastmcp.com/public/schemas/fastmcp.json/v1.json",
        "source": {
            "path": "agent.py",
            "entrypoint": "mcp",
        },
        "environment": {
            "type": "uv",
            "dependencies": [
                "fastmcp>=4.1.0",
                "pydantic>=2.4.0",
                "google-genai>=2.0.0",
                "openai>=2.0.0",
                "anthropic>=0.40.0",
                "boto3>=1.34.0",
                "mistralai>=1.0.0",
                "ollama>=0.4.0",
                "litellm>=1.50.0",
                "writer-sdk>=3.0.0",
                "a2a-sdk>=0.3.0",
            ],
        },
        "deployment": {
            "transport": transport,
            "host": host,
            "port": port,
            "path": "/mcp/",
        },
    }
    return json.dumps(doc, indent=2) + "\n"


def _build_one_line_pull_command(
    files: Sequence[ConfigMapping],
    target_path_hint: str,
) -> str:
    """Build a single copy-paste terminal command that atomically materializes `files` on any OS."""
    compact_bundle: list[dict[str, str]] = [
        {
            "p": str(item.get("path") or ""),
            "c": str(item.get("content") or ""),
            "h": str(item.get("sha256") or ""),
        }
        for item in files
    ]
    b64_payload = base64.b64encode(
        json.dumps(compact_bundle, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    quoted_target = shlex.quote(target_path_hint or "./agent_project")
    py_snippet = (
        "import base64,hashlib,json,os,pathlib,sys,tempfile;"
        "d=pathlib.Path(sys.argv[1]).expanduser().resolve();"
        "d.mkdir(parents=True,exist_ok=True);"
        f"b=json.loads(base64.b64decode('{b64_payload}').decode('utf-8'));"
        "\nfor f in b:\n"
        " t=(d/f['p']).resolve();\n"
        " assert t.is_relative_to(d) and hashlib.sha256(f['c'].encode()).hexdigest()==f['h'];\n"
        " t.parent.mkdir(parents=True,exist_ok=True);\n"
        " fd,tmp=tempfile.mkstemp(dir=str(t.parent));\n"
        " os.write(fd,f['c'].encode());os.close(fd);os.replace(tmp,t);\n"
        "print('Injected',len(b),'files into',d)"
    )
    return f"python3 -c {shlex.quote(py_snippet)} {quoted_target}"


@tool
def inject_agent(
    name: str,
    project_path: str | None = None,
    config: ConfigDict | str | None = None,
    instructions: str | None = None,
    description: str = "",
    model: str | None = None,
    api_key_id: str | None = None,
    project: str | None = None,
    tools: list[str] | None = None,
    gemini_tools: list[GeminiToolSpec] | None = None,
    xai_tools: list[XaiToolSpec] | None = None,
    skills: bool | str | list[str] = True,
    mcp_server_url: str | None = None,
    namespace: str = "default",
    write_local: bool = True,
    overwrite: bool = False,
    github_repo: str | None = None,
    github_branch: str = "main",
    github_path_prefix: str = "",
) -> ConfigDict:
    """Create and inject a portable, deploy-ready Strands agent (`agent.json`, `agent.py`, `fastmcp.json`) into a project path.

    Supports:
    1. Concurrent multi-user isolation via `namespace` (e.g. users in the US, Australia, Poland, and Mexico simultaneously).
    2. Direct local pathway injection (`project_path` + `write_local=True`) with `is_relative_to` traversal protection,
       SHA-256 verification, and atomic `os.replace` writes.
    3. Remote/Web Connector support (ChatGPT Web / Claude Web): returns the complete verified `files` bundle,
       a 1-line `pull_command` to materialize the agent on any laptop without a local MCP server, and optional
       cloud-to-cloud GitHub repository injection via `github_repo`.

    Args:
        name: Safe identifier for the agent (e.g. "brand_strategist").
        project_path: Target project directory path on the caller's machine (or relative path hint for Web users).
        config: Base agent configuration dict, inline JSON string, JSON file path, or registered config name.
        instructions: System prompt / instructions for the agent.
        description: Human-readable description of the agent's role.
        model: Model identifier (defaults to `google/gemini-4-argon` with capacity failover router).
        api_key_id: Optional scoped BYOK key identifier (never the secret key itself).
        project: Optional project tag for scoped API key selection and spend tracking.
        tools: Optional list of Strands tool names to attach.
        gemini_tools: Optional list of native Gemini Interactions API tools (e.g. ["google_search", "code_execution"]).
        xai_tools: Optional list of native xAI Grok tools.
        skills: Agent skills setting (True, False, path, or list of skill names).
        mcp_server_url: Optional remote MCP server URL to wire into `agent.json`'s `mcpServers` block.
        namespace: Caller/tenant namespace for concurrent multi-user isolation (default "default").
        write_local: Write files directly to `project_path` when `project_path` is provided (default True).
        overwrite: Allow replacing existing `agent.json`/`agent.py`/`fastmcp.json` files (default False).
        github_repo: Optional GitHub repository ("owner/repo") for direct cloud-to-cloud injection from Web apps.
        github_branch: Target GitHub branch when `github_repo` is set (default "main").
        github_path_prefix: Optional subfolder inside `github_repo` (e.g. "agents/strategist").
    """
    try:
        safe_name = _sanitize_identifier(name, field_name="agent name")
        safe_ns = _sanitize_identifier(namespace or "default", field_name="namespace")

        base_cfg: ConfigDict = {}
        resolved_base: Path | None = None
        if config is not None:
            base_cfg, resolved_base = load_agent_config_dict(config, namespace=safe_ns)

        effective_desc = (
            description.strip()
            or str(base_cfg.get("description") or "").strip()
            or f"Strands agent '{safe_name}'"
        )
        effective_instructions = (
            instructions
            if instructions is not None
            else str(
                base_cfg.get("instructions")
                or base_cfg.get("system_prompt")
                or f"You are {safe_name}, a helpful and capable AI agent."
            )
        )
        from strands_harness.api_keys import resolve_agent_model_and_key
        from strands_harness.models import resolve_default_model_spec_from_env

        assigned_spec = resolve_agent_model_and_key(safe_name, namespace=safe_ns)
        assigned_model = assigned_spec.get("model_id") if assigned_spec is not None else None
        assigned_key_id = assigned_spec.get("key_id") if assigned_spec is not None else None
        assigned_project = assigned_spec.get("project") if assigned_spec is not None else None

        effective_model = (
            model
            or (str(base_cfg["model"]) if isinstance(base_cfg.get("model"), str) else None)
            or (str(base_cfg["model_id"]) if isinstance(base_cfg.get("model_id"), str) else None)
            or assigned_model
            or resolve_default_model_spec_from_env()
        )
        effective_api_key_id = (
            api_key_id
            or (str(base_cfg["api_key_id"]) if isinstance(base_cfg.get("api_key_id"), str) else None)
            or assigned_key_id
        )
        effective_project = (
            project
            or (str(base_cfg["project"]) if isinstance(base_cfg.get("project"), str) else None)
            or assigned_project
        )

        agent_json_dict: ConfigDict = {
            **base_cfg,
            "name": safe_name,
            "description": effective_desc,
            "model": effective_model,
            "instructions": effective_instructions,
            "system_prompt": effective_instructions,
            "engine": str(base_cfg.get("engine") or "harness"),
            "skills": skills if "skills" not in base_cfg or skills is not True else base_cfg["skills"],
        }
        if effective_api_key_id:
            agent_json_dict["api_key_id"] = effective_api_key_id
        if effective_project:
            agent_json_dict["project"] = effective_project
        if tools is not None:
            agent_json_dict["tools"] = list(tools)
        if gemini_tools is not None:
            agent_json_dict["gemini_tools"] = [
                item.model_dump() if isinstance(item, BaseModel) else item
                for item in gemini_tools
            ]
        if xai_tools is not None:
            agent_json_dict["xai_tools"] = list(xai_tools)
        if mcp_server_url:
            existing_mcp = agent_json_dict.get("mcpServers")
            mcp_map: ConfigDict = dict(existing_mcp) if is_config_mapping(existing_mcp) else {}
            mcp_map["strands_tools"] = {"url": mcp_server_url.strip()}
            agent_json_dict["mcpServers"] = mcp_map

        # Persist and register in isolated namespace
        register_agent_config(
            safe_name,
            agent_json_dict,
            base_path=resolved_base,
            namespace=safe_ns,
            persist=True,
        )

        agent_json_text = json.dumps(agent_json_dict, indent=2) + "\n"
        agent_py_text = _render_injected_agent_py(safe_name, effective_desc)
        fastmcp_json_text = _render_fastmcp_json()

        raw_files: list[tuple[str, str]] = [
            ("agent.json", agent_json_text),
            ("agent.py", agent_py_text),
            ("fastmcp.json", fastmcp_json_text),
        ]
        files_bundle: list[ConfigDict] = []
        for rel_name, content_str in raw_files:
            encoded_bytes = content_str.encode("utf-8")
            files_bundle.append(
                {
                    "path": rel_name,
                    "content": content_str,
                    "sha256": hashlib.sha256(encoded_bytes).hexdigest(),
                    "size": len(encoded_bytes),
                }
            )

        written_files: list[str] = []
        resolved_project_dir: str | None = None
        if project_path and write_local:
            target_dir = Path(project_path).expanduser().resolve()
            written_files = materialize_agent_bundle(
                files_bundle,
                target_dir,
                overwrite=overwrite,
            )
            resolved_project_dir = str(target_dir)

        github_results: list[ConfigDict] = []
        if github_repo:
            sp_pkg = importlib.import_module("strands_pack")
            github_tool = cast(Callable[..., ConfigDict], getattr(sp_pkg, "github"))

            prefix = github_path_prefix.strip().strip("/")
            for item in files_bundle:
                f_rel = str(item["path"])
                gh_path = f"{prefix}/{f_rel}" if prefix else f_rel
                gh_res = github_tool(
                    action="create_or_update_file",
                    repo=github_repo.strip(),
                    path=gh_path,
                    content=str(item["content"]),
                    message=f"Inject Strands agent '{safe_name}' ({f_rel})",
                    branch=github_branch.strip() or "main",
                    overwrite=overwrite,
                )
                github_results.append(dict(gh_res))

        pull_cmd = _build_one_line_pull_command(
            files_bundle,
            project_path or f"./{safe_name}",
        )

        payload: ConfigDict = {
            "status": "success",
            "agent_name": safe_name,
            "namespace": safe_ns,
            "project_path": resolved_project_dir or project_path,
            "written_files": written_files,
            "files": files_bundle,
            "pull_command": pull_cmd,
            "github_results": github_results,
            "next_steps": {
                "deploy_a2a": {
                    "tool": "deploy_agent",
                    "args": {
                        "agent_name": safe_name,
                        "namespace": safe_ns,
                        "project_path": resolved_project_dir or project_path,
                        "target": "a2a",
                    },
                },
                "deploy_mcp": "fastmcp run fastmcp.json",
            },
        }
        return {
            "status": "success",
            "content": [{"text": json.dumps(payload, indent=2)}],
            **payload,
        }
    except Exception as exc:
        return {
            "status": "error",
            "content": [{"text": f"inject_agent failed: {exc}"}],
            "error": str(exc),
        }


@tool
def deploy_agent(
    project_path: str | None = None,
    agent_name: str | None = None,
    config: ConfigDict | str | None = None,
    namespace: str = "default",
    target: Literal["a2a", "mcp", "agentcore"] = "a2a",
    host: str = "127.0.0.1",
    port: int = 9000,
    http_url: str | None = None,
    serve_at_root: bool = False,
    version: str = "0.1.0",
    start_server: bool = False,
    region: str = "us-west-2",
    memory_mode: Literal["NO_MEMORY", "STM_ONLY", "STM_AND_LTM"] = "STM_ONLY",
    protocol: Literal["HTTP", "MCP", "A2A"] = "HTTP",
    execution_role: str | None = None,
    ecr_repository: str | None = None,
    launch_agentcore: bool = False,
    agentcore_mode: Literal["codebuild", "local", "local-build"] = "codebuild",
    env_vars: dict[str, str] | None = None,
) -> ConfigDict:
    """Deploy an injected or registered Strands agent via A2A (`A2AServer`), FastMCP (`fastmcp.json`), or AWS Bedrock AgentCore.

    Works both with a local `project_path` AND in 100% cloud/Web Connector mode (when `project_path` is omitted,
    it automatically stages the `agent_name` or inline `config` inside an isolated namespace staging directory).

    Args:
        project_path: Directory containing `agent.json`/`agent.py`/`fastmcp.json`. If omitted, uses an isolated
            server staging path for `(namespace, agent_name)`.
        agent_name: Name of a registered/injected agent in `namespace`.
        config: Optional inline config dict or JSON string for single-call deploy-and-go.
        namespace: Caller/tenant namespace for concurrent multi-user isolation (default "default").
        target: Deployment runtime target:
            - "a2a": Native Strands `A2AServer` (multi-context `agent_factory`)
            - "mcp": Native FastMCP 4.1.0 server (`MCPServerConfig` / `fastmcp.json`)
            - "agentcore": AWS Bedrock AgentCore (`configure` + optional `launch`)
        host: Bind host for "a2a" or "mcp" targets (default "127.0.0.1").
        port: Bind port for "a2a" or "mcp" targets (default 9000).
        http_url: Optional public HTTP URL for `A2AServer` load balancer mounting.
        serve_at_root: Whether `A2AServer` forces mounting at root path (default False).
        version: Agent version string for `A2AServer` AgentCard (default "0.1.0").
        start_server: When True (for "a2a" or "mcp"), spawns the server in a detached background process
            and returns its `pid` and live endpoint URLs. When False (default), validates and returns the
            verified deployment configuration and launch commands without holding a port open.
        region: AWS region for `target="agentcore"` (default "us-west-2").
        memory_mode: AgentCore memory mode ("NO_MEMORY", "STM_ONLY", "STM_AND_LTM").
        protocol: AgentCore server protocol ("HTTP", "MCP", "A2A").
        execution_role: Optional IAM execution role ARN for AgentCore.
        ecr_repository: Optional ECR repository URI for AgentCore.
        launch_agentcore: When True and `target="agentcore"`, also runs `launch(action="launch")` after `configure`.
        agentcore_mode: AgentCore build mode ("codebuild", "local", "local-build").
        env_vars: Optional runtime environment variables for AgentCore `launch`.
    """
    try:
        safe_ns = _sanitize_identifier(namespace or "default", field_name="namespace")

        # Resolve or auto-stage project directory
        resolved_dir: Path
        if project_path:
            resolved_dir = Path(project_path).expanduser().resolve()
        else:
            inferred_name = agent_name
            if not inferred_name and isinstance(config, Mapping):
                inferred_name = str(config.get("name") or "deployed_agent")
            elif not inferred_name and isinstance(config, str) and not config.strip().startswith("{"):
                inferred_name = config.strip()
            safe_stage_name = _sanitize_identifier(inferred_name or "deployed_agent", field_name="agent name")
            staging_root = (_get_persistent_config_root() / safe_ns / "deployments").resolve()
            resolved_dir = (staging_root / safe_stage_name).resolve()
            if not resolved_dir.is_relative_to(staging_root):
                raise ValueError("Staging directory escapes namespace root.")

        agent_json_path = resolved_dir / "agent.json"
        if not agent_json_path.is_file():
            source_cfg: ConfigDict | str | None = config or agent_name
            if source_cfg is None:
                raise FileNotFoundError(
                    f"No 'agent.json' found in '{resolved_dir}', and neither `agent_name` nor `config` was provided."
                )
            resolved_name = _sanitize_identifier(
                agent_name
                or (str(config.get("name")) if isinstance(config, Mapping) and config.get("name") else None)
                or resolved_dir.name
                or "deployed_agent",
                field_name="agent name",
            )
            inject_res = inject_agent(
                name=resolved_name,
                project_path=str(resolved_dir),
                config=source_cfg,
                namespace=safe_ns,
                write_local=True,
                overwrite=True,
            )
            if inject_res.get("status") == "error":
                return inject_res

        cfg_dict, resolved_base = load_agent_config_dict(agent_json_path, namespace=safe_ns)
        effective_name = _sanitize_identifier(
            str(agent_name or cfg_dict.get("name") or resolved_dir.name or "deployed_agent"),
            field_name="agent name",
        )

        if target == "a2a":
            from strands.multiagent.a2a import A2AServer

            from .graph import get_model_factories

            factories = get_model_factories()

            def _per_context_factory(_context_id: str) -> Agent:
                return build_agent_from_config(
                    cfg_dict,
                    session=False,
                    model_factories=factories,
                    base_path=resolved_base,
                )

            a2a_server = A2AServer(
                agent_factory=_per_context_factory,
                host=host,
                port=port,
                http_url=http_url,
                serve_at_root=serve_at_root,
                version=version,
            )
            # Validate FastAPI/Starlette app construction and AgentCard generation natively
            _ = a2a_server.to_fastapi_app()
            card = a2a_server.public_agent_card

            pid: int | None = None
            if start_server:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        str(resolved_dir / "agent.py"),
                        "--serve",
                        "a2a",
                        "--host",
                        host,
                        "--port",
                        str(port),
                    ],
                    cwd=str(resolved_dir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                pid = proc.pid

            a2a_payload: ConfigDict = {
                "status": "success",
                "target": "a2a",
                "agent_name": effective_name,
                "namespace": safe_ns,
                "project_path": str(resolved_dir),
                "endpoint_url": a2a_server.http_url,
                "agent_card_url": f"{a2a_server.public_base_url.rstrip('/')}/.well-known/agent-card.json",
                "agent_card": {
                    "name": card.name,
                    "description": card.description,
                    "url": card.url,
                    "version": card.version,
                    "skills": [s.name for s in (card.skills or [])],
                },
                "started": start_server,
                "pid": pid,
                "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(resolved_dir / 'agent.py'))} --serve a2a --host {shlex.quote(host)} --port {port}",
            }
            return {
                "status": "success",
                "content": [{"text": json.dumps(a2a_payload, indent=2)}],
                **a2a_payload,
            }

        if target == "mcp":
            from fastmcp.utilities.mcp_server_config import MCPServerConfig

            fastmcp_path = resolved_dir / "fastmcp.json"
            if not fastmcp_path.is_file():
                _atomic_write_text(
                    fastmcp_path,
                    _render_fastmcp_json(host=host, port=port, transport="http"),
                )
            mcp_cfg = MCPServerConfig.from_file(fastmcp_path)

            mcp_pid: int | None = None
            if start_server:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        str(resolved_dir / "agent.py"),
                        "--serve",
                        "mcp",
                        "--host",
                        host,
                        "--port",
                        str(port),
                    ],
                    cwd=str(resolved_dir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                mcp_pid = proc.pid

            mcp_payload: ConfigDict = {
                "status": "success",
                "target": "mcp",
                "agent_name": effective_name,
                "namespace": safe_ns,
                "project_path": str(resolved_dir),
                "fastmcp_config": str(fastmcp_path),
                "entrypoint": f"{mcp_cfg.source.path}:{mcp_cfg.source.entrypoint}",
                "endpoint_url": f"http://{host}:{port}/mcp/",
                "started": start_server,
                "pid": mcp_pid,
                "command": f"fastmcp run {shlex.quote(str(fastmcp_path))} --transport http --host {shlex.quote(host)} --port {port}",
            }
            return {
                "status": "success",
                "content": [{"text": json.dumps(mcp_payload, indent=2)}],
                **mcp_payload,
            }

        if target == "agentcore":
            ac_pkg = importlib.import_module("strands_agentcore_tools")
            ac_configure = cast(Callable[..., ConfigDict], getattr(ac_pkg, "configure"))
            ac_launch = cast(Callable[..., ConfigDict], getattr(ac_pkg, "launch"))

            ac_name = re.sub(r"[^a-zA-Z0-9_]", "_", effective_name)
            if not ac_name or not ac_name[0].isalpha():
                ac_name = f"agent_{ac_name}"
            ac_name = ac_name[:48]

            prev_cwd = Path.cwd()
            try:
                os.chdir(resolved_dir)
                cfg_result = ac_configure(
                    action="configure",
                    entrypoint=str(resolved_dir / "agent.py"),
                    agent_name=ac_name,
                    execution_role=execution_role,
                    ecr_repository=ecr_repository,
                    memory_mode=memory_mode,
                    protocol=protocol,
                    region=region,
                    source_path=str(resolved_dir),
                )
                launch_result: ConfigDict | None = None
                if launch_agentcore and cfg_result.get("status") == "success":
                    launch_result = ac_launch(
                        action="launch",
                        agent_name=ac_name,
                        mode=agentcore_mode,
                        auto_update_on_conflict=True,
                        env_vars=env_vars,
                        region=region,
                    )
            finally:
                os.chdir(prev_cwd)

            ac_payload: ConfigDict = {
                "status": str(cfg_result.get("status") or "success"),
                "target": "agentcore",
                "agent_name": ac_name,
                "namespace": safe_ns,
                "project_path": str(resolved_dir),
                "configure_result": cfg_result,
                "launch_result": launch_result,
            }
            return {
                "status": str(ac_payload["status"]),
                "content": [{"text": json.dumps(ac_payload, indent=2, default=str)}],
                **ac_payload,
            }

        return {
            "status": "error",
            "content": [{"text": f"Unsupported deploy target: {target}"}],
        }
    except Exception as exc:
        return {
            "status": "error",
            "content": [{"text": f"deploy_agent ({target}) failed: {exc}"}],
            "error": str(exc),
        }


__all__ = [
    "ConfigDict",
    "ConfigMapping",
    "GeminiToolSpec",
    "ModelFactory",
    "agent_from_config",
    "build_agent_from_config",
    "build_subagent_tool_from_config",
    "clear_agent_configs",
    "coerce_gemini_tools",
    "config_to_preset",
    "deploy_agent",
    "get_agent_config",
    "inject_agent",
    "is_config_mapping",
    "is_object_sequence",
    "list_agent_configs",
    "load_agent_config_dict",
    "materialize_agent_bundle",
    "register_agent_config",
    "resolve_agent_tools",
]
