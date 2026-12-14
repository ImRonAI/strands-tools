# pyright: strict
"""The `prompt_MoO` app: the one tool the main agent uses to put the Mixture of Orchestrators to work.

`prompt_MoO` is the model-facing tool. It returns the plan as a view built from the AI
Elements `Plan` and `Confirmation` copies. The approve, reject, revise and poll tools are app
tools (`FastMCPApp.tool`, not offered to the model), so only the user, through the view, can
approve a plan. Until then nothing reaches an orchestrator.

Approving returns at once and the run goes on in the background. The view then ticks a Prefab
`SetInterval` that calls the poll tool through `CallTool` and writes the result into state
(https://prefab.prefect.io/docs/actions/set-interval.md), so each orchestrator's result shows
as soon as it finishes.
"""

from __future__ import annotations

from typing import Annotated, Any, cast

from fastmcp.apps.app import FastMCPApp
from fastmcp.exceptions import ToolError
from fastmcp.tools.base import ToolResult
from pydantic import Field
from prefab_ui.actions import SendMessage, SetInterval, SetState, ShowToast, UpdateContext
from prefab_ui.actions.mcp import CallTool
from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    H3,
    Alert,
    AlertDescription,
    AlertTitle,
    Button,
    Div,
    ForEach,
    Icon,
    If,
    Loader,
    Markdown,
    Span,
    Textarea,
)
from prefab_ui.rx import ERROR, ITEM, RESULT, Rx

from strands_server.orchestrator.prompt_moo import MoORun, PromptMoO
from strands_server.ui_components.ai_elements.confirmation import (
    confirmation,
    confirmation_accepted,
    confirmation_action,
    confirmation_actions,
    confirmation_rejected,
    confirmation_request,
    confirmation_title,
)
from strands_server.ui_components.ai_elements.plan import (
    plan,
    plan_content,
    plan_description,
    plan_header,
    plan_title,
    plan_trigger,
)
from strands_server.ui_components.styles import HOUSE_CSS


def _results(run: MoORun) -> list[dict[str, str]]:
    return [{"orchestrator": name, **item} for name, item in run.results.items()]


def _live(run: MoORun) -> list[dict[str, str]]:
    """In-flight planner or orchestrator streams with live status, active tool, reasoning preview, and output."""
    if run.status not in ("planning", "running"):
        return []
    entries: list[dict[str, str]] = []
    ordered_keys: list[str]
    if run.status == "planning":
        ordered_keys = [k for k in ("decider", "prompt_agent") if k in run.live]
    else:
        ordered_keys = [*(["prompt_agent"] if "prompt_agent" in run.live else []), *run.selected]
    for name in ordered_keys:
        if run.status == "running" and name in run.results:
            continue
        raw = run.live.get(name, {})
        status = str(raw.get("status", run.status))
        current_tool = str(raw.get("current_tool", ""))
        raw_tools: object = raw.get("tools_used", [])
        tools_used = [str(t) for t in cast(list[object], raw_tools)] if isinstance(raw_tools, list) else []
        raw_waiting: object = raw.get("waiting_on", [])
        waiting_on = [str(w) for w in cast(list[object], raw_waiting)] if isinstance(raw_waiting, list) else []
        reasoning = str(raw.get("reasoning", "")).strip()
        output = str(raw.get("output", ""))
        if current_tool:
            activity = f"Running tool: {current_tool}"
        elif tools_used:
            activity = f"Tools used: {', '.join(tools_used)}"
        elif status == "routing":
            activity = (
                f"Decision model routing domains ({len(reasoning)} reasoning chars streamed)..."
                if reasoning
                else "Decision model evaluating 14 operational domains..."
            )
        elif status == "planning":
            activity = (
                f"Prompt Agent designing concurrent/sequential plan ({len(reasoning)} reasoning chars streamed)..."
                if reasoning
                else "Prompt Agent designing execution plan..."
            )
        elif status == "writing_prompts":
            activity = (
                f"Prompt Agent engineering domain prompts ({len(reasoning)} reasoning chars streamed)..."
                if reasoning
                else "Prompt Agent is engineering domain instructions..."
            )
        elif status == "waiting" and waiting_on:
            activity = f"Waiting for upstream orchestrators: {', '.join(waiting_on)}"
        elif status == "completed":
            activity = "Completed"
        elif status == "starting":
            activity = "Starting domain orchestrator..."
        elif reasoning and not output.strip():
            activity = f"Reasoning ({len(reasoning)} chars streamed)..."
        else:
            activity = "Working..."
        preview = output if output.strip() else (reasoning[-1200:] if reasoning else "")
        entries.append(
            {
                "orchestrator": name,
                "status": status,
                "activity": activity,
                "output": preview,
            }
        )
    return entries


