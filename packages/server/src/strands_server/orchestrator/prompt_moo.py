# pyright: strict
"""`prompt_MoO`: the flow that puts the Mixture of Orchestrators to work.

1. The decision model rates every orchestrator. Every one rated at the set level is selected.
2. The Prompt Agent gets the prompt and the ratings, reasons over each orchestrator's place
   in the whole job, and writes a plan.
3. The user approves the plan. Nothing reaches an orchestrator before that. A revision goes
   back to the same Prompt Agent session.
4. The Prompt Agent loads the prompt-engineering skill and writes one engineered prompt per
   selected orchestrator.
5. Every selected orchestrator starts at the same time. Everything each one does is yielded
   as it happens.

Every part is the SDK's own:

* The Prompt Agent and the orchestrators are `create_harness()` agents.
* The plan and the prompts are structured output (`structured_output_model`).
* The orchestrators run as the entry nodes of one `Graph`, so they start together and
  `Graph.stream_async` carries every node's events (text, tool calls, reasoning, sub-agents).
"""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar, cast

from pydantic import BaseModel, Field
from strands import Agent
from strands.agent.agent_result import AgentResult
from strands.models.model import Model
from strands.multiagent import GraphBuilder, GraphResult
from strands.multiagent.base import NodeResult
from strands.vended_plugins.skills import Skill
from strands_harness import create_harness

from strands_graph_tool.formation import flatten
from strands_graph_tool.graph import registered_skills
from strands_server.domain_registry import DOMAINS, DomainName
from strands_server.orchestrator.domain_orchestrator import DomainOrchestrator
from strands_server.router.decider_router import RoutingDecision, StrandsDeciderRouter

PROMPT_ENGINEERING_SKILL = "prompt-engineering-patterns"

RunStatus = Literal["planning", "awaiting_approval", "running", "completed", "failed", "rejected"]
_TModel = TypeVar("_TModel", bound=BaseModel)


class OrchestratorAssignment(BaseModel):
    """One selected orchestrator's part of the plan."""

    orchestrator: str = Field(description="The domain orchestrator's name, exactly as given in the selected list.")
    role: str = Field(description="This orchestrator's place in the whole job.")
    depends_on: list[str] = Field(
        default_factory=list,
        description=(
            "Selected orchestrator names that MUST finish before this orchestrator starts. "
            "Leave empty (`[]`) to run immediately in parallel as a Graph entry point; "
            "list upstream orchestrator names to run sequentially after them and automatically receive their outputs."
        ),
    )
    steps: list[str] = Field(description="What it will do, in order.")


class MoOPlan(BaseModel):
    """The plan the user approves before anything runs."""

    title: str = Field(description="A short name for the job.")
    overview: str = Field(description="How the selected orchestrators divide and connect the work (parallel and/or sequential).")
    assignments: list[OrchestratorAssignment] = Field(description="One entry per selected orchestrator.")


