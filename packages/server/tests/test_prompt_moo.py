# pyright: strict
"""Real runs of the `prompt_MoO` flow: decision model, Prompt Agent, approval, parallel orchestrators.

Everything here is real: the deployed decision model, the model in `model_under_test`, and
the orchestrators with their real tools. The prompt therefore only asks for reading.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from model_under_test import model_under_test

from strands_server.domain_registry import DOMAINS
from strands_server.operations import build_15_domain_operations
from strands_server.orchestrator import MainOrchestrator
from strands_server.orchestrator.prompt_moo import PromptMoO
from strands_server.router import StrandsDeciderRouter
from strands_server.router.decider_router import ACTIVATION_THRESHOLD

READ_ONLY_PROMPT = (
    "Review Medicare CMS coverage criteria for continuous glucose monitors for patient P-4019's prior authorization, "
    "and search recent clinical trials and published research for evidence supporting those criteria. "
    "Read only: do not send, submit, post, write or change anything."
)


def build_moo(tmp_path: Path) -> PromptMoO:
    _operations, composition = build_15_domain_operations(
        inventory_db_path=tmp_path / "prompt_moo.db",
        load_mcp_proxies=True,
        model_factory=model_under_test,
    )
    fleet = MainOrchestrator(router=StrandsDeciderRouter(timeout_seconds=120.0), composition=composition)
    return PromptMoO(
        router=fleet.router,
        orchestrators=fleet.domain_orchestrators,
        model_factory=model_under_test,
    )


async def test_rejected_plan_never_reaches_an_orchestrator(tmp_path: Path) -> None:
    moo = build_moo(tmp_path)

    run = await moo.start(READ_ONLY_PROMPT)
    assert run.status == "awaiting_approval"
    assert run.decision is not None
    assert run.plan is not None
    # Exactly the orchestrators the decision model rated at the set level are selected.
    assert run.selected == [name for name in DOMAINS if run.decision.scores[name] >= ACTIVATION_THRESHOLD]
    assert sorted(item.orchestrator for item in run.plan.assignments) == sorted(run.selected)
    assert run.prompts == {}
    assert run.results == {}

    moo.reject(run.run_id)
    assert moo.get(run.run_id).status == "rejected"
    with pytest.raises(RuntimeError, match="only a plan awaiting approval can be approved"):
        _ = [frame async for frame in moo.approve(run.run_id)]
    assert moo.get(run.run_id).prompts == {}
    assert moo.get(run.run_id).results == {}


async def test_approved_plan_runs_every_selected_orchestrator_in_parallel(tmp_path: Path) -> None:
    moo = build_moo(tmp_path)

    run = await moo.start(READ_ONLY_PROMPT)
    assert run.status == "awaiting_approval"

    # A revision goes back to the same Prompt Agent session and the run still waits for approval.
    run = await moo.revise(run.run_id, "Use at most two steps per orchestrator.")
    assert run.status == "awaiting_approval"
    assert run.plan is not None
    assert sorted(item.orchestrator for item in run.plan.assignments) == sorted(run.selected)
    assert all(len(item.steps) <= 2 for item in run.plan.assignments)
    assert run.prompts == {}

    frames: list[dict[str, Any]] = [frame async for frame in moo.approve(run.run_id)]

    # One engineered prompt per selected orchestrator, written before any orchestrator starts.
    assert frames[0]["type"] == "moo_prompts"
    assert set(frames[0]["prompts"]) == set(run.selected)

    starts = [index for index, frame in enumerate(frames) if frame.get("type") == "multiagent_node_start"]
    stops = [index for index, frame in enumerate(frames) if frame.get("type") == "multiagent_node_stop"]
    assert {frames[index]["node_id"] for index in starts} == set(run.selected)
    # Parallel: every orchestrator has started before the first one finishes.
    assert max(starts) < min(stops)

    # Full detail: each orchestrator's calls to its own domain's meta tools are in the stream.
    called: set[str] = set()
    for frame in frames:
        if frame.get("type") != "multiagent_node_stream":
            continue
        message: dict[str, Any] = frame["event"].get("message") or {}
        blocks: list[dict[str, Any]] = message.get("content", [])
        for block in blocks:
            if "toolUse" in block:
                called.add(f"{frame['node_id']}:{block['toolUse']['name']}")
    for name in run.selected:
        assert f"{name}:{name}_execute" in called or f"{name}:{name}_search" in called, sorted(called)

    final = frames[-1]
    assert final["type"] == "moo_results"
    assert final["status"] == "completed"
    assert set(final["results"]) == set(run.selected)
    assert all(item["status"] == "completed" and item["output"] for item in final["results"].values())
    assert moo.get(run.run_id).status == "completed"

    with pytest.raises(RuntimeError, match="only a plan awaiting approval can be approved"):
        _ = [frame async for frame in moo.approve(run.run_id)]

    # The lead agent's feedback on the finished run goes to the same Prompt Agent session. It writes a
    # follow-up plan, and the run waits for the user's approval again before anything else runs.
    run = await moo.review(run.run_id, "Shorten the follow-up to one step per orchestrator.")
    assert run.status == "awaiting_approval"
    assert run.plan is not None
    assert sorted(item.orchestrator for item in run.plan.assignments) == sorted(run.selected)
    assert run.prompts == {}
