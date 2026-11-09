# pyright: strict
"""Interactive 3-Column BYOK API Key Manager MCP App (`strands-api-keys`).

Implements the founder's 3-column multi-key BYOK table across all 11 model providers:
1. Column 1: Model Provider (provider name, prefix, default model, catalog size, configured key count).
2. Column 2: Official API Console Button (opens the provider's official API key console in a new tab via `OpenLink` and `target="_blank"`).
3. Column 3: Multi-Key Manager (masked password input, key label, project tag for tracking spend by project, model selector for tracking spend by model, agent routing assignment, `+ Add API Key` button, and live list of configured keys with `Remove` action).

Security invariant:
- All environment mutations flow through `strands_tools.environment.environment`.
- `byok_add_api_key` is registered with `@app.tool()` (`model=False`, `visibility=["app"]`) so the LLM agent cannot see or call the raw-key submission tool.
- Every tool and UI state payload masks secret values as `"[REDACTED]"` — the agent NEVER sees any API key value.
"""

from __future__ import annotations

from fastmcp.apps.app import FastMCPApp
from prefab_ui.actions import SetState, ShowToast
from prefab_ui.actions.mcp import CallTool
from prefab_ui.actions.navigation import OpenLink
from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    Badge,
    Button,
    Card,
    CardContent,
    CardHeader,
    CardTitle,
    Column,
    Heading,
    Input,
    Link,
    Muted,
    Row,
    Select,
    SelectOption,
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
    Text,
)
from prefab_ui.components.control_flow import ForEach, If
from prefab_ui.rx import ERROR, RESULT, STATE
from strands_harness.api_keys import (
    add_provider_api_key,
    assign_agent_to_provider_key,
    list_provider_api_keys,
    remove_provider_api_key,
)
from strands_harness.defaults import PROVIDER_CONSOLE_SPECS, PROVIDER_MODELS
from strands_server.ui_components.styles import HOUSE_CSS

app = FastMCPApp("strands-api-keys")


@app.tool(
    name="byok_list_keys",
    description="App-only backend: list redacted multi-key BYOK state across all 11 model providers.",
)
def byok_list_keys(namespace: str = "default") -> dict[str, object]:
    """Return redacted provider rows and per-provider key lists for the Prefab UI."""
    return list_provider_api_keys(namespace=namespace)


@app.tool(
    name="byok_add_api_key",
    description=(
        "App-only backend (hidden from LLM agent): add a new API key to a model provider via "
        "`strands_tools.environment` with optional label, project, model_id, and agent routing."
    ),
)
def byok_add_api_key(
    provider: str,
    api_key: str,
    label: str = "",
    project: str = "",
    model_id: str = "",
    assigned_agents: str = "",
    set_as_default: bool | None = None,
    namespace: str = "default",
) -> dict[str, object]:
    """Store an API key via `strands_tools.environment` and return updated redacted state."""
    mutation = add_provider_api_key(
        provider=provider,
        api_key=api_key,
        label=label or None,
        project=project or None,
        model_id=model_id or None,
        assigned_agents=assigned_agents or None,
        set_as_default=set_as_default,
        namespace=namespace,
    )
    state = list_provider_api_keys(namespace=namespace)
    return {
        **state,
        "last_mutation": mutation,
    }


@app.tool(
    name="byok_remove_api_key",
    description="App-only backend: remove a configured API key from a model provider via `strands_tools.environment`.",
)
def byok_remove_api_key(
    provider: str,
    key_id: str,
    namespace: str = "default",
) -> dict[str, object]:
    """Delete a scoped API key via `strands_tools.environment` and return updated redacted state."""
    mutation = remove_provider_api_key(
        provider=provider,
        key_id=key_id,
        namespace=namespace,
    )
    state = list_provider_api_keys(namespace=namespace)
    return {
        **state,
        "last_mutation": mutation,
    }


