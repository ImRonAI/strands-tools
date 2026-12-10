# pyright: strict
"""Main Orchestrator & A2A Routing Engine for Mixture of Orchestrators (MoO).

Pipelines incoming task prompts through the Strands Decider System-1 router and executes
distributed multi-domain workflows using Strands' native `GraphBuilder` with `A2AAgent` nodes
and `A2AServer` endpoints (`https://strandsagents.com/docs/user-guide/sdk/multi-agent/graph/index.md#remote-agents-with-a2aagent`).
"""

from __future__ import annotations

from contextlib import AsyncExitStack
import logging
from typing import Any, Final

from a2a.client import ClientConfig
import httpx
from pydantic import BaseModel, Field
from strands.agent.a2a_agent import A2AAgent
from strands.agent.agent_result import AgentResult
from strands.multiagent.graph import GraphBuilder

from strands_server.domain_registry import DOMAINS, DomainName
from strands_server.operations import OperationsComposition
from strands_server.orchestrator.domain_orchestrator import DomainOrchestrator
from strands_server.router.decider_router import RoutingDecision, StrandsDeciderRouter

logger = logging.getLogger(__name__)

DEFAULT_ORCHESTRATOR_URLS: Final[dict[DomainName, str]] = {
    "gov": "http://127.0.0.1:9001/a2a",
    "devops": "http://127.0.0.1:9002/a2a",
    "sec": "http://127.0.0.1:9003/a2a",
    "device": "http://127.0.0.1:9004/a2a",
    "research": "http://127.0.0.1:9005/a2a",
    "bio": "http://127.0.0.1:9006/a2a",
    "care": "http://127.0.0.1:9007/a2a",
    "work": "http://127.0.0.1:9008/a2a",
    "art": "http://127.0.0.1:9009/a2a",
    "fin": "http://127.0.0.1:9010/a2a",
    "omni": "http://127.0.0.1:9011/a2a",
    "data": "http://127.0.0.1:9012/a2a",
    "store": "http://127.0.0.1:9013/a2a",
    "mem": "http://127.0.0.1:9014/a2a",
}


class OrchestratorExecutionPlan(BaseModel):
    task: str
    decision: RoutingDecision
    scoped_namespaces: list[str]
    dispatched_orchestrators: list[str]
    devops_build_held: bool
    requires_high_spend_approval: bool
    execution_results: dict[str, Any] = Field(default_factory=dict[str, Any])


class MainOrchestrator:
    """Main Mixture of Orchestrators (MoO) Root Coordinator managing all 14 Domain Orchestrators."""

    def __init__(
        self,
        router: StrandsDeciderRouter | None = None,
        composition: OperationsComposition | None = None,
    ) -> None:
        self.router = router or StrandsDeciderRouter()
        self.composition = composition
        self.domain_orchestrators: dict[DomainName, DomainOrchestrator] = {}
        self._init_domain_fleet()

    def _init_domain_fleet(self) -> None:
        """Instantiate all 14 DomainOrchestrator instances and cross-link them."""
        inv = self.composition.inventory if self.composition is not None else None
        for d in DOMAINS:
            self.domain_orchestrators[d] = DomainOrchestrator(
                domain=d,
                inventory=inv,
                peer_endpoints=dict(DEFAULT_ORCHESTRATOR_URLS),
                composition=self.composition,
            )
        for d in DOMAINS:
            self.domain_orchestrators[d].peer_orchestrators = self.domain_orchestrators

    def get_domain_orchestrator(self, domain: DomainName) -> DomainOrchestrator:
        """Return the DomainOrchestrator for a specific domain."""
        return self.domain_orchestrators[domain]

    async def route_and_plan(self, task: str) -> OrchestratorExecutionPlan:
        """Evaluate task through Decider and formulate execution plan across 14 domains."""
        decision = await self.router.route(task)

        dispatched = list(decision.active_namespaces)
        requires_approval = decision.complexity_tier == "critical_high_spend"

        return OrchestratorExecutionPlan(
            task=task,
            decision=decision,
            scoped_namespaces=decision.active_namespaces,
            dispatched_orchestrators=dispatched,
            devops_build_held=decision.devops_build_ownership,
            requires_high_spend_approval=requires_approval,
        )

    async def execute_plan(self, plan: OrchestratorExecutionPlan) -> dict[str, Any]:
        """Execute the coordinated plan using Strands `GraphBuilder` with `A2AAgent` nodes."""
        if plan.requires_high_spend_approval:
            logger.warning("Plan requires high spend approval. Pausing for human authorization.")
            return {
                "status": "held_for_approval",
                "complexity_tier": plan.decision.complexity_tier,
                "task": plan.task,
                "dispatched": plan.dispatched_orchestrators,
            }

        execution_results: dict[str, Any] = {
            "task": plan.task,
            "mode": plan.decision.orchestration_mode,
            "dispatched_namespaces": plan.dispatched_orchestrators,
            "orchestrator_outputs": {},
        }

        valid_domains: list[DomainName] = [
            ns for ns in plan.dispatched_orchestrators if ns in DOMAINS
        ]
        if plan.devops_build_held and "devops" not in valid_domains:
            valid_domains.append("devops")

        if valid_domains:
            async with AsyncExitStack() as stack:
                builder = GraphBuilder()
                builder.set_max_node_executions(32)
                builder.set_execution_timeout(900.0)

                for ns in valid_domains:
                    dom_orch = self.domain_orchestrators[ns]
                    base_url = f"http://{ns}.a2a.local"
                    a2a_server = dom_orch.to_a2a_server(http_url=base_url)
                    asgi_client = await stack.enter_async_context(
                        httpx.AsyncClient(
                            transport=httpx.ASGITransport(app=a2a_server.to_starlette_app()),
                            base_url=base_url,
                        )
                    )
                    a2a_agent: A2AAgent = dom_orch.to_a2a_agent(
                        endpoint=base_url,
                        client_config=ClientConfig(httpx_client=asgi_client),
                    )
                    builder.add_node(a2a_agent, ns)

                builder.set_entry_point(valid_domains[0])
                for idx in range(len(valid_domains) - 1):
                    builder.add_edge(valid_domains[idx], valid_domains[idx + 1])

                graph = builder.build()
                graph_result = await graph.invoke_async(plan.task)
                execution_results["graph_status"] = str(graph_result.status)

                for ns, node_res in graph_result.results.items():
                    domain_key: DomainName = ns if ns in DOMAINS else "devops"
                    agent_result = node_res.result
                    # The A2A task state the orchestrator itself reported (`completed`, `failed`, ...).
                    a2a_task_state: object = (
                        agent_result.state.get("a2a_task_state")
                        if isinstance(agent_result, AgentResult)
                        else None
                    )
                    execution_results["orchestrator_outputs"][ns] = {
                        "status": str(a2a_task_state) if a2a_task_state is not None else str(node_res.status),
                        "namespace": ns,
                        "a2a_url": DEFAULT_ORCHESTRATOR_URLS.get(domain_key, "local"),
                        "summary": str(node_res.result).strip(),
                    }

        plan.execution_results = execution_results
        return execution_results


__all__ = [
    "DEFAULT_ORCHESTRATOR_URLS",
    "MainOrchestrator",
    "OrchestratorExecutionPlan",
]
