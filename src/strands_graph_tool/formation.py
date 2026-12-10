# pyright: strict
"""Formation compiler and runner: a declarative topology -> native Strands multi-agent executors.

Duplicated from the working example in `v0-clone-blurple/orchestrator`
(`graph_tool.py` and `graph_activity.py`). The schema, the compiler, the edge conditions,
the gate hook and the event flattening are that code. What is left out is what only
exists inside that project's Temporal worker: the activity wrapper, heartbeats, session
queries, the desktop container and stream coalescing.

Everything here is the SDK's own surface
(https://strandsagents.com/docs/user-guide/sdk/multi-agent/graph/index.md,
https://strandsagents.com/docs/user-guide/sdk/multi-agent/swarm/index.md), checked against
strands-agents 1.64.0:

* ``GraphBuilder`` / ``Graph`` with ``add_node``, ``add_edge(condition=...)``,
  ``set_entry_point``, ``set_max_node_executions``, ``set_execution_timeout``,
  ``set_node_timeout``, ``reset_on_revisit``, ``set_graph_id`` and ``set_hook_providers``.
* ``Swarm`` with ``entry_point``, ``max_handoffs``, ``max_iterations``,
  ``execution_timeout``, ``node_timeout``, ``repetitive_handoff_detection_window`` and
  ``repetitive_handoff_min_unique_agents``.
* Nesting: ``GraphBuilder.add_node`` accepts any ``MultiAgentBase``, so a graph node may
  be a ``Graph`` or a ``Swarm`` at any depth. ``Swarm`` members must be ``Agent``
  instances (SDK constraint), so swarms hold agents / skill agents.
* Fan-in: Python graphs use OR semantics; "Waiting for All Dependencies" in the graph
  guide is a conditional edge over ``GraphState.results``. Every node with more than one
  incoming edge waits for all of them unless it opts into ``any``.
* Gates: ``BeforeNodeCallEvent.cancel_node`` (hooks). A cancelled node is FAILED, so
  nothing downstream of it runs.
* Execution is ``Graph.stream_async`` only. Native ``multiagent_*`` events are yielded
  with path-qualified ``node_id``.
* Skills are the SDK's own ``Skill`` objects, served to a node by the ``AgentSkills`` plugin.
* Context: each node agent carries ``ContextOffloader`` and a
  ``SummarizingConversationManager`` with proactive compression.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Optional, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator
from strands import Agent
from strands.agent import AgentResult
from strands.agent.conversation_manager import SummarizingConversationManager
from strands.hooks import BeforeNodeCallEvent, HookProvider, HookRegistry
from strands.models.model import Model
from strands.multiagent import GraphBuilder, GraphResult, MultiAgentResult, Status, Swarm
from strands.multiagent.base import MultiAgentBase, NodeResult
from strands.multiagent.graph import Graph, GraphState
from strands.storage import Storage
from strands.vended_plugins.context_offloader import ContextOffloader
from strands.vended_plugins.skills import AgentSkills, Skill

logger = logging.getLogger(__name__)


class FormationError(ValueError):
    """A bad topology or an unknown name. Running it again cannot fix it."""


# ---------------------------------------------------------------------------
# Schema (the tool contract)
# ---------------------------------------------------------------------------


class Gate(BaseModel):
    """Run this node only if another node in the same graph passed."""

    model_config = ConfigDict(extra="forbid")

    node: str = Field(description="Id of the gate node in the same graph (a QA / review node). The gate sees only its dependencies' final answers, never their tool calls.")
    contains: str = Field(
        description=(
            "Text the gate node's final answer must contain to pass, e.g. 'VERDICT: PASS'. "
            "Instruct the gate node to emit exactly this token when it approves."
        )
    )


class EdgeWhen(BaseModel):
    """Route along this edge only when the source's answer matches."""

    model_config = ConfigDict(extra="forbid")

    contains: Optional[str] = Field(default=None, description="Follow the edge only if the source's answer contains this text.")
    not_contains: Optional[str] = Field(default=None, description="Follow the edge only if the source's answer does not contain this text.")