@app.tool(
    name="byok_assign_agent_key",
    description="App-only backend: bind an agent name to a provider key_id and model_id.",
)
def byok_assign_agent_key(
    agent_name: str,
    provider: str,
    key_id: str,
    model_id: str = "",
    project: str = "",
    namespace: str = "default",
) -> dict[str, object]:
    """Assign an agent to a specific provider key_id and model_id and return updated redacted state."""
    mutation = assign_agent_to_provider_key(
        agent_name=agent_name,
        provider=provider,
        key_id=key_id,
        model_id=model_id or None,
        project=project or None,
        namespace=namespace,
    )
    state = list_provider_api_keys(namespace=namespace)
    return {
        **state,
        "last_mutation": mutation,
    }


@app.tool(
    name="byok_list_configured_keys",
    model=True,
    description=(
        "Inspect configured BYOK API key metadata (key IDs, labels, projects, models, and assigned agents) "
        "across the 11 model providers. Secret values are ALWAYS masked as '[REDACTED]' and never exposed."
    ),
)
def byok_list_configured_keys(
    provider: str | None = None,
    namespace: str = "default",
) -> dict[str, object]:
    """Model-safe inspection tool returning only non-secret metadata (`value='[REDACTED]'`)."""
    return list_provider_api_keys(provider=provider, namespace=namespace)


@app.tool(
    name="byok_assign_agent",
    model=True,
    description=(
        "Assign an agent (by name) to an already-configured provider `key_id` and optional `model_id` / `project` "
        "without ever reading or exposing secret API key values."
    ),
)
def byok_assign_agent(
    agent_name: str,
    provider: str,
    key_id: str,
    model_id: str | None = None,
    project: str | None = None,
    namespace: str = "default",
) -> dict[str, object]:
    """Model-safe routing tool binding an agent to a configured provider key_id and model_id."""
    return assign_agent_to_provider_key(
        agent_name=agent_name,
        provider=provider,
        key_id=key_id,
        model_id=model_id,
        project=project,
        namespace=namespace,
    )


def _initial_ui_state(namespace: str = "default") -> dict[str, object]:
    snapshot = list_provider_api_keys(namespace=namespace)
    state: dict[str, object] = {
        "namespace": namespace,
        "providers": snapshot.get("providers", []),
        "keys_by_provider": snapshot.get("keys_by_provider", {}),
        "agent_assignments": snapshot.get("agent_assignments", {}),
        "summary": snapshot.get("summary", {}),
        "agent_bind_name": "",
        "agent_bind_provider": "google",
        "agent_bind_key_id": "default",
        "agent_bind_model_id": "google/gemini-4-argon",
        "agent_bind_project": "",
    }
    for p, spec in PROVIDER_CONSOLE_SPECS.items():
        p_slug = p.replace("-", "_")
        state[f"api_key_{p_slug}"] = ""
        state[f"label_{p_slug}"] = ""
        state[f"project_{p_slug}"] = ""
        state[f"model_{p_slug}"] = spec["default_model"]
        state[f"agents_{p_slug}"] = ""
    return state