def resolve_plan_edges(selected: Sequence[DomainName], plan: MoOPlan) -> list[tuple[str, str]]:
    """Validate `depends_on` across `plan.assignments` and return directed DAG edges `(source, target)`."""
    selected_set = set(selected)
    edges: list[tuple[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()
    indegree: dict[str, int] = {name: 0 for name in selected}
    adjacency: dict[str, list[str]] = {name: [] for name in selected}

    for assignment in plan.assignments:
        target = assignment.orchestrator
        if target not in selected_set:
            continue
        for source in assignment.depends_on:
            if source not in selected_set:
                raise ValueError(
                    f"Assignment for '{target}' depends on unselected orchestrator '{source}' "
                    f"(selected: {list(selected)})."
                )
            if source == target:
                raise ValueError(f"Assignment for '{target}' cannot depend on itself.")
            pair = (source, target)
            if pair in seen_edges:
                continue
            seen_edges.add(pair)
            edges.append(pair)
            adjacency[source].append(target)
            indegree[target] += 1

    queue: deque[str] = deque(name for name in selected if indegree[name] == 0)
    if not queue:
        raise ValueError("Plan dependency graph has no entry points (every orchestrator has a dependency).")

    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for nxt in adjacency[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if visited != len(selected):
        raise ValueError("Plan dependency graph contains a cycle; `depends_on` must form an acyclic DAG.")

    return edges


class OrchestratorPrompt(BaseModel):
    orchestrator: str = Field(description="The domain orchestrator's name, exactly as given in the selected list.")
    prompt: str = Field(description="The complete engineered prompt for this orchestrator.")


class OrchestratorPrompts(BaseModel):
    prompts: list[OrchestratorPrompt] = Field(description="One engineered prompt per selected orchestrator.")


@dataclass
class MoORun:
    """One `prompt_MoO` run, from the first prompt to the orchestrators' results."""

    run_id: str
    prompt: str
    decision: RoutingDecision | None = None
    selected: list[DomainName] = field(default_factory=list[DomainName])
    prompt_agent: Agent | None = None
    plan: MoOPlan | None = None
    status: RunStatus = "planning"
    prompts: dict[str, str] = field(default_factory=dict[str, str])
    results: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    live: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    # The background task that plans or runs this job, kept here so it is not garbage-collected.
    task: asyncio.Task[None] | None = None
    # Why the run failed, when it did.
    error: str | None = None


class PromptMoO:
    """Runs the `prompt_MoO` flow and keeps each run's state between its steps."""

    def __init__(
        self,
        *,
        router: StrandsDeciderRouter,
        orchestrators: Mapping[DomainName, DomainOrchestrator],
        model_factory: Callable[[], Model] | None,
    ) -> None:
        self.router = router
        self.orchestrators = orchestrators
        self.model_factory = model_factory
        self.runs: dict[str, MoORun] = {}

    def _build_prompt_agent(self) -> Agent:
        skill = registered_skills().get(PROMPT_ENGINEERING_SKILL)
        if skill is None:
            raise RuntimeError(f"The {PROMPT_ENGINEERING_SKILL!r} skill is not in src/skills.")
        skills: list[str | Path | Skill] = [skill]
        return create_harness(
            model=self.model_factory() if self.model_factory is not None else None,
            instructions=(
                "You are the Prompt Agent of a Mixture of Orchestrators. You are given a user prompt, the "
                "decision model's rating for every domain orchestrator, and the orchestrators that were "
                "selected. Reason over each selected orchestrator's place in the whole job.\n\n"
                "When designing the plan and writing prompts for selected `<domain>` orchestrators, keep in mind:\n"
                "- Orchestrators execute inside a native Strands `Graph` supporting **both concurrent and sequential execution** "
                "in the same run via `depends_on` on each `OrchestratorAssignment`:\n"
                "  - Set `depends_on: []` on independent orchestrators so they start immediately and run **concurrently in parallel**.\n"
                "  - Set `depends_on: [\"upstream_domain\", ...]` on any orchestrator that needs another orchestrator's outputs "
                "(e.g., `data` modeling or auditing findings fetched by `research`/`bio`/`care`, or `devops` implementing from a prior "
                "research/design stage). Strands `Graph` waits until every listed dependency finishes and automatically delivers all "
                "upstream orchestrator outputs to the downstream orchestrator under `Inputs from previous nodes`.\n"
                "  - Keep dependencies acyclic (a valid DAG) with at least one entry point (`depends_on: []`). Never tell a downstream "
                "orchestrator to fetch upstream results from an empty inventory — tell it to consume the upstream orchestrator outputs "
                "delivered in its input.\n"
                "- Each `<domain>` orchestrator and ALL of its subagents (`subagent`, `use_skill`, `use_agent`, "
                "`graph` nodes, `swarm` members, `workflow` tasks) automatically inherit the exact same four "
                "domain CodeMode meta tools (`<domain>_get_tags`, `<domain>_search`, `<domain>_get_schema`, "
                "`<domain>_execute`) and parent LLM model.\n"
                "- Instruct orchestrators and subagents to ALWAYS call `<domain>_get_schema(tools=[...], detail=\"detailed\")` "
                "before calling `<domain>_execute` on unfamiliar tools, and remember `<domain>_execute` runs in a "
                "restricted Monty sandbox (`await call_tool(name, params_dict)` only — never shell/OS/stdlib imports).\n"
                "- Never instruct orchestrators to assign tool lists or subsets to subagents; instead, tell them to "
                "name the recommended tools directly in each subagent's task prompt or instructions."
            ),
            skills=skills,
            builtin_tools=[],
            session=False,
            memory=False,
            name="prompt_agent",
            callback_handler=None,
        )

    def get(self, run_id: str) -> MoORun:
        run = self.runs.get(run_id)
        if run is None:
            raise KeyError(f"Unknown prompt_MoO run {run_id!r}.")
        return run

    @staticmethod
    def _new_live_entry(name: str, status: str) -> dict[str, Any]:
        return {
            "orchestrator": name,
            "status": status,
            "current_tool": "",
            "tools_used": cast(list[str], []),
            "output": "",
            "reasoning": "",
        }

    @staticmethod
    async def _stream_structured(
        agent: Agent,
        prompt: str,
        *,
        output_model: type[_TModel],
        entry: dict[str, Any],
    ) -> _TModel:
        """Stream a native Strands `Agent.stream_async(..., structured_output_model=...)` call into `entry`."""
        final_result: AgentResult | None = None
        async for event in agent.stream_async(prompt, structured_output_model=output_model):
            if not isinstance(event, Mapping):
                continue
            event_map = cast(Mapping[str, Any], event)
            data: object = event_map.get("data")
            if isinstance(data, str) and data:
                entry["output"] = f"{entry.get('output', '')}{data}"
            reasoning: object = event_map.get("reasoningText")
            if isinstance(reasoning, str) and reasoning:
                entry["reasoning"] = f"{entry.get('reasoning', '')}{reasoning}"
            maybe_res: object = event_map.get("result")
            if isinstance(maybe_res, AgentResult):
                final_result = maybe_res
        parsed = final_result.structured_output if final_result is not None else None
        if not isinstance(parsed, output_model):
            raise RuntimeError(f"Agent {agent.name!r} did not return {output_model.__name__}.")
        return parsed

    def _create_planning_run(self, prompt: str) -> MoORun:
        run = MoORun(
            run_id=f"moo-{uuid.uuid4().hex[:12]}",
            prompt=prompt,
            status="planning",
            live={"decider": self._new_live_entry("decider", "routing")},
        )
        self.runs[run.run_id] = run
        return run

    async def _run_start(self, run: MoORun) -> MoORun:
        decider_entry = run.live.setdefault("decider", self._new_live_entry("decider", "routing"))
        decision: RoutingDecision | None = None
        async for event in self.router.stream_route(run.prompt):
            data: object = event.get("data")
            if isinstance(data, str) and data:
                decider_entry["output"] = f"{decider_entry.get('output', '')}{data}"
            reasoning: object = event.get("reasoningText")
            if isinstance(reasoning, str) and reasoning:
                decider_entry["reasoning"] = f"{decider_entry.get('reasoning', '')}{reasoning}"
            maybe_decision: object = event.get("decision")
            if isinstance(maybe_decision, RoutingDecision):
                decision = maybe_decision
        if decision is None:
            raise RuntimeError("The decision model did not return a routing decision.")
        selected: list[DomainName] = [name for name in DOMAINS if name in decision.active_namespaces]
        if not selected:
            raise RuntimeError(
                "The decision model rated no orchestrator at the set level for this prompt. "
                f"Ratings: {decision.scores}"
            )
        run.decision = decision
        run.selected = selected
        decider_entry["status"] = "completed"
        decider_entry["output"] = f"Selected orchestrators: {', '.join(selected)}"

        planner_entry = self._new_live_entry("prompt_agent", "planning")
        run.live["prompt_agent"] = planner_entry
        # The harness opens its MCP and skill resources on build, so the build runs off the event loop.
        prompt_agent = await asyncio.to_thread(self._build_prompt_agent)
        run.prompt_agent = prompt_agent
        plan = await self._stream_structured(
            prompt_agent,
            f"User prompt: {run.prompt}\n"
            f"Decision model ratings: {decision.scores}\n"
            f"Selected orchestrators: {selected}\n"
            "Write the plan. Include exactly one assignment per selected orchestrator. "
            "Use `depends_on` on each assignment to specify which orchestrators run concurrently (`depends_on: []`) "
            "and which run sequentially after upstream orchestrators (`depends_on: [...]`).",
            output_model=MoOPlan,
            entry=planner_entry,
        )
        resolve_plan_edges(selected, plan)
        run.plan = plan
        run.live = {}
        run.error = None
        run.status = "awaiting_approval"
        return run

    async def _drain_start(self, run: MoORun) -> None:
        try:
            await self._run_start(run)
        except Exception as error:  # noqa: BLE001 - recorded on the run; nothing is awaiting this task
            run.status = "failed"
            run.error = f"{type(error).__name__}: {error}"

    def start_in_background(self, prompt: str) -> MoORun:
        """Start planning asynchronously and return at once with `status == 'planning'`."""
        run = self._create_planning_run(prompt)
        run.task = asyncio.create_task(self._drain_start(run), name=f"prompt_moo_plan:{run.run_id}")
        return run

    async def start(self, prompt: str) -> MoORun:
        """Steps 1 and 2: ask the decision model, then have the Prompt Agent write the plan."""
        run = self._create_planning_run(prompt)
        try:
            return await self._run_start(run)
        except Exception as error:
            run.status = "failed"
            run.error = f"{type(error).__name__}: {error}"
            raise

    async def _run_revise(self, run: MoORun, feedback: str) -> MoORun:
        if run.prompt_agent is None:
            raise RuntimeError(f"Run {run.run_id} has no Prompt Agent session to revise.")
        planner_entry = run.live.setdefault("prompt_agent", self._new_live_entry("prompt_agent", "planning"))
        plan = await self._stream_structured(
            run.prompt_agent,
            f"The user did not approve the plan. Their feedback: {feedback}\n"
            "Rewrite the plan. Include exactly one assignment per selected orchestrator and keep `depends_on` acyclic.",
            output_model=MoOPlan,
            entry=planner_entry,
        )
        resolve_plan_edges(run.selected, plan)
        run.plan = plan
        run.live = {}
        run.error = None
        run.status = "awaiting_approval"
        return run

    async def _drain_revise(self, run: MoORun, feedback: str) -> None:
        try:
            await self._run_revise(run, feedback)
        except Exception as error:  # noqa: BLE001 - recorded on the run; nothing is awaiting this task
            run.status = "failed"
            run.error = f"{type(error).__name__}: {error}"

    def revise_in_background(self, run_id: str, feedback: str) -> MoORun:
        """Revise an unapproved plan asynchronously and return at once with `status == 'planning'`."""
        run = self.get(run_id)
        if run.status != "awaiting_approval":
            raise RuntimeError(f"Run {run_id} is {run.status}; only a plan awaiting approval can be revised.")
        run.status = "planning"
        run.error = None
        run.live = {"prompt_agent": self._new_live_entry("prompt_agent", "planning")}
        run.task = asyncio.create_task(self._drain_revise(run, feedback), name=f"prompt_moo_revise:{run.run_id}")
        return run

    async def revise(self, run_id: str, feedback: str) -> MoORun:
        """Step 3, not approved yet: the same Prompt Agent session rewrites the plan."""
        run = self.get(run_id)
        if run.status != "awaiting_approval":
            raise RuntimeError(f"Run {run_id} is {run.status}; only a plan awaiting approval can be revised.")
        run.status = "planning"
        run.error = None
        run.live = {"prompt_agent": self._new_live_entry("prompt_agent", "planning")}
        try:
            return await self._run_revise(run, feedback)
        except Exception as error:
            run.status = "failed"
            run.error = f"{type(error).__name__}: {error}"
            raise

    async def _run_review(self, run: MoORun, feedback: str) -> MoORun:
        if run.prompt_agent is None:
            raise RuntimeError(f"Run {run.run_id} has no Prompt Agent session to review.")
        planner_entry = run.live.setdefault("prompt_agent", self._new_live_entry("prompt_agent", "planning"))
        outputs = "\n\n".join(
            f"## {name} [{item['status']}]\n{item['output']}" for name, item in run.results.items()
        )
        plan = await self._stream_structured(
            run.prompt_agent,
            f"The orchestrators finished. Their results:\n\n{outputs}\n\n"
            f"The lead agent reviewed them and sent this feedback: {feedback}\n"
            "Write a new plan for the follow-up work. Include exactly one assignment per selected orchestrator "
            "and keep `depends_on` acyclic.",
            output_model=MoOPlan,
            entry=planner_entry,
        )
        resolve_plan_edges(run.selected, plan)
        run.plan = plan
        run.prompts = {}
        run.live = {}
        run.error = None
        run.status = "awaiting_approval"
        return run

    async def _drain_review(self, run: MoORun, feedback: str) -> None:
        try:
            await self._run_review(run, feedback)
        except Exception as error:  # noqa: BLE001 - recorded on the run; nothing is awaiting this task
            run.status = "failed"
            run.error = f"{type(error).__name__}: {error}"

    def review_in_background(self, run_id: str, feedback: str) -> MoORun:
        """Write a follow-up plan asynchronously and return at once with `status == 'planning'`."""
        run = self.get(run_id)
        if run.status not in ("completed", "failed"):
            raise RuntimeError(f"Run {run_id} is {run.status}; only a finished run can be reviewed.")
        run.status = "planning"
        run.error = None
        run.live = {"prompt_agent": self._new_live_entry("prompt_agent", "planning")}
        run.task = asyncio.create_task(self._drain_review(run, feedback), name=f"prompt_moo_review:{run.run_id}")
        return run

    async def review(self, run_id: str, feedback: str) -> MoORun:
        """After a run: the lead agent's feedback goes to the same Prompt Agent session, which writes a new plan.

        The run waits for the user's approval again. Nothing reaches an orchestrator until then.
        """
        run = self.get(run_id)
        if run.status not in ("completed", "failed"):
            raise RuntimeError(f"Run {run_id} is {run.status}; only a finished run can be reviewed.")
        run.status = "planning"
        run.error = None
        run.live = {"prompt_agent": self._new_live_entry("prompt_agent", "planning")}
        try:
            return await self._run_review(run, feedback)
        except Exception as error:
            run.status = "failed"
            run.error = f"{type(error).__name__}: {error}"
            raise

    def reject(self, run_id: str) -> MoORun:
        """Step 3, rejected: the run ends and nothing reaches an orchestrator."""
        run = self.get(run_id)
        if run.status != "awaiting_approval":
            raise RuntimeError(f"Run {run_id} is {run.status}; only a plan awaiting approval can be rejected.")
        run.status = "rejected"
        return run

    def _claim(self, run_id: str) -> MoORun:
        """Check that the plan is waiting for approval, and mark the run as running."""
        run = self.get(run_id)
        if run.status != "awaiting_approval":
            raise RuntimeError(f"Run {run_id} is {run.status}; only a plan awaiting approval can be approved.")
        run.status = "running"
        run.error = None
        run.results = {}
        run.live = {
            name: self._new_live_entry(name, "writing_prompts")
            for name in run.selected
        }
        return run

    @staticmethod
    def _record_live_frame(run: MoORun, frame: Mapping[str, Any]) -> None:
        """Fold a flattened multi-agent stream frame into `run.live` for live UI/model polling."""
        raw_node_id: object = frame.get("node_id")
        if not isinstance(raw_node_id, str) or not raw_node_id:
            return
        domain = raw_node_id.split("/", 1)[0]
        existing = run.live.get(domain)
        if existing is None:
            entry = PromptMoO._new_live_entry(domain, "running")
            run.live[domain] = entry
        else:
            entry = existing

        def _note_tool(tname: object) -> None:
            if not isinstance(tname, str) or not tname:
                return
            entry["current_tool"] = tname
            raw_used: object = entry.get("tools_used")
            if isinstance(raw_used, list):
                used_list = cast(list[str], raw_used)
            else:
                used_list = []
                entry["tools_used"] = used_list
            if tname not in used_list:
                used_list.append(tname)

        kind = frame.get("type")
        if kind == "multiagent_node_start":
            if raw_node_id == domain:
                entry["status"] = "running"
            return
        if kind == "multiagent_node_stream":
            leaf: object = frame.get("event")
            if not isinstance(leaf, Mapping):
                return
            leaf_map = cast(Mapping[str, Any], leaf)
            data: object = leaf_map.get("data")
            if isinstance(data, str) and data:
                entry["status"] = "running"
                entry["output"] = f"{entry.get('output', '')}{data}"
            reasoning: object = leaf_map.get("reasoningText")
            if isinstance(reasoning, str) and reasoning:
                entry["status"] = "running"
                entry["reasoning"] = f"{entry.get('reasoning', '')}{reasoning}"
            if leaf_map.get("type") == "tool_stream":
                tse: object = leaf_map.get("tool_stream_event")
                if isinstance(tse, Mapping):
                    tu: object = cast(Mapping[str, Any], tse).get("tool_use")
                    if isinstance(tu, Mapping):
                        _note_tool(cast(Mapping[str, Any], tu).get("name"))
            msg: object = leaf_map.get("message")
            if isinstance(msg, Mapping):
                content: object = cast(Mapping[str, Any], msg).get("content")
                if isinstance(content, list):
                    for block in cast(list[object], content):
                        if isinstance(block, Mapping):
                            block_map = cast(Mapping[str, Any], block)
                            tu_block: object = block_map.get("toolUse")
                            if isinstance(tu_block, Mapping):
                                _note_tool(cast(Mapping[str, Any], tu_block).get("name"))
                            if "toolResult" in block_map:
                                entry["current_tool"] = ""

    async def approve(self, run_id: str) -> AsyncIterator[dict[str, Any]]:
        """Steps 4 and 5: write the engineered prompts, then run every selected orchestrator at once.

        Yields one frame per event: the prompts, the native ``multiagent_*`` events of every
        orchestrator as they happen, and the results at the end.
        """
        run = self._claim(run_id)
        async for frame in self._stream(run):
            yield frame

    def approve_in_background(self, run_id: str) -> MoORun:
        """Approve the plan and return at once, with the run `running`.

        The run continues in a task kept on the run. Read its progress with `get`: `results` fills in
        as each orchestrator finishes, and `status` ends as `completed` or `failed` (with `error`).
        """
        run = self._claim(run_id)
        run.task = asyncio.create_task(self._drain(run), name=f"prompt_moo:{run.run_id}")
        return run

    async def _drain(self, run: MoORun) -> None:
        """Run `_stream` to the end. A failure is the run's outcome: `_stream` sets `failed`, and the reason is kept."""
        try:
            async for _frame in self._stream(run):
                pass
        except Exception as error:  # noqa: BLE001 - recorded on the run; nothing is awaiting this task
            run.error = f"{type(error).__name__}: {error}"

    async def _stream(self, run: MoORun) -> AsyncIterator[dict[str, Any]]:
        try:
            if run.prompt_agent is None or run.plan is None:
                raise RuntimeError(f"Run {run.run_id} has no approved plan to execute.")
            prompt_entry = self._new_live_entry("prompt_agent", "writing_prompts")
            run.live["prompt_agent"] = prompt_entry
            prompts = await self._stream_structured(
                run.prompt_agent,
                f"The user approved the plan. Load the {PROMPT_ENGINEERING_SKILL} skill and write one engineered "
                f"prompt per selected orchestrator: {run.selected}.",
                output_model=OrchestratorPrompts,
                entry=prompt_entry,
            )
            run.live.pop("prompt_agent", None)
            run.prompts = {item.orchestrator: item.prompt for item in prompts.prompts}
            missing = [name for name in run.selected if name not in run.prompts]
            if missing:
                raise RuntimeError(f"The Prompt Agent wrote no prompt for {missing}.")
            edges = resolve_plan_edges(run.selected, run.plan)
            upstream_by_target: dict[str, list[str]] = {name: [] for name in run.selected}
            for src, dst in edges:
                upstream_by_target[dst].append(src)

            yield {
                "type": "moo_prompts",
                "run_id": run.run_id,
                "prompts": dict(run.prompts),
                "edges": [{"source": src, "target": dst} for src, dst in edges],
            }
            for name in run.selected:
                if name in run.live:
                    deps = upstream_by_target[name]
                    run.live[name]["status"] = "waiting" if deps else "starting"
                    run.live[name]["waiting_on"] = list(deps)

            builder = GraphBuilder()
            builder.set_graph_id(run.run_id)
            agents = await asyncio.gather(
                *(
                    asyncio.to_thread(self.orchestrators[name].build_orchestrator_agent, run.run_id, run.prompts[name])
                    for name in run.selected
                )
            )
            for name, agent in zip(run.selected, agents, strict=True):
                builder.add_node(agent, name)
            for src, dst in edges:
                builder.add_edge(src, dst)
            for name in run.selected:
                if not upstream_by_target[name]:
                    builder.set_entry_point(name)
            builder.set_max_node_executions(len(run.selected))
            graph = builder.build()

            final: GraphResult | None = None
            markers: set[tuple[str, str]] = set()
            try:
                async for event in graph.stream_async(run.prompt):
                    if event.get("type") == "multiagent_result":
                        final = event["result"]
                    elif event.get("type") == "multiagent_node_stop":
                        # Each orchestrator's result is kept as soon as it finishes, so a reader sees progress.
                        stopped: NodeResult = event["node_result"]
                        node_name = str(event["node_id"])
                        streamed_fallback = str(run.live.get(node_name, {}).get("output", "")).strip()
                        final_text = str(stopped).strip() or streamed_fallback
                        run.results[node_name] = {
                            "status": stopped.status.value,
                            "output": final_text,
                        }
                        if node_name in run.live:
                            run.live[node_name]["status"] = stopped.status.value
                            run.live[node_name]["current_tool"] = ""
                            run.live[node_name]["output"] = final_text
                    for frame in flatten(event, seen=markers):
                        self._record_live_frame(run, frame)
                        yield frame
            finally:
                for agent in agents:
                    agent.cleanup()

            node_results = final.results if final is not None else graph.state.results
            run.results = {
                name: {
                    "status": node_result.status.value,
                    "output": str(node_result).strip() or run.results.get(name, {}).get("output", ""),
                }
                for name, node_result in node_results.items()
            }
            completed = final is not None and all(item["status"] == "completed" for item in run.results.values())
            run.status = "completed" if completed else "failed"
        except BaseException:
            run.status = "failed"
            raise
        yield {"type": "moo_results", "run_id": run.run_id, "status": run.status, "results": dict(run.results)}


__all__ = [
    "MoOPlan",
    "MoORun",
    "OrchestratorAssignment",
    "OrchestratorPrompt",
    "OrchestratorPrompts",
    "PromptMoO",
    "RunStatus",
    "resolve_plan_edges",
]
