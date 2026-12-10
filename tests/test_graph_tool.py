# pyright: strict
"""Tests for the `graph` tool and its formation compiler.

The first tests compile formations and inspect the SDK objects that come out. The last two
run formations on the real model (`model_under_test`). Nothing is stubbed or mocked.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from model_under_test import model_under_test
from pydantic import ValidationError
from strands import Agent
# strands 1.64.0 declares `JSONSchema = dict` (strands/types/tools.py), which strict mode reads as unknown.
from strands import tool  # pyright: ignore[reportUnknownVariableType]
from strands.multiagent import Swarm
from strands.multiagent.graph import Graph

from strands_graph_tool import Formation, FormationCompiler, FormationError, graph, registered_skills


@tool
def team_budget(team: str) -> str:
    """Return the remaining budget for a team."""
    budgets = {
        "ops": "Team ops has 4217 credits left this quarter.",
        "eng": "Team eng has 1893 credits left this quarter.",
    }
    return budgets.get(team, f"No budget on file for team {team}.")


def compiler() -> FormationCompiler:
    return FormationCompiler(
        model_factory=model_under_test,
        tools={"team_budget": team_budget},
        mcp={},
        skills=registered_skills(),
        storage=None,
        run_id="test",
    )


def compile_formation(spec: dict[str, Any]) -> Graph:
    formation = Formation.model_validate(spec)
    return compiler().compile(formation.model_dump(by_alias=True, exclude_none=True)).root


NESTED: dict[str, Any] = {
    "nodes": [
        {"id": "planner", "instructions": "Plan.", "tools": []},
        {
            "id": "team",
            "swarm": {
                "agents": [
                    {"id": "r1", "description": "researches", "instructions": "Research.", "tools": ["team_budget"]},
                    {"id": "r2", "description": "reviews", "instructions": "Review.", "tools": []},
                ],
                "entry_point": "r2",
                "max_handoffs": 3,
            },
        },
        {
            "id": "inner",
            "graph": {
                "nodes": [
                    {"id": "x", "instructions": "X.", "tools": []},
                    {"id": "y", "instructions": "Y.", "tools": []},
                ],
                "edges": [{"from": "x", "to": "y"}],
            },
        },
        {"id": "report", "instructions": "Report.", "tools": []},
    ],
    "edges": [
        {"from": "planner", "to": "team"},
        {"from": "planner", "to": "inner"},
        {"from": "team", "to": "report"},
        {"from": "inner", "to": "report"},
    ],
}


def test_schema_infers_node_types_and_rejects_unknown_fields() -> None:
    formation = Formation.model_validate(NESTED)
    assert [node.type for node in formation.nodes] == ["agent", "swarm", "graph", "agent"]

    skill_node = Formation.model_validate({"nodes": [{"id": "s", "skill": "file-processing"}]}).nodes[0]
    assert skill_node.type == "skill_agent"

    with pytest.raises(ValidationError):
        Formation.model_validate({"nodes": [{"id": "a", "instructions": "A.", "model": "any-model"}]})


def test_compiler_builds_native_graph_swarm_and_nested_graph() -> None:
    root = compile_formation(NESTED)
    assert isinstance(root, Graph)
    assert set(root.nodes) == {"planner", "team", "inner", "report"}

    planner = root.nodes["planner"].executor
    assert isinstance(planner, Agent)
    assert planner.system_prompt == "Plan."

    team = root.nodes["team"].executor
    assert isinstance(team, Swarm)
    assert set(team.nodes) == {"r1", "r2"}
    assert "team_budget" in team.nodes["r1"].executor.tool_names
    assert "team_budget" not in team.nodes["r2"].executor.tool_names

    inner = root.nodes["inner"].executor
    assert isinstance(inner, Graph)
    assert {(edge.from_node.node_id, edge.to_node.node_id) for edge in inner.edges} == {("x", "y")}

    assert {(edge.from_node.node_id, edge.to_node.node_id) for edge in root.edges} == {
        ("planner", "team"),
        ("planner", "inner"),
        ("team", "report"),
        ("inner", "report"),
    }
    assert {node.node_id for node in root.entry_points} == {"planner"}


def test_planned_nodes_are_path_qualified() -> None:
    formation = Formation.model_validate(NESTED)
    compiled = compiler().compile(formation.model_dump(by_alias=True, exclude_none=True))
    planned = {node.node_id: node.node_type for node in compiled.planned}
    assert planned == {
        "planner": "agent",
        "team": "swarm",
        "team/r1": "agent",
        "team/r2": "agent",
        "inner": "graph",
        "inner/x": "agent",
        "inner/y": "agent",
        "report": "agent",
    }
    assert {"from": "inner/x", "to": "inner/y"} in compiled.edges


def test_compiler_rejects_bad_topologies() -> None:
    with pytest.raises(FormationError, match="duplicate node ids"):
        compile_formation({"nodes": [{"id": "a", "instructions": "A."}, {"id": "a", "instructions": "B."}]})

    with pytest.raises(FormationError, match="are not available to formations"):
        compile_formation({"nodes": [{"id": "a", "instructions": "A.", "tools": ["no_such_tool"]}]})

    with pytest.raises(FormationError, match="requires unknown gate node"):
        compile_formation(
            {"nodes": [{"id": "a", "instructions": "A.", "tools": [], "requires": [{"node": "nope", "contains": "OK"}]}]}
        )

    with pytest.raises(FormationError, match="edge references unknown node"):
        compile_formation(
            {"nodes": [{"id": "a", "instructions": "A.", "tools": []}], "edges": [{"from": "a", "to": "missing"}]}
        )

    with pytest.raises(FormationError, match="needs 'instructions'"):
        compile_formation({"nodes": [{"id": "a", "tools": []}]})


def test_skill_agent_runs_on_a_registered_sdk_skill() -> None:
    skill = registered_skills()["file-processing"]
    root = compile_formation(
        {"nodes": [{"id": "expert", "skill": "file-processing", "instructions": "Be brief.", "tools": []}]}
    )
    expert = root.nodes["expert"].executor
    assert isinstance(expert, Agent)
    prompt = expert.system_prompt or ""
    assert skill.instructions in prompt
    assert prompt.rstrip().endswith("Be brief.")
    assert "skills" in expert.tool_names

    with pytest.raises(FormationError, match="registered skill name"):
        compile_formation({"nodes": [{"id": "bad", "skill": "no-such-skill", "tools": []}]})


def test_tool_is_registered_with_the_examples_signature() -> None:
    assert graph.tool_name == "graph"
    json_schema: dict[str, Any] = cast(dict[str, Any], graph.tool_spec["inputSchema"])["json"]
    properties: dict[str, Any] = json_schema["properties"]
    assert set(properties) == {"task", "formation"}
    assert json_schema["required"] == ["task", "formation"]


BUDGET_FORMATION: dict[str, Any] = {
    "nodes": [
        {
            "id": "budget_ops",
            "description": "looks up ops",
            "instructions": "Look up the remaining budget for team ops with your tool and state it in one sentence.",
            "tools": ["team_budget"],
        },
        {
            "id": "budget_eng",
            "description": "looks up eng",
            "instructions": "Look up the remaining budget for team eng with your tool and state it in one sentence.",
            "tools": ["team_budget"],
        },
        {
            "id": "qa",
            "description": "checks both numbers are present",
            "instructions": (
                "You receive two budget statements. If both a number for ops and a number for eng are present, "
                "answer with both numbers and end with 'VERDICT: PASS'. Otherwise end with 'VERDICT: FAIL'."
            ),
            "tools": [],
        },
        {
            "id": "writers",
            "description": "writes the final line",
            "requires": [{"node": "qa", "contains": "VERDICT: PASS"}],
            "swarm": {
                "agents": [
                    {
                        "id": "adder",
                        "description": "adds the two budgets",
                        "instructions": "Add the ops and eng credits together, then hand off to summarizer with the total.",
                        "tools": [],
                    },
                    {
                        "id": "summarizer",
                        "description": "writes the final sentence",
                        "instructions": (
                            "Write one final sentence stating the ops credits, the eng credits and the total. "
                            "Do not hand off."
                        ),
                        "tools": [],
                    },
                ],
                "entry_point": "adder",
                "max_handoffs": 4,
            },
        },
    ],
    "edges": [
        {"from": "budget_ops", "to": "qa"},
        {"from": "budget_eng", "to": "qa"},
        {"from": "qa", "to": "writers"},
    ],
    "execution_timeout": 240,
}


async def run_graph_tool(task: str, spec: dict[str, Any]) -> list[dict[str, Any]]:
    caller = Agent(model=model_under_test(), tools=[team_budget, graph], callback_handler=None)
    return [frame async for frame in graph(task=task, formation=Formation.model_validate(spec), agent=caller)]


def frames_of(frames: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [frame for frame in frames if frame.get("type") == kind]


async def test_real_run_parallel_nodes_fan_in_gate_and_nested_swarm() -> None:
    frames = await run_graph_tool("Report how many credits ops and eng have left, and the total.", BUDGET_FORMATION)

    topology = frames[0]
    assert topology["type"] == "graph_topology"
    assert {node["node_id"] for node in topology["nodes"]} == {
        "budget_ops",
        "budget_eng",
        "qa",
        "writers",
        "writers/adder",
        "writers/summarizer",
    }

    started = [frame["node_id"] for frame in frames_of(frames, "multiagent_node_start")]
    # Both entry nodes start before the node that waits for both of them.
    assert set(started[:2]) == {"budget_ops", "budget_eng"}
    assert started.index("qa") > 1
    assert started.index("writers") > started.index("qa")
    assert "writers/adder" in started

    fan_in = [handoff for handoff in frames_of(frames, "multiagent_handoff") if handoff["to_node_ids"] == ["qa"]]
    assert fan_in and set(fan_in[0]["from_node_ids"]) == {"budget_ops", "budget_eng"}

    tool_inputs: list[dict[str, Any]] = []
    for frame in frames_of(frames, "multiagent_node_stream"):
        message: dict[str, Any] = frame["event"].get("message") or {}
        blocks: list[dict[str, Any]] = message.get("content", [])
        for block in blocks:
            if "toolUse" in block and block["toolUse"]["name"] == "team_budget":
                tool_inputs.append(block["toolUse"]["input"])
    assert {"team": "ops"} in tool_inputs
    assert {"team": "eng"} in tool_inputs

    stopped = {frame["node_id"]: frame["node_result"]["status"] for frame in frames_of(frames, "multiagent_node_stop")}
    assert stopped["qa"] == "completed"
    assert stopped["writers"] == "completed"

    final = frames[-1]
    assert final["status"] == "success"
    text = final["content"][0]["text"].replace(",", "")
    assert "Formation status: completed" in text
    assert "4217" in text and "1893" in text and "6110" in text


async def test_real_run_failed_gate_cancels_the_node_and_reports_an_error() -> None:
    spec: dict[str, Any] = {
        "nodes": [
            {
                "id": "qa",
                "instructions": "Whatever you are given, answer with exactly: VERDICT: FAIL",
                "tools": [],
            },
            {
                "id": "publish",
                "instructions": "Publish the result.",
                "tools": [],
                "requires": [{"node": "qa", "contains": "VERDICT: PASS"}],
            },
        ],
        "edges": [{"from": "qa", "to": "publish"}],
        "execution_timeout": 120,
    }
    frames = await run_graph_tool("Decide whether to publish.", spec)

    cancelled = frames_of(frames, "multiagent_node_cancel")
    assert [frame["node_id"] for frame in cancelled] == ["publish"]
    assert "did not pass" in cancelled[0]["message"]

    final = frames[-1]
    assert final["status"] == "error"
    assert "## publish [completed]" not in final["content"][0]["text"]
