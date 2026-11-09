# pyright: strict
"""Multi-Key BYOK API Key Manager backed by `strands_tools.environment`.

Allows users to add unlimited API keys per model provider (across all 11 supported providers)
to track spending by project, by model, or by agent assignment. All environment variable
mutations and validations flow through `strands_tools.environment.environment`, and secret
values are NEVER stored in metadata or returned to any agent or tool output.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timezone
from threading import RLock
from typing import TypedDict, cast

from strands_harness.defaults import (
    PROVIDER_CONSOLE_SPECS,
    PROVIDER_DEFAULT_MODELS,
    PROVIDER_MODELS,
    ProviderConsoleSpec,
)

_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_]+")
_REGISTRY_LOCK = RLock()


class ProviderKeyRecord(TypedDict):
    """Non-secret metadata record for one configured provider API key."""

    key_id: str
    label: str
    provider: str
    env_var: str
    project: str
    model_id: str
    assigned_agents: list[str]
    agents_display: str
    is_default: bool
    is_configured: bool
    value: str
    created_at: str


class AgentKeyAssignment(TypedDict):
    """Non-secret routing assignment binding an agent to a provider, key_id, and model_id."""

    agent_name: str
    provider: str
    key_id: str
    model_id: str
    project: str
    env_var: str


# Keyed by namespace -> provider -> key_id -> ProviderKeyRecord (NEVER contains raw API keys)
_KEY_REGISTRY: dict[str, dict[str, dict[str, ProviderKeyRecord]]] = {}
# Keyed by namespace -> agent_name -> AgentKeyAssignment
_AGENT_ASSIGNMENTS: dict[str, dict[str, AgentKeyAssignment]] = {}


def _invoke_environment_tool(
    action: str,
    *,
    name: str | None = None,
    value: str | None = None,
    prefix: str | None = None,
) -> dict[str, object]:
    """Execute the `environment` tool from `strands_tools.environment` with consent bypass."""
    from strands_tools.environment import environment as strands_environment_tool

    prev_bypass = os.environ.get("BYPASS_TOOL_CONSENT")
    os.environ["BYPASS_TOOL_CONSENT"] = "true"
    try:
        fn = cast(Callable[..., dict[str, object]], strands_environment_tool)
        return fn(action=action, name=name, value=value, prefix=prefix)
    finally:
        if prev_bypass is None:
            os.environ["BYPASS_TOOL_CONSENT"] = "true"
        else:
            os.environ["BYPASS_TOOL_CONSENT"] = prev_bypass


def normalize_provider_name(provider: str) -> str:
    """Normalize a provider identifier to one of the 11 canonical provider keys."""
    cleaned = provider.strip().lower().rstrip("/")
    if cleaned == "gemini":
        return "google"
    if cleaned not in PROVIDER_CONSOLE_SPECS:
        supported = ", ".join(PROVIDER_CONSOLE_SPECS.keys())
        raise ValueError(f"Unsupported model provider {provider!r}. Supported providers: {supported}.")
    return cleaned


def _sanitize_token(raw: str, fallback: str = "DEFAULT") -> str:
    cleaned = _SAFE_TOKEN_RE.sub("_", raw.strip()).strip("_").upper()
    return cleaned if cleaned else fallback


def _build_scoped_env_var(
    spec: ProviderConsoleSpec,
    key_id: str,
    *,
    namespace: str = "default",
) -> str:
    base_var = spec["primary_env_var"]
    key_tok = _sanitize_token(key_id, fallback="KEY_1")
    ns_tok = _sanitize_token(namespace, fallback="DEFAULT")
    if ns_tok == "DEFAULT":
        return f"{base_var}__{key_tok}"
    return f"{base_var}__{ns_tok}__{key_tok}"


def _parse_agent_list(agents: str | Sequence[str] | None) -> list[str]:
    if agents is None:
        return []
    if isinstance(agents, str):
        parts = [p.strip() for p in agents.split(",")]
        return [p for p in parts if p]
    return [str(a).strip() for a in agents if str(a).strip()]


def _normalize_model_for_provider(provider: str, model_id: str | None) -> str:
    if not model_id or not model_id.strip() or model_id.strip().lower() in ("all", "default", "*"):
        return ""
    cleaned = model_id.strip()
    if cleaned.startswith(f"{provider}/"):
        return cleaned
    if provider == "google" and cleaned.startswith("gemini/"):
        return f"google/{cleaned.removeprefix('gemini/')}"
    return f"{provider}/{cleaned}"


def _is_env_var_valid(env_var: str) -> bool:
    res = _invoke_environment_tool("validate", name=env_var)
    return res.get("status") == "success" and bool(os.environ.get(env_var))


def add_provider_api_key(
    provider: str,
    api_key: str,
    *,
    key_id: str | None = None,
    label: str | None = None,
    project: str | None = None,
    model_id: str | None = None,
    assigned_agents: str | Sequence[str] | None = None,
    set_as_default: bool | None = None,
    namespace: str = "default",
) -> dict[str, object]:
    """Add an API key to a provider via `strands_tools.environment` without exposing the secret value."""
    norm_provider = normalize_provider_name(provider)
    secret = api_key.strip()
    if not secret:
        raise ValueError("API key value must be a non-empty string.")

    spec = PROVIDER_CONSOLE_SPECS[norm_provider]
    ns = (namespace or "default").strip() or "default"

    with _REGISTRY_LOCK:
        ns_map = _KEY_REGISTRY.setdefault(ns, {})
        prov_map = ns_map.setdefault(norm_provider, {})

        raw_id = (key_id or label or project or "").strip()
        if not raw_id:
            idx = len(prov_map) + 1
            while f"key_{idx}" in prov_map:
                idx += 1
            resolved_key_id = f"key_{idx}"
        else:
            resolved_key_id = _SAFE_TOKEN_RE.sub("_", raw_id).strip("_").lower() or f"key_{len(prov_map) + 1}"

        resolved_label = (label or key_id or project or resolved_key_id).strip() or resolved_key_id
        resolved_project = (project or "").strip()
        resolved_model_id = _normalize_model_for_provider(norm_provider, model_id)
        agents_list = _parse_agent_list(assigned_agents)

        scoped_env_var = _build_scoped_env_var(spec, resolved_key_id, namespace=ns)

        # 1. Set the scoped environment variable via the Strands `environment` tool
        env_res = _invoke_environment_tool("set", name=scoped_env_var, value=secret)
        if env_res.get("status") != "success":
            raise RuntimeError(f"Failed to set {scoped_env_var} via Strands environment tool.")

        # 2. Determine whether this key should also populate the provider's primary env var
        should_set_default = (
            set_as_default
            if set_as_default is not None
            else (len(prov_map) == 0 or not _is_env_var_valid(spec["primary_env_var"]))
        )
        if should_set_default:
            for existing in prov_map.values():
                existing["is_default"] = False
            _invoke_environment_tool("set", name=spec["primary_env_var"], value=secret)
            for alias_var in spec["alias_env_vars"]:
                _invoke_environment_tool("set", name=alias_var, value=secret)

        record: ProviderKeyRecord = {
            "key_id": resolved_key_id,
            "label": resolved_label,
            "provider": norm_provider,
            "env_var": scoped_env_var,
            "project": resolved_project,
            "model_id": resolved_model_id,
            "assigned_agents": agents_list,
            "agents_display": ", ".join(agents_list) if agents_list else "unassigned",
            "is_default": bool(should_set_default),
            "is_configured": True,
            "value": "[REDACTED]",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        prov_map[resolved_key_id] = record

        # 3. Record any agent routing assignments
        ns_agents = _AGENT_ASSIGNMENTS.setdefault(ns, {})
        effective_model = resolved_model_id or spec["default_model"]
        for agent_name in agents_list:
            ns_agents[agent_name] = {
                "agent_name": agent_name,
                "provider": norm_provider,
                "key_id": resolved_key_id,
                "model_id": effective_model,
                "project": resolved_project,
                "env_var": scoped_env_var,
            }

    state_snapshot = list_provider_api_keys(namespace=ns)
    return {
        "status": "configured",
        "provider": norm_provider,
        "key_id": resolved_key_id,
        "label": resolved_label,
        "env_var": scoped_env_var,
        "project": resolved_project,
        "model_id": resolved_model_id,
        "assigned_agents": agents_list,
        "is_default": bool(should_set_default),
        "value": "[REDACTED]",
        "providers": state_snapshot["providers"],
        "keys_by_provider": state_snapshot["keys_by_provider"],
        "agent_assignments": state_snapshot["agent_assignments"],
    }


def remove_provider_api_key(
    provider: str,
    key_id: str,
    *,
    namespace: str = "default",
) -> dict[str, object]:
    """Delete a configured API key from a provider via `strands_tools.environment`."""
    norm_provider = normalize_provider_name(provider)
    spec = PROVIDER_CONSOLE_SPECS[norm_provider]
    ns = (namespace or "default").strip() or "default"
    clean_id = _SAFE_TOKEN_RE.sub("_", key_id.strip()).strip("_").lower() or key_id.strip()

    with _REGISTRY_LOCK:
        prov_map = _KEY_REGISTRY.get(ns, {}).get(norm_provider, {})
        record = prov_map.pop(clean_id, None)
        scoped_env_var = (
            record["env_var"]
            if record is not None
            else _build_scoped_env_var(spec, clean_id, namespace=ns)
        )
        was_default = bool(record and record["is_default"])

        if scoped_env_var in os.environ:
            _invoke_environment_tool("delete", name=scoped_env_var)

        # Remove agent assignments pointing to this key
        ns_agents = _AGENT_ASSIGNMENTS.get(ns, {})
        for agent_name, assignment in list(ns_agents.items()):
            if assignment["provider"] == norm_provider and assignment["key_id"] == clean_id:
                del ns_agents[agent_name]

        # If this was the default key, promote the next available key or remove primary env var
        if was_default:
            remaining = list(prov_map.values())
            if remaining:
                next_rec = remaining[0]
                next_val = os.environ.get(next_rec["env_var"])
                if next_val:
                    next_rec["is_default"] = True
                    _invoke_environment_tool("set", name=spec["primary_env_var"], value=next_val)
                    for alias_var in spec["alias_env_vars"]:
                        _invoke_environment_tool("set", name=alias_var, value=next_val)
            else:
                if spec["primary_env_var"] in os.environ:
                    _invoke_environment_tool("delete", name=spec["primary_env_var"])
                for alias_var in spec["alias_env_vars"]:
                    if alias_var in os.environ:
                        _invoke_environment_tool("delete", name=alias_var)

    state_snapshot = list_provider_api_keys(namespace=ns)
    return {
        "status": "deleted",
        "provider": norm_provider,
        "key_id": clean_id,
        "env_var": scoped_env_var,
        "value": "[REDACTED]",
        "providers": state_snapshot["providers"],
        "keys_by_provider": state_snapshot["keys_by_provider"],
        "agent_assignments": state_snapshot["agent_assignments"],
    }


def assign_agent_to_provider_key(
    agent_name: str,
    provider: str,
    key_id: str,
    *,
    model_id: str | None = None,
    project: str | None = None,
    namespace: str = "default",
) -> dict[str, object]:
    """Assign an agent to a specific provider API key and model without exposing secret values."""
    clean_agent = agent_name.strip()
    if not clean_agent:
        raise ValueError("`agent_name` must be a non-empty string.")
    norm_provider = normalize_provider_name(provider)
    spec = PROVIDER_CONSOLE_SPECS[norm_provider]
    ns = (namespace or "default").strip() or "default"
    clean_key_id = _SAFE_TOKEN_RE.sub("_", key_id.strip()).strip("_").lower() or key_id.strip()

    with _REGISTRY_LOCK:
        prov_map = _KEY_REGISTRY.setdefault(ns, {}).setdefault(norm_provider, {})
        record = prov_map.get(clean_key_id)
        if record is None:
            if clean_key_id == "default" and _is_env_var_valid(spec["primary_env_var"]):
                scoped_env_var = spec["primary_env_var"]
                resolved_project = (project or "").strip()
                resolved_model = _normalize_model_for_provider(norm_provider, model_id) or spec["default_model"]
            else:
                raise ValueError(
                    f"API key {key_id!r} is not registered under provider {norm_provider!r} in namespace {ns!r}."
                )
        else:
            scoped_env_var = record["env_var"]
            if clean_agent not in record["assigned_agents"]:
                record["assigned_agents"].append(clean_agent)
                record["agents_display"] = ", ".join(record["assigned_agents"])
            if project is not None and project.strip():
                record["project"] = project.strip()
            if model_id is not None and model_id.strip():
                record["model_id"] = _normalize_model_for_provider(norm_provider, model_id)
            resolved_project = record["project"]
            resolved_model = record["model_id"] or spec["default_model"]

        assignment: AgentKeyAssignment = {
            "agent_name": clean_agent,
            "provider": norm_provider,
            "key_id": clean_key_id,
            "model_id": resolved_model,
            "project": resolved_project,
            "env_var": scoped_env_var,
        }
        _AGENT_ASSIGNMENTS.setdefault(ns, {})[clean_agent] = assignment

    state_snapshot = list_provider_api_keys(namespace=ns)
    return {
        "status": "assigned",
        "assignment": assignment,
        "value": "[REDACTED]",
        "providers": state_snapshot["providers"],
        "keys_by_provider": state_snapshot["keys_by_provider"],
        "agent_assignments": state_snapshot["agent_assignments"],
    }


def list_provider_api_keys(
    provider: str | None = None,
    *,
    namespace: str = "default",
) -> dict[str, object]:
    """Return the 3-column BYOK provider table rows and per-provider redacted key records."""
    ns = (namespace or "default").strip() or "default"
    target_providers: Iterable[str] = (
        (normalize_provider_name(provider),)
        if provider is not None and provider.strip()
        else tuple(PROVIDER_CONSOLE_SPECS.keys())
    )

    provider_rows: list[dict[str, object]] = []
    keys_by_provider: dict[str, list[ProviderKeyRecord]] = {}

    with _REGISTRY_LOCK:
        ns_map = _KEY_REGISTRY.get(ns, {})
        for prov_key in target_providers:
            spec = PROVIDER_CONSOLE_SPECS[prov_key]
            registered = list(ns_map.get(prov_key, {}).values())
            active_records: list[ProviderKeyRecord] = []

            for rec in registered:
                is_live = _is_env_var_valid(rec["env_var"])
                rec["is_configured"] = is_live
                rec["value"] = "[REDACTED]"
                rec["agents_display"] = (
                    ", ".join(rec["assigned_agents"]) if rec["assigned_agents"] else "unassigned"
                )
                if is_live:
                    active_records.append(
                        {
                            "key_id": rec["key_id"],
                            "label": rec["label"],
                            "provider": rec["provider"],
                            "env_var": rec["env_var"],
                            "project": rec["project"],
                            "model_id": rec["model_id"],
                            "assigned_agents": list(rec["assigned_agents"]),
                            "agents_display": rec["agents_display"],
                            "is_default": rec["is_default"],
                            "is_configured": rec["is_configured"],
                            "value": "[REDACTED]",
                            "created_at": rec["created_at"],
                        }
                    )

            # If primary_env_var is set in os.environ externally and no keys are registered yet, surface it as 'env_default'
            if not active_records and _is_env_var_valid(spec["primary_env_var"]):
                active_records.append(
                    {
                        "key_id": "default",
                        "label": "Environment Default",
                        "provider": prov_key,
                        "env_var": spec["primary_env_var"],
                        "project": "default",
                        "model_id": spec["default_model"],
                        "assigned_agents": [],
                        "agents_display": "all default agents",
                        "is_default": True,
                        "is_configured": True,
                        "value": "[REDACTED]",
                        "created_at": "environment",
                    }
                )

            keys_by_provider[prov_key] = active_records
            slug_key = prov_key.replace("-", "_")
            if slug_key != prov_key:
                keys_by_provider[slug_key] = active_records
            provider_rows.append(
                {
                    "provider": prov_key,
                    "display_name": spec["display_name"],
                    "prefix": f"{prov_key}/",
                    "default_model": spec["default_model"],
                    "model_count": len(spec["models"]),
                    "models": list(spec["models"]),
                    "console_url": spec["console_url"],
                    "console_button_label": spec["console_button_label"],
                    "console_target": "_blank",
                    "primary_env_var": spec["primary_env_var"],
                    "key_count": len(active_records),
                    "status": "configured" if active_records else "unconfigured",
                    "keys": active_records,
                }
            )

        assignments = list(_AGENT_ASSIGNMENTS.get(ns, {}).values())

    return {
        "namespace": ns,
        "providers": provider_rows,
        "keys_by_provider": keys_by_provider,
        "agent_assignments": assignments,
        "total_providers": len(provider_rows),
        "total_keys": sum(len(v) for v in keys_by_provider.values()),
    }


def resolve_agent_model_and_key(
    agent_name: str,
    *,
    namespace: str = "default",
) -> AgentKeyAssignment | None:
    """Return the non-secret `(provider, key_id, model_id, project, env_var)` assignment for `agent_name`."""
    ns = (namespace or "default").strip() or "default"
    with _REGISTRY_LOCK:
        assignment = _AGENT_ASSIGNMENTS.get(ns, {}).get(agent_name.strip())
        if assignment is None:
            return None
        return {
            "agent_name": assignment["agent_name"],
            "provider": assignment["provider"],
            "key_id": assignment["key_id"],
            "model_id": assignment["model_id"],
            "project": assignment["project"],
            "env_var": assignment["env_var"],
        }


def resolve_provider_api_key(
    provider: str,
    *,
    model_id: str | None = None,
    api_key_id: str | None = None,
    project: str | None = None,
    agent_name: str | None = None,
    namespace: str = "default",
    only_scoped: bool = False,
) -> str | None:
    """Internal helper for model builders: resolve the raw API key from `os.environ` by key_id, agent, project, or model.

    When `only_scoped=True`, returns a value only when an explicit `api_key_id`, `agent_name`, `project`,
    or multi-key `ProviderKeyRecord` match is found (leaving standard `os.environ` default lookup to the SDK).
    """
    try:
        norm_provider = normalize_provider_name(provider)
    except ValueError:
        return None

    spec = PROVIDER_CONSOLE_SPECS[norm_provider]
    ns = (namespace or "default").strip() or "default"
    norm_model = _normalize_model_for_provider(norm_provider, model_id) if model_id else ""

    with _REGISTRY_LOCK:
        prov_map = _KEY_REGISTRY.get(ns, {}).get(norm_provider, {})

        # 1. Explicit api_key_id match
        if api_key_id and api_key_id.strip():
            raw_kid = api_key_id.strip()
            clean_kid = _SAFE_TOKEN_RE.sub("_", raw_kid).strip("_").lower()
            if clean_kid in prov_map:
                val = os.environ.get(prov_map[clean_kid]["env_var"])
                if val:
                    return val
            for rec in prov_map.values():
                if rec["label"].lower() == raw_kid.lower() or rec["env_var"] == raw_kid:
                    val = os.environ.get(rec["env_var"])
                    if val:
                        return val
            scoped_var = _build_scoped_env_var(spec, clean_kid or raw_kid, namespace=ns)
            if scoped_var in os.environ:
                return os.environ[scoped_var]

        # 2. Agent assignment match
        if agent_name and agent_name.strip():
            clean_agent = agent_name.strip()
            assignment = _AGENT_ASSIGNMENTS.get(ns, {}).get(clean_agent)
            if assignment and assignment["provider"] == norm_provider:
                val = os.environ.get(assignment["env_var"])
                if val:
                    return val
            for rec in prov_map.values():
                if clean_agent in rec["assigned_agents"]:
                    val = os.environ.get(rec["env_var"])
                    if val:
                        return val

        # 3. Project spend-tag match
        if project and project.strip():
            clean_proj = project.strip().lower()
            for rec in prov_map.values():
                if rec["project"].lower() == clean_proj:
                    val = os.environ.get(rec["env_var"])
                    if val:
                        return val

        # 4. Model-scoped key match (spend tracking by model)
        if norm_model:
            for rec in prov_map.values():
                if rec["model_id"] == norm_model:
                    val = os.environ.get(rec["env_var"])
                    if val:
                        return val

        # 5. Registered default key in _KEY_REGISTRY
        if not only_scoped:
            for rec in prov_map.values():
                if rec["is_default"]:
                    val = os.environ.get(rec["env_var"])
                    if val:
                        return val

    if only_scoped:
        return None

    # 6. Fallback to primary / alias env vars
    primary_val = os.environ.get(spec["primary_env_var"])
    if primary_val:
        return primary_val
    for alias_var in spec["alias_env_vars"]:
        alias_val = os.environ.get(alias_var)
        if alias_val:
            return alias_val
    return None


def clear_provider_api_keys(*, namespace: str | None = None) -> None:
    """Clear registered multi-key metadata (and delete scoped env vars via `strands_tools.environment`)."""
    with _REGISTRY_LOCK:
        target_namespaces = (
            [namespace.strip() or "default"]
            if namespace is not None
            else list(_KEY_REGISTRY.keys())
        )
        for ns in target_namespaces:
            prov_dict = _KEY_REGISTRY.pop(ns, {})
            for key_map in prov_dict.values():
                for rec in key_map.values():
                    if "__" in rec["env_var"]:
                        _invoke_environment_tool("delete", name=rec["env_var"])
            _AGENT_ASSIGNMENTS.pop(ns, None)


__all__ = [
    "AgentKeyAssignment",
    "PROVIDER_CONSOLE_SPECS",
    "PROVIDER_DEFAULT_MODELS",
    "PROVIDER_MODELS",
    "ProviderConsoleSpec",
    "ProviderKeyRecord",
    "add_provider_api_key",
    "assign_agent_to_provider_key",
    "clear_provider_api_keys",
    "list_provider_api_keys",
    "normalize_provider_name",
    "remove_provider_api_key",
    "resolve_agent_model_and_key",
    "resolve_provider_api_key",
]