class Edge(BaseModel):
    """A dependency: ``to`` runs after ``from`` completes."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: str = Field(alias="from", description="Source node id (same graph).")
    to: str = Field(description="Target node id (same graph).")
    when: Optional[EdgeWhen] = Field(default=None, description="Optional routing condition on the source's answer.")


class Member(BaseModel):
    """A swarm member: an agent or a skill agent (Strands swarms hold agents only)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Unique member name; other members hand off to it by this name. Handoffs stay inside this swarm; the swarm's final answer flows to the next graph node automatically.")
    type: Literal["agent", "skill_agent"] = Field(default="agent", description="'agent' or 'skill_agent'.")
    description: str = Field(default="", description="What this member is for. The swarm shows it to every member to choose handoffs.")
    instructions: Optional[str] = Field(default=None, description="System prompt. Required for 'agent'; added after the skill for 'skill_agent'.")
    skill: Optional[str] = Field(default=None, description="'skill_agent' only: the registered skill this member runs (its SKILL.md becomes the prompt).")
    tools: Optional[list[str]] = Field(
        default=None,
        description="Names of the tools this member needs, from the tools available to the formation. Omit to give it all of them; [] for none.",
    )
    mcp_servers: Optional[list[str]] = Field(default=None, description="MCP server names whose tools this member gets. Omit for none.")
    skills: Optional[list[str]] = Field(default=None, description="Skill names loaded on demand through a scoped 'skills' tool. Omit for none.")

    @model_validator(mode="before")
    @classmethod
    def _infer_member_type(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = cast(dict[str, Any], data)
        if raw.get("skill") and raw.get("type") in (None, "", "agent"):
            return {**raw, "type": "skill_agent"}
        return raw


class SwarmSpec(BaseModel):
    """Self-organizing team: members hand off to each other until one answers."""

    model_config = ConfigDict(extra="forbid")

    agents: list[Member] = Field(description="Members (at least one).")
    entry_point: Optional[str] = Field(default=None, description="Member id that receives the task first. Default: the first member.")
    max_handoffs: Optional[int] = Field(default=None, description="Maximum handoffs (SDK default 20).")
    max_iterations: Optional[int] = Field(default=None, description="Maximum member executions (SDK default 20).")
    execution_timeout: Optional[float] = Field(default=None, description="Swarm wall clock in seconds (SDK default 900).")
    node_timeout: Optional[float] = Field(default=None, description="Per-member timeout in seconds (SDK default 300).")
    repetitive_handoff_detection_window: Optional[int] = Field(default=None, description="Recent handoffs to inspect for ping-pong; 0 disables (SDK default 0).")
    repetitive_handoff_min_unique_agents: Optional[int] = Field(default=None, description="Minimum distinct members required within that window.")


class Node(BaseModel):
    """One graph node. ``type`` selects the executor."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Unique id within its graph.")
    type: Literal["agent", "skill_agent", "swarm", "graph"] = Field(
        default="agent",
        description="'agent' (needs instructions), 'skill_agent' (needs skill), 'swarm' (needs swarm), 'graph' (needs graph: a nested formation).",
    )
    description: Optional[str] = Field(default=None, description="What this node is responsible for (shown live in the UI).")
    instructions: Optional[str] = Field(default=None, description="System prompt for 'agent'; extra guidance appended after the skill for 'skill_agent'.")
    skill: Optional[str] = Field(default=None, description="'skill_agent' only: the registered skill this node runs.")
    tools: Optional[list[str]] = Field(
        default=None,
        description="Names of the tools this node needs, from the tools available to the formation. Omit to give it all of them; [] for none.",
    )
    mcp_servers: Optional[list[str]] = Field(default=None, description="MCP server names whose tools this node gets. Omit for none.")
    skills: Optional[list[str]] = Field(default=None, description="Skill names loaded on demand through a scoped 'skills' tool. Omit for none.")
    swarm: Optional[SwarmSpec] = Field(default=None, description="'swarm' only.")
    graph: Optional["Formation"] = Field(default=None, description="'graph' only: a nested formation (same shape as the top level, any depth).")
    wait: Literal["all", "any"] = Field(
        default="all",
        description="With several incoming edges: 'all' waits for every dependency (default), 'any' runs after the first.",
    )
    requires: Optional[list[Gate]] = Field(default=None, description="Gates: skip this node (and its downstream) unless each gate node passed.")

    @model_validator(mode="before")
    @classmethod
    def _infer_node_type(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = cast(dict[str, Any], data)
        explicit = raw.get("type")
        if explicit in (None, ""):
            if raw.get("graph") is not None:
                return {**raw, "type": "graph"}
            if raw.get("swarm") is not None:
                return {**raw, "type": "swarm"}
            if raw.get("skill"):
                return {**raw, "type": "skill_agent"}
        elif explicit == "agent" and raw.get("skill") and raw.get("graph") is None and raw.get("swarm") is None:
            return {**raw, "type": "skill_agent"}
        return raw


class Formation(BaseModel):
    """A graph of nodes and dependency edges."""

    model_config = ConfigDict(extra="forbid")

    nodes: list[Node] = Field(description="Nodes (at least one).")
    edges: list[Edge] = Field(default_factory=list[Edge], description="Dependencies. Nodes with no edge between them run in parallel.")
    entry_points: Optional[list[str]] = Field(default=None, description="Start nodes. Default: nodes with no incoming edge.")
    max_node_executions: Optional[int] = Field(default=None, description="Cap on total node executions (needed for cyclic graphs).")
    execution_timeout: Optional[float] = Field(default=None, description="Graph wall clock in seconds.")
    node_timeout: Optional[float] = Field(default=None, description="Per-node timeout in seconds.")
    reset_on_revisit: Optional[bool] = Field(default=None, description="Cyclic graphs: reset a node's conversation each time it is revisited.")


Node.model_rebuild()


# ---------------------------------------------------------------------------
# Topology -> executors
# ---------------------------------------------------------------------------


class NodeKind(str, Enum):
    AGENT = "agent"
    SKILL_AGENT = "skill_agent"
    SWARM = "swarm"
    GRAPH = "graph"


@dataclass
class PlannedNode:
    """One declared node, path-qualified, for the live topology frame."""

    node_id: str
    label: str
    parent_id: str | None
    node_type: str
    skill: str | None = None
    tools: list[str] = field(default_factory=list[str])
    description: str | None = None


@dataclass
class Compiled:
    """The executor tree plus everything the activity must release afterwards."""

    root: Graph
    planned: list[PlannedNode]
    edges: list[dict[str, str]]
    agents: list[Agent]


def _output_text(state: GraphState, node_id: str) -> str | None:
    result = state.results.get(node_id)
    if result is None or result.status != Status.COMPLETED:
        return None
    return str(result).strip()


def _edge_condition(
    dependencies: list[str],
    source: str,
    contains: str | None,
    not_contains: str | None,
) -> Callable[[GraphState], bool] | None:
    """AND fan-in over ``dependencies`` plus this edge's routing predicate."""
    if not dependencies and contains is None and not_contains is None:
        return None

    def condition(state: GraphState) -> bool:
        for dependency in dependencies:
            done = state.results.get(dependency)
            if done is None or done.status != Status.COMPLETED:
                return False
        if contains is None and not_contains is None:
            return True
        text = _output_text(state, source) or ""
        if contains is not None and contains not in text:
            return False
        if not_contains is not None and not_contains in text:
            return False
        return True

    return condition


class GateHook(HookProvider):
    """``requires`` gates: cancel a node unless its gate nodes passed.

    A gate passes when the gate node COMPLETED and its output contains the
    required text. Cancelling sets the node FAILED (``MultiAgentNodeCancelEvent``
    carries the message to the UI), and Python graphs never schedule the
    downstream of a failed node.
    """

    def __init__(self, requirements: Mapping[str, list[tuple[str, str]]]) -> None:
        self._requirements = requirements

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeNodeCallEvent, self._before)

    def _before(self, event: BeforeNodeCallEvent) -> None:
        gates = self._requirements.get(event.node_id)
        if not gates or not isinstance(event.source, Graph):
            return
        for gate, needle in gates:
            text = _output_text(event.source.state, gate)
            if text is None:
                event.cancel_node = f"Gate '{gate}' has not completed; '{event.node_id}' cannot run."
                return
            if needle not in text:
                event.cancel_node = (
                    f"Gate '{gate}' did not pass: its output does not contain {needle!r}. "
                    f"'{event.node_id}' and everything downstream of it were not run."
                )
                return


