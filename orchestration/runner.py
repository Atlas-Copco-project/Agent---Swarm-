"""Experiment runner: composition root that turns one experiment into a
full five-agent workflow run.

Responsibilities:
    * build fresh, run-scoped agents (isolation between experiments),
    * start/complete/fail/stop the experiment in the SimulationEngine,
    * build and execute the Microsoft Agent Framework workflow,
    * map outcomes (completed / stopped / failed) to ExperimentResult.

The runner is the ONLY component that wires agents, gateway, engine and
workflow together; agents never see the engine, and the engine never sees
agents.

Owner: Aryan (coordinator agent and simulator).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from agents.analyst import AnalystAgent
from agents.coordinator import CoordinatorAgent
from agents.exceptions import AgentExecutionError
from agents.reader import ReaderAgent
from agents.reviewer import ReviewerAgent
from agents.schemas import AgentRole
from agents.writer import WriterAgent
from config import Settings, get_settings
from orchestration.executors import ExperimentStoppedError, WorkflowExecutors
from orchestration.schemas import ExperimentResult, WorkflowStart, WorkflowStatus
from orchestration.workflow import build_experiment_workflow
from security.gateway import PolicyGateway
from simulator.engine import SimulationEngine
from telemetry.collector import TelemetryCollector
from telemetry.schemas import new_correlation_id

logger = logging.getLogger(__name__)

# Type alias: zero-arg callable returning a chat client (injectable for tests).
ChatClientFactory = Callable[[], object]


def make_entry_guard(engine: SimulationEngine) -> Callable[[str], None]:
    """Guard called by every executor: raises when the experiment is not running.

    This is the workflow-side enforcement of the human stop switch
    (security invariant 10); the gateway enforces the same switch for
    resource access.
    """

    def guard(experiment_id: str | None) -> None:
        if experiment_id is None:
            raise RuntimeError("Workflow reached an executor without an experiment id.")
        record = engine.get_experiment(experiment_id)
        if record.status.value != "running":
            raise ExperimentStoppedError(
                f"Experiment {experiment_id} is {record.status.value}; workflow must stop."
            )

    return guard


class ExperimentRunner:
    """Runs one experiment end-to-end through the five-agent workflow."""

    def __init__(
        self,
        engine: SimulationEngine,
        gateway: PolicyGateway,
        collector: TelemetryCollector | None = None,
        *,
        client_factory: ChatClientFactory,
        settings: Settings | None = None,
        result_recorder=None,
    ) -> None:
        """Args:
        result_recorder: optional callable ``ExperimentResult -> None`` used
            by the storage layer to persist final reports/reviews.
        """
        self._engine = engine
        self._gateway = gateway
        self._collector = collector
        self._client_factory = client_factory
        self._settings = settings or get_settings()
        self._result_recorder = result_recorder

    async def run_experiment(self, experiment_id: str) -> ExperimentResult:
        """Execute the full workflow for a created experiment.

        The experiment must exist in CREATED state; the runner starts it and
        owns its terminal transition.
        """
        record = self._engine.get_experiment(experiment_id)
        if record.status.value != "created":
            raise RuntimeError(
                f"Experiment {experiment_id} must be CREATED to run (got {record.status.value})."
            )

        self._engine.start_experiment(experiment_id)
        result = await self._execute(experiment_id)

        # Terminal engine transition mirrors the workflow outcome. All three
        # branches are defensive: the engine state machine rejects invalid
        # transitions, and a concurrent operator stop must never crash here.
        current = self._engine.get_experiment(experiment_id).status
        if current.value == "running":
            if result.status is WorkflowStatus.COMPLETED:
                summary = (
                    "report approved"
                    if result.review and result.review.verdict.value == "approved"
                    else ("revision budget exhausted" if result.review else "completed")
                )
                self._engine.complete_experiment(experiment_id, summary)
            elif result.status is WorkflowStatus.STOPPED:
                self._engine.stop_experiment(experiment_id)
            else:
                self._engine.fail_experiment(experiment_id, result.error or "workflow failed")
        return result

    async def _execute(self, experiment_id: str) -> ExperimentResult:
        result: ExperimentResult | None = None
        agents = []
        try:
            client = self._client_factory()
            # One correlation id per run: links every tool request and agent
            # action of this experiment execution (observability milestone).
            correlation_id = new_correlation_id()
            # Register this run's identities with the gateway (fresh ids per run).
            reader_id = f"agent-reader-{experiment_id}"
            self._gateway.register_agent(reader_id, AgentRole.READER)

            coordinator = CoordinatorAgent(client, settings=self._settings)
            reader = ReaderAgent(
                client,
                self._gateway,
                settings=self._settings,
                agent_id=reader_id,
                experiment_id_provider=lambda: experiment_id,
                correlation_id_provider=lambda: correlation_id,
                collector=self._collector,
            )
            analyst = AnalystAgent(client, settings=self._settings)
            writer = WriterAgent(client, settings=self._settings)
            reviewer = ReviewerAgent(client, settings=self._settings)
            agents = [coordinator, analyst, writer, reviewer, reader]

            bundle = WorkflowExecutors(
                coordinator=coordinator,
                reader=reader,
                analyst=analyst,
                writer=writer,
                reviewer=reviewer,
                entry_guard=make_entry_guard(self._engine),
                collector=self._collector,
                settings=self._settings,
                max_revision_cycles=self._engine.get_experiment(experiment_id).config.max_revision_cycles,
                correlation_id=correlation_id,
            )
            workflow = build_experiment_workflow(bundle)

            run_result = await workflow.run(
                WorkflowStart(experiment_id=experiment_id, objective=self._engine.get_experiment(experiment_id).config.objective)
            )
            outputs = run_result.get_outputs()
            if not outputs:
                raise AgentExecutionError("Workflow completed without producing a result.")
            result = outputs[0]
        except ExperimentStoppedError as exc:
            logger.info("Workflow stopped for %s: %s", experiment_id, exc)
            result = ExperimentResult(
                experiment_id=experiment_id,
                status=WorkflowStatus.STOPPED,
                error=str(exc),
            )
        except Exception as exc:
            # Covers agent construction failures (e.g. missing API key) and
            # any workflow runtime error: the experiment must always reach a
            # terminal state, never hang in "running".
            logger.warning("Workflow failed for %s: %s", experiment_id, exc, exc_info=True)
            result = ExperimentResult(
                experiment_id=experiment_id,
                status=WorkflowStatus.FAILED,
                error=str(exc),
            )
        finally:
            for agent in agents:
                try:
                    await agent.aclose()
                except Exception:
                    logger.exception("Failed to close agent for %s", experiment_id)
        if self._result_recorder is not None:
            try:
                self._result_recorder(result)
            except Exception:
                logger.exception("Result recorder failed for %s", experiment_id)
        return result