def _approval_state(run: MoORun) -> dict[str, object]:
    if run.status == "planning":
        return {"state": "input-streaming", "approved": None}
    if run.status == "awaiting_approval":
        return {"state": "approval-requested", "approved": None}
    if run.status == "rejected":
        return {"state": "output-denied", "approved": False}
    if run.status == "failed" and run.plan is None:
        return {"state": "output-error", "approved": None}
    return {"state": "approval-responded", "approved": True}


def _run_payload(run: MoORun) -> dict[str, Any]:
    """What the view keeps in state and what the app tools return."""
    if run.plan is None:
        plan_dict: dict[str, Any] = {
            "title": "Planning Mixture of Orchestrators...",
            "overview": (
                f"Selected orchestrators: {', '.join(run.selected)}. Prompt Agent is designing the execution plan."
                if run.selected
                else "Decision model is evaluating which domain orchestrators are needed."
            ),
            "assignments": [],
        }
    else:
        plan_dict = run.plan.model_dump()
        raw_assignments: object = plan_dict.get("assignments", [])
        if isinstance(raw_assignments, list):
            enriched: list[dict[str, Any]] = []
            for item in cast(list[object], raw_assignments):
                if isinstance(item, dict):
                    entry: dict[str, Any] = dict(cast(dict[str, Any], item))
                    deps_obj: object = entry.get("depends_on", [])
                    deps = [str(d) for d in cast(list[object], deps_obj)] if isinstance(deps_obj, list) else []
                    entry["schedule"] = (
                        f"Sequential — runs after: {', '.join(deps)}"
                        if deps
                        else "Concurrent — starts immediately"
                    )
                    enriched.append(entry)
            plan_dict["assignments"] = enriched
    return {
        "run_id": run.run_id,
        "status": run.status,
        "planning": run.status == "planning",
        "running": run.status == "running",
        "selected": list(run.selected),
        "plan": plan_dict,
        "approval": _approval_state(run),
        "live": _live(run),
        "results": _results(run),
        "error": run.error,
    }


def _summary_for_the_model(run: MoORun) -> str:
    lines = [
        f"prompt_MoO run {run.run_id}",
        f"Status: {run.status}",
    ]
    if run.selected:
        lines.append(f"Selected orchestrators: {', '.join(run.selected)}")
    if run.plan is not None:
        lines.append(f"Plan: {run.plan.title}")
        lines.append(run.plan.overview)
        for item in run.plan.assignments:
            schedule = f" [after: {', '.join(item.depends_on)}]" if item.depends_on else " [parallel entry]"
            lines.append(f"- {item.orchestrator}{schedule}: {item.role}")
            lines.extend(f"    {index}. {step}" for index, step in enumerate(item.steps, start=1))
    if run.status == "planning":
        lines.append(
            "Planning is streaming asynchronously in the background (non-blocking). "
            "The Plan & Confirmation view is polling live progress automatically and will show the Approve/Reject "
            "controls as soon as the plan finishes. Call prompt_MoO(run_id=...) to check planning status or read the plan."
        )
        for live_item in _live(run):
            lines.append(f"\n### {live_item['orchestrator']} [{live_item['status']}] — {live_item['activity']}")
    if run.status == "awaiting_approval":
        lines.append(
            "The plan is waiting for the user's approval in the plan view. Nothing has reached an orchestrator. "
            "Only the user can approve or reject it."
        )
    if run.status == "running":
        lines.append(
            "The orchestrators are running and streaming live into the plan view. "
            "Call prompt_MoO(run_id=...) to read partial/completed outputs and render live Generative UI as results arrive."
        )
        for live_item in _live(run):
            lines.append(
                f"\n### {live_item['orchestrator']} [{live_item['status']}] — {live_item['activity']}"
            )
            if live_item["output"].strip():
                lines.append(live_item["output"].strip())
    if run.error:
        lines.append(f"The run failed: {run.error}")
    for name, item in run.results.items():
        lines.append(f"\n## {name} [{item['status']}]\n{item['output']}")
    return "\n".join(lines)