class FormationCompiler:
    """Builds one formation for one activity run.

    ``model_factory`` builds a fresh model per node (``None`` leaves the SDK default),
    ``tools`` is the tool registry nodes choose from by name, ``mcp`` the MCP client
    factories by server name, ``skills`` the registered skills by name, and ``storage``
    the offload backend.
    """

    def __init__(
        self,
        *,
        model_factory: Callable[[], Model] | None,
        tools: Mapping[str, Any],
        mcp: Mapping[str, Callable[[], Any]],
        skills: Mapping[str, Skill],
        storage: Storage | None,
        run_id: str,
    ) -> None:
        self._model_factory = model_factory
        self._skills = dict(skills)
        self._tools = dict(tools)
        self._mcp_factories = dict(mcp)
        self._mcp_clients: dict[str, Any] = {}
        self._storage = storage
        self._run_id = run_id
        self._planned: list[PlannedNode] = []
        self._edges: list[dict[str, str]] = []
        self._agents: list[Agent] = []

    # -- public -------------------------------------------------------------

    def compile(self, formation: Mapping[str, Any]) -> Compiled:
        root = self._graph(formation, path="", graph_id=self._run_id)
        return Compiled(root=root, planned=self._planned, edges=self._edges, agents=self._agents)

    # -- graphs and swarms ----------------------------------------------------

    def _graph(self, spec: Mapping[str, Any], *, path: str, graph_id: str) -> Graph:
        nodes: list[Mapping[str, Any]] = spec.get("nodes") or []
        if not nodes:
            raise FormationError(f"graph {graph_id!r} needs at least one node")
        ids: list[str] = [node["id"] for node in nodes]
        if len(set(ids)) != len(ids):
            raise FormationError(f"graph {graph_id!r} has duplicate node ids: {ids}")

        builder = GraphBuilder()
        builder.set_graph_id(graph_id)
        requirements: dict[str, list[tuple[str, str]]] = {}
        waits: dict[str, str] = {}
        for node in nodes:
            qualified = f"{path}{node['id']}"
            builder.add_node(self._executor(node, path=path), node["id"])
            waits[node["id"]] = node.get("wait") or "all"
            gates: list[Mapping[str, str]] = node.get("requires") or []
            for gate in gates:
                if gate["node"] not in ids:
                    raise FormationError(f"node {qualified!r} requires unknown gate node {gate['node']!r}")
            if gates:
                requirements[node["id"]] = [(gate["node"], gate["contains"]) for gate in gates]

        edges: list[Mapping[str, Any]] = spec.get("edges") or []
        incoming: dict[str, list[str]] = {}
        for edge in edges:
            for end in (edge["from"], edge["to"]):
                if end not in ids:
                    raise FormationError(f"graph {graph_id!r} edge references unknown node {end!r}")
            incoming.setdefault(edge["to"], []).append(edge["from"])
        for edge in edges:
            source: str = edge["from"]
            target: str = edge["to"]
            fan_in = incoming[target] if waits[target] == "all" and len(incoming[target]) > 1 else []
            when: Mapping[str, str | None] = edge.get("when") or {}
            builder.add_edge(
                source,
                target,
                condition=_edge_condition(fan_in, source, when.get("contains"), when.get("not_contains")),
            )
            self._edges.append({"from": f"{path}{source}", "to": f"{path}{target}"})

        entry_points: list[str] = spec.get("entry_points") or []
        for entry in entry_points:
            if entry not in ids:
                raise FormationError(f"graph {graph_id!r} entry point {entry!r} is not a node")
            builder.set_entry_point(entry)
        if spec.get("max_node_executions") is not None:
            builder.set_max_node_executions(int(spec["max_node_executions"]))
        if spec.get("execution_timeout") is not None:
            builder.set_execution_timeout(float(spec["execution_timeout"]))
        if spec.get("node_timeout") is not None:
            builder.set_node_timeout(float(spec["node_timeout"]))
        if spec.get("reset_on_revisit") is not None:
            builder.reset_on_revisit(bool(spec["reset_on_revisit"]))
        if requirements:
            builder.set_hook_providers([GateHook(requirements)])
        try:
            return builder.build()
        except ValueError as error:
            raise FormationError(f"graph {graph_id!r}: {error}") from error

    def _swarm(self, node: Mapping[str, Any], *, path: str) -> Swarm:
        spec: Mapping[str, Any] = node.get("swarm") or {}
        members: list[Mapping[str, Any]] = spec.get("agents") or []
        if len(members) < 1:
            raise FormationError(f"swarm {node['id']!r} needs swarm.agents")
        member_path = f"{path}{node['id']}/"
        agents: list[Agent] = []
        for member in members:
            kind: str = member.get("type") or NodeKind.AGENT.value
            if kind not in (NodeKind.AGENT.value, NodeKind.SKILL_AGENT.value):
                raise FormationError(
                    f"swarm member {member_path}{member['id']!r} is {kind!r}; Strands swarms hold agents "
                    "and skill agents only. Put the swarm inside a graph node instead."
                )
            member_agent = self._executor(member, path=member_path)
            if not isinstance(member_agent, Agent):
                raise FormationError(f"swarm member {member_path}{member['id']!r} did not build an agent")
            agents.append(member_agent)
        names = [agent.name for agent in agents]
        if len(set(names)) != len(names):
            raise FormationError(f"swarm {node['id']!r} has duplicate member ids: {names}")
        entry = None
        if spec.get("entry_point"):
            by_name = dict(zip(names, agents, strict=True))
            entry = by_name.get(spec["entry_point"])
            if entry is None:
                raise FormationError(f"swarm {node['id']!r} entry_point {spec['entry_point']!r} is not a member")
        kwargs: dict[str, Any] = {}
        for key, convert in (
            ("max_handoffs", int),
            ("max_iterations", int),
            ("execution_timeout", float),
            ("node_timeout", float),
            ("repetitive_handoff_detection_window", int),
            ("repetitive_handoff_min_unique_agents", int),
        ):
            if spec.get(key) is not None:
                kwargs[key] = convert(spec[key])
        return Swarm(agents, entry_point=entry, id=f"{self._run_id}:{path}{node['id']}", **kwargs)

    # -- nodes ------------------------------------------------------------------

    def _executor(self, node: Mapping[str, Any], *, path: str) -> Agent | MultiAgentBase:
        kind = node.get("type") or NodeKind.AGENT.value
        qualified = f"{path}{node['id']}"
        parent = path.rstrip("/") or None
        if kind == NodeKind.GRAPH.value:
            if not node.get("graph"):
                raise FormationError(f"graph node {qualified!r} needs a nested 'graph'")
            self._planned.append(PlannedNode(qualified, node["id"], parent, kind, description=node.get("description")))
            return self._graph(node["graph"], path=f"{qualified}/", graph_id=f"{self._run_id}:{qualified}")
        if kind == NodeKind.SWARM.value:
            self._planned.append(PlannedNode(qualified, node["id"], parent, kind, description=node.get("description")))
            return self._swarm(node, path=path)
        if kind not in (NodeKind.AGENT.value, NodeKind.SKILL_AGENT.value):
            raise FormationError(f"node {qualified!r} has unknown type {kind!r}")
        agent = self._agent(node, qualified=qualified, skill_agent=kind == NodeKind.SKILL_AGENT.value)
        self._planned.append(
            PlannedNode(
                qualified,
                node["id"],
                parent,
                kind,
                skill=node.get("skill"),
                tools=[name for name in agent.tool_registry.registry],
                description=node.get("description") or (node.get("instructions") or "")[:300] or None,
            )
        )
        return agent

    def _validate_names(self, qualified: str, field_name: str, names: list[str] | None, owned: Mapping[str, Any]) -> None:
        if names is None:
            return
        unknown = [name for name in names if name not in owned]
        if unknown:
            raise FormationError(
                f"node {qualified!r} {field_name} {unknown} are not available to formations. "
                f"Available: {sorted(owned)}"
            )

    @property
    def tool_names(self) -> list[str]:
        return sorted(self._tools)

    @property
    def mcp_server_names(self) -> list[str]:
        return sorted(self._mcp_factories)

    def build_agent(self, node: Mapping[str, Any]) -> Agent:
        """One standalone agent with a node's configuration (``use_agent``)."""
        return self._agent(node, qualified=node["id"], skill_agent=False)

    def _agent(self, node: Mapping[str, Any], *, qualified: str, skill_agent: bool) -> Agent:
        self._validate_names(qualified, "tools", node.get("tools"), self._tools)
        self._validate_names(qualified, "mcp_servers", node.get("mcp_servers"), self._mcp_factories)

        instructions = node.get("instructions") or ""
        node_skills: list[Skill] = []
        if skill_agent:
            skill_name = node.get("skill")
            skill = self._skills.get(skill_name) if skill_name else None
            if skill is None:
                raise FormationError(f"skill_agent {qualified!r} needs 'skill' set to a registered skill name")
            instructions = "\n\n".join(part for part in (skill.instructions, instructions) if part)
            node_skills.append(skill)
        if not instructions:
            raise FormationError(f"agent node {qualified!r} needs 'instructions'")

        selected_tools = list(self._tools) if node.get("tools") is None else list(node["tools"])
        selected_servers = list(node.get("mcp_servers") or [])
        tools: list[Any] = [self._tools[name] for name in selected_tools]
        for server in selected_servers:
            if server not in self._mcp_clients:
                self._mcp_clients[server] = self._mcp_factories[server]()
            tools.append(self._mcp_clients[server])

        plugins: list[Any] = [ContextOffloader(storage=self._storage)]
        skill_names: list[str] = node.get("skills") or []
        for name in skill_names:
            wanted = self._skills.get(name)
            if wanted is None:
                raise FormationError(f"node {qualified!r}: skill {name!r} is not a registered skill")
            node_skills.append(wanted)
        if node_skills:
            # The SDK's own skills plugin serves each skill's instructions and resource files.
            plugins.append(AgentSkills(skills=list(node_skills)))

        agent = Agent(
            model=self._model_factory() if self._model_factory is not None else None,
            system_prompt=instructions,
            tools=tools,
            name=node["id"],
            description=node.get("description"),
            plugins=plugins,
            conversation_manager=SummarizingConversationManager(proactive_compression=True),
            callback_handler=None,
        )
        self._agents.append(agent)
        return agent

    def release(self) -> None:
        """Tool-provider cleanup (MCP sessions) for every agent this run built."""
        for agent in self._agents:
            try:
                agent.cleanup()
            except Exception as error:  # noqa: BLE001 - cleanup must not mask the run's outcome
                logger.warning("formation agent cleanup failed for %s: %s", agent.name, error)