def workspace(namespace: str = "default") -> PrefabApp:
    """Build the 3-column BYOK API Key Manager PrefabApp across all 11 model providers."""
    title = "Strands BYOK Multi-Key API Manager & Agent Model Router"
    refresh_action = CallTool(
        byok_list_keys,
        arguments={"namespace": STATE.namespace},
        on_success=[
            SetState("providers", RESULT.providers),
            SetState("keys_by_provider", RESULT.keys_by_provider),
            SetState("agent_assignments", RESULT.agent_assignments),
            SetState("summary", RESULT.summary),
        ],
        on_error=ShowToast(str(ERROR), variant="error"),
    )

    with Column(gap=4) as view:
        with Row(gap=3):
            Heading(title, level=2)
            Badge("Zero Agent Secret Exposure ([REDACTED])", variant="success")
            Badge("Powered by strands_tools.environment", variant="secondary")
            Button(
                "Refresh Keys",
                icon="refresh-cw",
                variant="outline",
                size="sm",
                on_click=refresh_action,
            )
        Muted(
            "Add unlimited API keys per model provider to track spending by project, by model, or by agent. "
            "Console buttons open the official provider console in a new browser tab. "
            "Keys are stored via strands_tools.environment and are NEVER visible to any agent."
        )

        with Table():
            with TableHeader():
                with TableRow():
                    TableHead("1. Model Provider & Default Model")
                    TableHead("2. Provider API Console (Opens in New Tab)")
                    TableHead("3. API Keys (Multi-Key by Project, Model & Agent Assignment)")
            with TableBody():
                for p, spec in PROVIDER_CONSOLE_SPECS.items():
                    p_slug = p.replace("-", "_")
                    provider_models = PROVIDER_MODELS.get(p, (spec["default_model"],))
                    key_field = f"api_key_{p_slug}"
                    label_field = f"label_{p_slug}"
                    project_field = f"project_{p_slug}"
                    model_field = f"model_{p_slug}"
                    agents_field = f"agents_{p_slug}"

                    with TableRow():
                        # COLUMN 1: Model Provider
                        with TableCell():
                            with Column(gap=1):
                                with Row(gap=2):
                                    Text(spec["display_name"])
                                    Badge(f"{p}/", variant="secondary")
                                Muted(f"Default: {spec['default_model']}")
                                Muted(
                                    f"Env: {spec['primary_env_var']} ({len(provider_models)} models)"
                                )

                        # COLUMN 2: Button to API Console (MUST open in a new tab)
                        with TableCell():
                            with Column(gap=2):
                                Button(
                                    spec["console_button_label"],
                                    icon="external-link",
                                    variant="outline",
                                    size="sm",
                                    on_click=OpenLink(spec["console_url"]),
                                )
                                Link(
                                    f"Open {spec['display_name']} Console in New Tab ↗",
                                    href=spec["console_url"],
                                    target="_blank",
                                )

                        # COLUMN 3: API Key Input + Multi-Key Spend/Agent Tagging + Key List
                        with TableCell():
                            with Column(gap=2):
                                with Row(gap=2):
                                    key_input = Input(
                                        input_type="password",
                                        name=key_field,
                                        placeholder=(
                                            f"Enter {spec['primary_env_var']} (hidden from agent)..."
                                        ),
                                    )
                                    label_input = Input(
                                        name=label_field,
                                        placeholder="Key label (e.g. prod, team-a)",
                                    )
                                    project_input = Input(
                                        name=project_field,
                                        placeholder="Project tag (track spend)",
                                    )
                                with Row(gap=2):
                                    with Select(
                                        name=model_field,
                                        value=spec["default_model"],
                                        placeholder="Select model for this key/agent...",
                                    ) as model_select:
                                        SelectOption(
                                            value="",
                                            label=f"All {spec['display_name']} models",
                                        )
                                        for m_id in provider_models:
                                            SelectOption(value=m_id, label=m_id)
                                    agents_input = Input(
                                        name=agents_field,
                                        placeholder="Assign agents (e.g. planner, coder)",
                                    )
                                    Button(
                                        "Add API Key",
                                        icon="plus",
                                        variant="default",
                                        size="sm",
                                        on_click=CallTool(
                                            byok_add_api_key,
                                            arguments={
                                                "provider": p,
                                                "api_key": key_input.rx,
                                                "label": label_input.rx,
                                                "project": project_input.rx,
                                                "model_id": model_select.rx,
                                                "assigned_agents": agents_input.rx,
                                                "namespace": STATE.namespace,
                                            },
                                            on_success=[
                                                SetState(key_field, ""),
                                                SetState(label_field, ""),
                                                SetState("providers", RESULT.providers),
                                                SetState(
                                                    "keys_by_provider",
                                                    RESULT.keys_by_provider,
                                                ),
                                                SetState(
                                                    "agent_assignments",
                                                    RESULT.agent_assignments,
                                                ),
                                                SetState("summary", RESULT.summary),
                                                ShowToast(
                                                    f"Added {spec['display_name']} API key ([REDACTED])",
                                                    variant="success",
                                                ),
                                            ],
                                            on_error=ShowToast(str(ERROR), variant="error"),
                                        ),
                                    )

                                # List of added keys for this provider (values always [REDACTED])
                                with ForEach(f"keys_by_provider.{p_slug}") as key_item:
                                    with Row(gap=2):
                                        Badge(str(key_item.label), variant="secondary")
                                        Badge(str(key_item.value), variant="outline")
                                        Text(str(key_item.env_var))
                                        with If(key_item.project):
                                            Badge(
                                                f"project: {key_item.project}",
                                                variant="info",
                                            )
                                        with If(key_item.model_id):
                                            Badge(
                                                f"model: {key_item.model_id}",
                                                variant="success",
                                            )
                                        with If(key_item.agents_display):
                                            Badge(
                                                f"agents: {key_item.agents_display}",
                                                variant="default",
                                            )
                                        Button(
                                            "Remove",
                                            variant="destructive",
                                            size="xs",
                                            on_click=CallTool(
                                                byok_remove_api_key,
                                                arguments={
                                                    "provider": p,
                                                    "key_id": key_item.key_id,
                                                    "namespace": STATE.namespace,
                                                },
                                                on_success=[
                                                    SetState("providers", RESULT.providers),
                                                    SetState(
                                                        "keys_by_provider",
                                                        RESULT.keys_by_provider,
                                                    ),
                                                    SetState(
                                                        "agent_assignments",
                                                        RESULT.agent_assignments,
                                                    ),
                                                    SetState("summary", RESULT.summary),
                                                    ShowToast(
                                                        f"Removed key from {spec['display_name']}",
                                                        variant="info",
                                                    ),
                                                ],
                                                on_error=ShowToast(
                                                    str(ERROR), variant="error"
                                                ),
                                            ),
                                        )

        with Card():
            with CardHeader():
                CardTitle("Assign Existing Provider Key & Model to an Agent")
            with CardContent():
                with Row(gap=2):
                    Input(
                        name="agent_bind_name",
                        placeholder="Agent name (e.g. brand_strategist)",
                    )
                    with Select(
                        name="agent_bind_provider",
                        value="google",
                        placeholder="Provider",
                    ):
                        for p, spec in PROVIDER_CONSOLE_SPECS.items():
                            SelectOption(value=p, label=spec["display_name"])
                    Input(
                        name="agent_bind_key_id",
                        placeholder="Key ID / Label (e.g. default, prod)",
                    )
                    Input(
                        name="agent_bind_model_id",
                        placeholder="Model ID (e.g. google/gemini-4-argon)",
                    )
                    Input(
                        name="agent_bind_project",
                        placeholder="Optional project tag",
                    )
                    Button(
                        "Assign Agent",
                        icon="check",
                        variant="secondary",
                        size="sm",
                        on_click=CallTool(
                            byok_assign_agent_key,
                            arguments={
                                "agent_name": STATE.agent_bind_name,
                                "provider": STATE.agent_bind_provider,
                                "key_id": STATE.agent_bind_key_id,
                                "model_id": STATE.agent_bind_model_id,
                                "project": STATE.agent_bind_project,
                                "namespace": STATE.namespace,
                            },
                            on_success=[
                                SetState("providers", RESULT.providers),
                                SetState("keys_by_provider", RESULT.keys_by_provider),
                                SetState(
                                    "agent_assignments", RESULT.agent_assignments
                                ),
                                SetState("summary", RESULT.summary),
                                ShowToast("Agent assigned to key & model", variant="success"),
                            ],
                            on_error=ShowToast(str(ERROR), variant="error"),
                        ),
                    )

    return PrefabApp(
        title=title,
        view=view,
        css=[HOUSE_CSS],
        state=_initial_ui_state(namespace=namespace),
        on_mount=refresh_action,
    )


@app.ui(
    "api_key_manager",
    description=(
        "Open the interactive 3-column BYOK API Key Manager table across all 11 model providers "
        "(Model Provider | Official API Console Button in New Tab | Multi-Key Input & Project/Model/Agent Routing). "
        "Backed by strands_tools.environment; the agent NEVER sees any API key values."
    ),
)
def api_key_manager(namespace: str = "default") -> PrefabApp:
    """Open the interactive 3-column BYOK API Key Manager MCP App."""
    return workspace(namespace=namespace)


@app.ui(
    "api_keys_workspace",
    description="Open the Strands BYOK Multi-Key API Manager & Agent Model Router workspace.",
)
def api_keys_workspace(namespace: str = "default") -> PrefabApp:
    """Alias UI entrypoint for the 3-column BYOK API Key Manager workspace."""
    return workspace(namespace=namespace)