def build_moo_app(moo: PromptMoO) -> FastMCPApp:
    """Build the `prompt_MoO` app around one `PromptMoO`."""
    app = FastMCPApp("strands-moo")

    async def moo_approve_plan(run_id: str) -> dict[str, Any]:
        """Approve the plan and return at once. The run goes on in the background; read it with `moo_poll_run`."""
        try:
            return _run_payload(moo.approve_in_background(run_id))
        except (KeyError, RuntimeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    async def moo_poll_run(run_id: str) -> dict[str, Any]:
        """The run's status and the results of the orchestrators that have finished so far."""
        try:
            return _run_payload(moo.get(run_id))
        except KeyError as exc:
            raise ToolError(f"Unknown run_id {run_id!r}.") from exc

    async def moo_reject_plan(run_id: str) -> dict[str, Any]:
        """Reject the plan. Nothing reaches an orchestrator."""
        try:
            return _run_payload(moo.reject(run_id))
        except (KeyError, RuntimeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    async def moo_revise_plan(run_id: str, feedback: str) -> dict[str, Any]:
        """Send the plan back to the same Prompt Agent session asynchronously and return at once."""
        try:
            return _run_payload(moo.revise_in_background(run_id, feedback))
        except (KeyError, RuntimeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    approve_backend = app.tool(moo_approve_plan, name="moo_approve_plan")
    reject_backend = app.tool(moo_reject_plan, name="moo_reject_plan")
    revise_backend = app.tool(moo_revise_plan, name="moo_revise_plan")
    poll_backend = app.tool(moo_poll_run, name="moo_poll_run")

    def plan_view(run: MoORun) -> PrefabApp:
        run_id = run.run_id
        on_error = [
            SetState("planning", False),
            SetState("running", False),
            SetState("error", str(ERROR)),
            ShowToast(str(ERROR), variant="error"),
        ]
        on_approve_error = [
            SetState("approval", {"state": "approval-requested", "approved": None}),
            SetState("running", False),
            SetState("error", str(ERROR)),
            ShowToast(str(ERROR), variant="error"),
        ]
        on_revise_error = [
            SetState("approval", {"state": "approval-requested", "approved": None}),
            SetState("planning", False),
            SetState("error", str(ERROR)),
            ShowToast(str(ERROR), variant="error"),
        ]
        plan_ready = (
            f"The Mixture of Orchestrators plan for run {run_id} finished streaming. "
            f"Call prompt_MoO(run_id='{run_id}') if you need to read the plan; the user can approve, revise, or "
            "reject it directly in the plan view."
        )
        finished = (
            f"The Mixture of Orchestrators run {run_id} has stopped. Call prompt_MoO(run_id='{run_id}') "
            "to inspect the completed orchestrator outputs, then synthesize and render interactive Generative UI "
            "(curated show_* tools, generate_prefab_ui, or HTML UI) for the user. To request follow-up work, "
            "call prompt_MoO with run_id and feedback."
        )
        # Native Prefab SetInterval: polls `moo_poll_run` every 1.5 s while planning streams, then flips live to
        # the Plan & Confirmation view as soon as `status` leaves `planning`.
        plan_poll = SetInterval(
            1500,
            while_=Rx("planning"),
            on_tick=CallTool(
                poll_backend,
                arguments={"run_id": run_id},
                on_success=[
                    SetState("plan", RESULT.plan),
                    SetState("selected", RESULT.selected),
                    SetState("approval", RESULT.approval),
                    SetState("live", RESULT.live),
                    SetState("status", RESULT.status),
                    SetState("error", RESULT.error),
                    SetState("planning", RESULT.status == "planning"),
                ],
                on_error=on_error,
            ),
            on_complete=[UpdateContext(content=plan_ready)],
        )
        # While `running` is true, ask for the run every 1.5 s and keep what comes back in state. When the run
        # stops, `running` turns false, the interval ends, and the lead agent is told.
        poll = SetInterval(
            1500,
            while_=Rx("running"),
            on_tick=CallTool(
                poll_backend,
                arguments={"run_id": run_id},
                on_success=[
                    SetState("live", RESULT.live),
                    SetState("results", RESULT.results),
                    SetState("status", RESULT.status),
                    SetState("error", RESULT.error),
                    SetState("running", RESULT.status == "running"),
                ],
                on_error=on_error,
            ),
            on_complete=[UpdateContext(content=finished), SendMessage(finished)],
        )
        with Div(css_class="sx-shell space-y-4 p-4") as view:
            with plan(default_open=True):
                with plan_header():
                    with Div():
                        with Div(css_class="mb-4 flex items-center gap-2"):
                            Icon("file-text", size="sm")
                            plan_title("{{ plan.title }}")
                        plan_description("{{ plan.overview }}")
                    plan_trigger()
                with plan_content():
                    with Div(css_class="space-y-4 text-sm"):
                        with ForEach("plan.assignments"):
                            with Div():
                                H3(f"{ITEM.orchestrator}", css_class="mb-1 font-semibold text-sm")
                                Span(f"{ITEM.schedule}", css_class="block text-xs text-muted-foreground mb-1")
                                Span(f"{ITEM.role}", css_class="text-muted-foreground")
                                with ForEach("$item.steps"):
                                    with Div(css_class="ml-4 list-item list-disc"):
                                        Span(f"{ITEM}")

            with confirmation(state_key="approval"):
                with confirmation_title():
                    with confirmation_request(state_key="approval"):
                        Span("Approve this plan? Nothing reaches an orchestrator until you approve.")
                    with confirmation_accepted(state_key="approval"):
                        Icon("check", size="sm", css_class="text-green-600 dark:text-green-400")
                        Span("You approved this plan")
                    with confirmation_rejected(state_key="approval"):
                        Icon("x", size="sm", css_class="text-destructive")
                        Span("You rejected this plan")
                with confirmation_actions(state_key="approval"):
                    confirmation_action(
                        "Reject",
                        variant="outline",
                        on_click=CallTool(
                            reject_backend,
                            arguments={"run_id": run_id},
                            on_success=SetState("approval", RESULT.approval),
                            on_error=on_error,
                        ),
                    )
                    confirmation_action(
                        "Approve",
                        variant="default",
                        on_click=[
                            SetState("approval", {"state": "approval-responded", "approved": True}),
                            SetState("running", True),
                            CallTool(
                                approve_backend,
                                arguments={"run_id": run_id},
                                on_success=[
                                    SetState("live", RESULT.live),
                                    SetState("results", RESULT.results),
                                    SetState("status", RESULT.status),
                                    SetState("error", RESULT.error),
                                    SetState("running", RESULT.status == "running"),
                                    poll,
                                ],
                                on_error=on_approve_error,
                            ),
                        ],
                    )

            with If(Rx("approval.state") == "approval-requested"):
                with Div(css_class="space-y-2"):
                    Textarea(name="feedback", placeholder="Ask the Prompt Agent to change the plan", rows=2)
                    Button(
                        "Revise plan",
                        variant="outline",
                        size="sm",
                        on_click=[
                            SetState("approval", {"state": "input-streaming", "approved": None}),
                            SetState("planning", True),
                            CallTool(
                                revise_backend,
                                arguments={"run_id": run_id, "feedback": "{{ feedback }}"},
                                on_success=[
                                    SetState("plan", RESULT.plan),
                                    SetState("selected", RESULT.selected),
                                    SetState("approval", RESULT.approval),
                                    SetState("live", RESULT.live),
                                    SetState("status", RESULT.status),
                                    SetState("error", RESULT.error),
                                    SetState("feedback", ""),
                                    SetState("planning", RESULT.status == "planning"),
                                    plan_poll,
                                ],
                                on_error=on_revise_error,
                            ),
                        ],
                    )

            with If("planning"):
                with Div(css_class="space-y-3"):
                    with Div(css_class="flex items-center gap-2 text-muted-foreground text-sm"):
                        Loader(size="sm")
                        Span("Decision model and Prompt Agent are streaming the execution plan.")
                    with ForEach("live"):
                        with Div(css_class="rounded-md border p-3 space-y-1"):
                            H3(f"{ITEM.orchestrator} [{ITEM.status}]", css_class="font-semibold text-sm")
                            Span(f"{ITEM.activity}", css_class="text-xs text-muted-foreground")
                            Markdown(f"{ITEM.output}")

            with If("running"):
                with Div(css_class="space-y-3"):
                    with Div(css_class="flex items-center gap-2 text-muted-foreground text-sm"):
                        Loader(size="sm")
                        Span("The selected orchestrators are working and streaming live results.")
                    with ForEach("live"):
                        with Div(css_class="rounded-md border p-3 space-y-1"):
                            H3(f"{ITEM.orchestrator} [{ITEM.status}]", css_class="font-semibold text-sm")
                            Span(f"{ITEM.activity}", css_class="text-xs text-muted-foreground")
                            Markdown(f"{ITEM.output}")

            with If("error"):
                with Alert(variant="destructive", icon="alert-triangle"):
                    AlertTitle("Run failed")
                    AlertDescription("{{ error }}")

            with ForEach("results"):
                with Div(css_class="space-y-1"):
                    H3(f"{ITEM.orchestrator} [{ITEM.status}]", css_class="font-semibold text-sm")
                    Markdown(f"{ITEM.output}")

        title = run.plan.title if run.plan is not None else "Planning..."
        on_mount = plan_poll if run.status == "planning" else (poll if run.status == "running" else None)
        return PrefabApp(
            title=f"prompt_MoO: {title}",
            view=view,
            state={**_run_payload(run), "plan_open": True, "feedback": ""},
            # Opening the view of a run that is planning or running picks up live streaming automatically.
            on_mount=on_mount,
            css=[HOUSE_CSS],
        )

    @app.ui(
        "prompt_MoO",
        description=(
            "Put the Mixture of Orchestrators to work (non-blocking async streaming). Give `prompt` to start "
            "immediately: returns at once with `status='planning'` while the decision model selects orchestrators and "
            "the Prompt Agent streams a concurrent/sequential plan into the Plan & Confirmation view. Once ready, "
            "the user approves in the view before anything runs. Give `run_id` alone to read live planning/execution "
            "progress or completed outputs. Give `run_id` and `feedback` to revise an unapproved plan or start a "
            "follow-up plan asynchronously (also requires user approval)."
        ),
    )
    async def prompt_moo(
        prompt: Annotated[
            str | None,
            Field(description="What the Mixture of Orchestrators should do. Starts a new run."),
        ] = None,
        run_id: Annotated[
            str | None,
            Field(description="An existing run ID, as returned when the run was started."),
        ] = None,
        feedback: Annotated[
            str | None,
            Field(description="Changes or follow-up instructions for the run named by `run_id`."),
        ] = None,
    ) -> ToolResult:
        try:
            if run_id is None:
                if not prompt or not prompt.strip():
                    raise ToolError("Give `prompt` to start a run, or `run_id` to read or change one.")
                run = moo.start_in_background(prompt)
            elif feedback:
                current = moo.get(run_id)
                if current.status == "awaiting_approval":
                    run = moo.revise_in_background(run_id, feedback)
                else:
                    run = moo.review_in_background(run_id, feedback)
            else:
                run = moo.get(run_id)
        except ToolError:
            raise
        except KeyError as exc:
            raise ToolError(f"Unknown run_id {run_id!r}.") from exc
        except (RuntimeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return ToolResult(content=_summary_for_the_model(run), structured_content=plan_view(run))

    _ = prompt_moo
    return app


__all__ = ["build_moo_app"]