# ---------------------------------------------------------------------------
# Native event -> wire frames
# ---------------------------------------------------------------------------

# Strands' ModelStreamEvent.prepare() merges invocation_state into each delta,
# so leaf events carry live handles and cumulative state; never wire data.
_DROPPED_EVENT_KEYS = frozenset({
    "agent", "model", "request_state", "event_loop_cycle_id", "event_loop_cycle_trace",
    "event_loop_cycle_span", "event_loop_parent_cycle_id", "messages", "system_prompt", "tool_config",
})


def _wire(value: Any) -> Any:
    """JSON-safe copy using the SDK's own ``to_dict`` for result types."""
    if isinstance(value, (NodeResult, MultiAgentResult, AgentResult)):
        return value.to_dict()
    if isinstance(value, Status):
        return value.value
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        return {str(k): _wire(v) for k, v in mapping.items() if k not in _DROPPED_EVENT_KEYS}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire(item) for item in cast(Iterable[Any], value)]
    if isinstance(value, BaseException):
        return {"type": "exception", "message": str(value)}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


_LIFECYCLE_EVENT_KEYS = frozenset({
    "init_event_loop", "start", "start_event_loop", "complete", "force_stop", "current_tool_use",
})


def _leaf_event(event: dict[str, Any], *, keep_reasoning: bool = False) -> dict[str, Any]:
    """One leaf agent event as wire data, at the serialization boundary.

    Kept: ``TextStreamEvent`` text (``{"data": ...}``), raw tool-use starts and
    input fragments, ``message`` blocks carrying ``toolUse`` or ``toolResult``,
    ``tool_result``, native provider events (``perplexity`` / ``gemini``), and a
    ``tool_stream`` marker carrying only the nested call's ``tool_use``. When
    ``keep_reasoning=True`` (``use_skill``), ``ReasoningTextStreamEvent`` is
    kept as ``{"reasoningText": ...}``.

    Dropped, per the stream-history decision (persisting accumulated tool
    arguments or per-token reasoning on every fragment grows history past
    Temporal's 50 MB limit): ``tool_use_stream``, whose
    ``current_tool_use.input`` is the cumulative input re-sent per fragment;
    ``ReasoningTextStreamEvent`` when ``keep_reasoning=False`` (neither
    ``graph-run.ts`` nor ``use_agent`` reads ``reasoningText``); assistant text
    and reasoning blocks inside ``message`` (already streamed via deltas);
    event-loop lifecycle markers; the nested tool's own full sub-agent stream
    inside ``tool_stream``; and raw model chunks other than tool-use
    starts/fragments or native provider payloads.
    """
    kind = event.get("type")
    if kind == "tool_use_stream":
        return {}
    if kind == "tool_stream":
        stream: Any = event.get("tool_stream_event") or {}
        tool_use: dict[str, Any] = (
            (cast(dict[str, Any], stream).get("tool_use") or {}) if isinstance(stream, dict) else {}
        )
        return {
            "type": "tool_stream",
            "tool_stream_event": {"tool_use": {k: tool_use[k] for k in ("toolUseId", "name") if k in tool_use}},
        }
    if kind == "tool_result":
        return {"type": "tool_result", "tool_result": _wire(event.get("tool_result"))}
    if event.get("reasoning") or "reasoningText" in event or "reasoning_signature" in event:
        if keep_reasoning and isinstance(event.get("reasoningText"), str) and event["reasoningText"]:
            return {"reasoningText": event["reasoningText"]}
        return {}
    if isinstance(event.get("data"), str):
        return {"data": event["data"]} if event["data"] else {}
    msg: Any = event.get("message")
    if isinstance(msg, dict):
        message = cast(dict[str, Any], msg)
        content: Any = message.get("content")
        if not isinstance(content, list):
            return {}
        blocks: list[Any] = [
            _wire(b)
            for b in cast(list[Any], content)
            if isinstance(b, dict) and ("toolUse" in b or "toolResult" in b)
        ]
        if not blocks:
            return {}
        return {"message": {"role": message.get("role", "assistant"), "content": blocks}}
    if "result" in event:
        if keep_reasoning and event["result"] is not None:
            return {"result": {"message": {"content": [{"text": str(event["result"]).strip()}]}}}
        return {}
    if any(k in event for k in _LIFECYCLE_EVENT_KEYS):
        return {}
    raw_event: Any = event.get("event")
    if isinstance(raw_event, dict) and set(event) == {"event"}:
        raw = cast(dict[str, Any], raw_event)
        block_delta = cast(dict[str, Any], raw.get("contentBlockDelta") or {})
        delta = cast(dict[str, Any], block_delta.get("delta") or {})
        if (
            "contentBlockStart" in raw
            or "toolUse" in delta
            or "perplexity" in raw
            or "gemini" in raw
        ):
            return _wire(event)
        return {}
    return _wire(event)


