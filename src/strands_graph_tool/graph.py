# pyright: strict
"""The `graph` tool: run a multi-agent formation on the SDK's own Graph and Swarm.

The tool, its schema and its compiler are duplicated from the working example in
`v0-clone-blurple/orchestrator` (see `formation.py`). This module holds the tool itself and
the registries the rest of the package reads.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from strands import Agent
# strands 1.64.0 declares `JSONSchema = dict` (strands/types/tools.py), which strict mode reads as unknown.
from strands import tool  # pyright: ignore[reportUnknownVariableType]
from strands.models import Model, ModelRouter
from strands.vended_plugins.skills import Skill

from .agent_factory import ModelFactory, get_factory_tools, register_factory_tools
from .formation import Formation, stream_formation

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"


@lru_cache(maxsize=1)
def registered_skills() -> dict[str, Skill]:
    """Every skill under `src/skills` (plus `STRANDS_SKILLS_DIR` if set), as native SDK `Skill` objects."""
    found: dict[str, Skill] = {}
    roots: list[Path] = []
    if SKILLS_DIR.is_dir():
        roots.append(SKILLS_DIR)
    env_dir = os.environ.get("STRANDS_SKILLS_DIR", "").strip()
    if env_dir:
        extra = Path(env_dir).expanduser().resolve()
        if extra.is_dir() and extra != SKILLS_DIR.resolve():
            roots.append(extra)
    for root in roots:
        for skill in Skill.from_directory(root):
            found[skill.name] = skill
    return found


_MODEL_FACTORIES: dict[str, ModelFactory] = {}
_SKILLS_MAP: dict[str, object] = {}
_SKILLS_RUNTIME: dict[str, object] = {"base_model": None}
_SKILLS_ADDITIONAL_TOOLS: list[object] = []


def get_model_factories() -> dict[str, ModelFactory]:
    """Return a copy of the active model factory registry."""
    return dict(_MODEL_FACTORIES)


def configure_models(factories: Mapping[str, ModelFactory]) -> None:
    """Register trusted model factory callables by model_id."""
    _MODEL_FACTORIES.clear()
    _MODEL_FACTORIES.update(factories or {})


def configure_skills(
    skills: Iterable[object],
    *,
    base_agent_model: object = None,
    additional_tools: Sequence[object] | None = None,
    additional_tools_provider: Callable[[], Sequence[object]] | None = None,
    include_skill_allowed_tools: bool = True,
) -> None:
    """Register discovered SkillProperties for skill-backed workflow/graph/swarm nodes and `use_skill`."""
    _SKILLS_MAP.clear()
    skill_list = list(skills or [])
    for s in skill_list:
        s_name = getattr(s, "name", None)
        if isinstance(s_name, str) and s_name:
            _SKILLS_MAP[s_name] = s
    _SKILLS_RUNTIME["base_model"] = base_agent_model
    _SKILLS_ADDITIONAL_TOOLS.clear()
    if additional_tools:
        _SKILLS_ADDITIONAL_TOOLS.extend(additional_tools)

    if skill_list:
        try:
            from agentskills.models import SkillProperties
            from agentskills.tool.agent_skill import (
                create_skill_agent_tool,
                register_available_tools,
            )

            first_path_attr = getattr(skill_list[0], "path", None)
            first_path = Path(str(first_path_attr)) if first_path_attr is not None else Path(".")
            skills_dir = first_path.parent if first_path.exists() else Path(".")
            typed_skills = [cast(SkillProperties, s) for s in skill_list]
            typed_base_model: Model | ModelRouter | None = (
                base_agent_model
                if isinstance(base_agent_model, (Model, ModelRouter))
                else None
            )
            use_skill_tool: object = create_skill_agent_tool(
                typed_skills,
                skills_dir=skills_dir,
                base_agent_model=typed_base_model,
                additional_tools=list(_SKILLS_ADDITIONAL_TOOLS),
                additional_tools_provider=additional_tools_provider,
                include_skill_allowed_tools=include_skill_allowed_tools,
            )
            register_available_tools({"use_skill": use_skill_tool})
            register_factory_tools({"use_skill": use_skill_tool})
        except Exception:
            pass


def ensure_default_skills_configured() -> None:
    """Discover and configure default workspace skills if `configure_skills` has not yet populated `_SKILLS_MAP`."""
    if _SKILLS_MAP:
        return
    repo_root = Path(__file__).resolve().parents[2]
    sample_skills_dir = (
        repo_root / "src" / "strands_tools" / "sessions_and_skills" / "sample_agent_skills" / "skills"
    )
    main_skills_dir = repo_root / "src" / "skills"
    try:
        from agentskills import discover_skills

        discovered: list[object] = []
        seen: set[str] = set()
        for folder in (sample_skills_dir, main_skills_dir):
            if folder.exists():
                for skill_obj in discover_skills(folder):
                    if skill_obj.name not in seen:
                        discovered.append(skill_obj)
                        seen.add(skill_obj.name)
        if discovered:
            configure_skills(discovered)
    except Exception:
        pass


_SESSION_MODEL_FACTORY: list[Callable[[], Model] | None] = [None]


def configure_session_model(factory: Callable[[], Model] | None) -> None:
    """Install the model every formation node runs on when the caller is not a Strands agent.

    Called by the server with the model it was built with. A Strands agent that calls
    `graph` hands its own model to the nodes instead.
    """
    _SESSION_MODEL_FACTORY[0] = factory


def get_session_model() -> Model | None:
    """Build and return a fresh session `Model` instance from the configured factory, if set."""
    factory = _SESSION_MODEL_FACTORY[0]
    return factory() if factory is not None else None


@tool
async def graph(task: str, formation: Formation, agent: object | None = None) -> AsyncIterator[dict[str, Any]]:
    """Run a multi-agent formation (graph of agents, skill agents, swarms, and nested graphs) and stream every node live.

    Every node automatically inherits your active meta tools (`get_tags`, `search`,
    `get_schema`, `execute`) and runs on your current model. Never assign `tools` lists
    or name a model — instead, name any tools a node should use inside its `instructions`
    so the node inspects their schemas with `get_schema` and runs them via `execute`.

    Semantics: edges are dependencies. Nodes with no path between them run in
    parallel. A node with several incoming edges waits for all of them unless
    wait='any'. 'requires' gates skip a node and everything after it unless a gate
    node's answer contains the agreed token. A 'swarm' node is a team whose members
    hand off by name. A 'graph' node is a nested formation of the same shape (any
    depth), so a graph can contain swarms and graphs, and a swarm can sit anywhere
    in a graph. Each node receives the task plus the outputs of the nodes it depends on.

    Example:
    {"task": "Compare X and Y and write a brief", "formation": {
      "nodes": [
        {"id": "research", "type": "swarm", "description": "gather sources", "swarm": {"agents": [
          {"id": "searcher", "description": "finds sources", "instructions": "Use http_request via get_schema and execute to find sources; hand off to analyst."},
          {"id": "analyst", "description": "extracts facts", "instructions": "Extract facts and answer."}]}},
        {"id": "qa", "instructions": "Check the facts. End with 'VERDICT: PASS' or 'VERDICT: FAIL' and why."},
        {"id": "write", "type": "graph", "requires": [{"node": "qa", "contains": "VERDICT: PASS"}], "graph": {
          "nodes": [
            {"id": "draft", "type": "skill_agent", "skill": "<registered skill>"},
            {"id": "edit", "instructions": "Tighten the draft."}],
          "edges": [{"from": "draft", "to": "edit"}]}}],
      "edges": [{"from": "research", "to": "qa"}, {"from": "qa", "to": "write"}]}}

    Args:
        task: The complete, self-contained task. Nodes see only this, their instructions, and their dependencies' outputs.
        formation: The graph to run.
        agent: The calling Strands agent, supplied by the SDK.
    """
    model_factory: Callable[[], Model] | None
    tools: Mapping[str, Any]
    if isinstance(agent, Agent):
        caller_model = agent.model
        model_factory = lambda: caller_model  # noqa: E731 - the caller's own model, as the SDK's `Inherit` does
        tools = {name: item for name, item in agent.tool_registry.registry.items() if name != "graph"}
    else:
        model_factory = _SESSION_MODEL_FACTORY[0]
        tools = {name: item for name, item in get_factory_tools().items() if name != "graph"}
    async for frame in stream_formation(
        task,
        formation,
        run_id=f"graph-{uuid.uuid4().hex[:12]}",
        model_factory=model_factory,
        tools=tools,
        skills=registered_skills(),
    ):
        yield frame


__all__ = [
    "configure_models",
    "configure_session_model",
    "configure_skills",
    "ensure_default_skills_configured",
    "get_model_factories",
    "get_session_model",
    "graph",
    "registered_skills",
]