def _trim_node_result(nr: Any) -> Any:
    """Keep only fields consumed by ``foldGraphEvent`` on ``multiagent_node_stop``."""
    if not isinstance(nr, dict):
        return nr
    node_result = cast(dict[str, Any], nr)
    trimmed: dict[str, Any] = {"status": node_result.get("status")}
    res: Any = node_result.get("result")
    if isinstance(res, dict):
        result = cast(dict[str, Any], res)
        if result.get("type") == "exception":
            trimmed["result"] = {"type": "exception", "message": result.get("message")}
        elif isinstance(result.get("message"), dict):
            msg = cast(dict[str, Any], result["message"])
            blocks: list[Any] = [
                b for b in cast(Iterable[Any], msg.get("content") or ())
                if isinstance(b, dict) and ("text" in b or "json" in b)
            ]
            trimmed["result"] = {"message": {"role": msg.get("role", "assistant"), "content": blocks}}
    return trimmed


def flatten(event: dict[str, Any], prefix: str = "", seen: set[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    """Native multi-agent event -> frames with path-qualified node ids.

    ``seen`` records ``(node_id, toolUseId)`` pairs whose ``tool_stream``
    marker was already published: the UI needs one "nested call running"
    marker per call, not one per nested event.
    """
    kind = event.get("type")
    if kind == "multiagent_node_stream":
        node_id = f"{prefix}{event['node_id']}"
        raw_inner: Any = event.get("event") or {}
        inner: dict[str, Any] | None = cast(dict[str, Any], raw_inner) if isinstance(raw_inner, dict) else None
        if inner is not None and str(inner.get("type", "")).startswith("multiagent_"):
            if inner.get("type") == "multiagent_result":
                return []
            return flatten(inner, f"{node_id}/", seen)
        leaf = _leaf_event(inner, keep_reasoning=True) if inner is not None else {}
        if leaf.get("type") == "tool_stream" and seen is not None:
            call = (node_id, str(leaf["tool_stream_event"]["tool_use"].get("toolUseId")))
            if call in seen:
                return []
            seen.add(call)
        return [{"type": "multiagent_node_stream", "node_id": node_id, "event": leaf}] if leaf else []
    if kind == "multiagent_handoff":
        return [{
            "type": "multiagent_handoff",
            "from_node_ids": [f"{prefix}{n}" for n in cast(list[str], event.get("from_node_ids") or [])],
            "to_node_ids": [f"{prefix}{n}" for n in cast(list[str], event.get("to_node_ids") or [])],
            "message": event.get("message"),
        }]
    if kind in ("multiagent_node_start", "multiagent_node_stop", "multiagent_node_cancel", "multiagent_node_interrupt"):
        frame = _wire(event)
        frame["node_id"] = f"{prefix}{event['node_id']}"
        if kind == "multiagent_node_stop" and "node_result" in frame:
            frame["node_result"] = _trim_node_result(frame["node_result"])
        # Graph reports any nested MultiAgentBase as node_type "multiagent";
        # graph_topology already declared the real kind (swarm / graph).
        if frame.get("node_type") == "multiagent":
            frame.pop("node_type")
        return [frame]
    # The root multiagent_result is consumed by the activity for its tool
    # result; per-node results already arrived on multiagent_node_stop.
    return []


def _summary(status: Status, results: dict[str, NodeResult], order: list[Any], error: str | None = None) -> str:
    lines = [f"Formation status: {status.value}"]
    if error:
        lines.append(f"Stopped: {error}")
    if order:
        lines.append("Execution order: " + " -> ".join(node.node_id for node in order))
    for node_id, node_result in results.items():
        lines.append(f"\n## {node_id} [{node_result.status.value}]\n{str(node_result).strip()}")
    return "\n".join(lines)

# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


async def stream_formation(
    task: str,
    formation: Formation,
    *,
    run_id: str,
    model_factory: Callable[[], Model] | None = None,
    tools: Mapping[str, Any] | None = None,
    mcp: Mapping[str, Callable[[], Any]] | None = None,
    skills: Mapping[str, Skill] | None = None,
    storage: Storage | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run a formation with ``Graph.stream_async`` and yield every frame as it happens.

    Frames:

    1. ``{"type": "graph_topology", graph_id, nodes, edges}`` before execution.
    2. Native ``multiagent_*`` events with path-qualified ``node_id``.
    3. ``{"status": "success" | "error", "content": [...]}`` at the end.
    """
    compiler = FormationCompiler(
        model_factory=model_factory,
        tools=tools or {},
        mcp=mcp or {},
        skills=skills or {},
        storage=storage,
        run_id=run_id,
    )
    try:
        compiled = compiler.compile(formation.model_dump(by_alias=True, exclude_none=True))
        yield {
            "type": "graph_topology",
            "graph_id": run_id,
            "nodes": [
                {"node_id": n.node_id, "label": n.label, "parent_id": n.parent_id,
                 "node_type": n.node_type, "skill": n.skill, "tools": n.tools}
                for n in compiled.planned
            ],
            "edges": compiled.edges,
        }
        final: GraphResult | None = None
        stopped: str | None = None
        markers: set[tuple[str, str]] = set()
        try:
            async for event in compiled.root.stream_async(task):
                if event.get("type") == "multiagent_result":
                    final = event["result"]
                for frame in flatten(event, seen=markers):
                    yield frame
        except Exception as error:  # noqa: BLE001 - Graph is fail-fast; its state is the outcome
            # Graph re-raises a failed or cancelled (gated) node after
            # emitting its cancel/stop frames; GraphState holds what ran.
            stopped = str(error)
        state = compiled.root.state
        if final is not None:
            text = _summary(final.status, final.results, final.execution_order)
            ok = final.status == Status.COMPLETED
        elif state.results:
            text = _summary(Status.FAILED, state.results, state.execution_order, stopped)
            ok = False
        else:
            raise FormationError(f"Formation failed before any node ran: {stopped or 'no result'}")
        yield {"status": "success" if ok else "error", "content": [{"text": text}]}
    finally:
        compiler.release()


__all__ = [
    "Compiled",
    "Edge",
    "EdgeWhen",
    "Formation",
    "FormationCompiler",
    "FormationError",
    "Gate",
    "GateHook",
    "Member",
    "Node",
    "PlannedNode",
    "SwarmSpec",
    "flatten",
    "stream_formation",
]
