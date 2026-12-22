"""Integration tests for Orchestrator & ProjectManager with Dynamic Control Plane."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from dagger.agents.orchestrator import Orchestrator
from dagger.agents.project_manager import ProjectManager
from dagger.db import DatabaseManager
from dagger.dynamic.analytics import PerformanceAnalytics
from dagger.dynamic.assignment_engine import DynamicAssignmentEngine
from dagger.dynamic.capability_registry import ModelCapabilityRegistry
from dagger.dynamic.failover import FailoverCoordinator, LeaseConflictError
from dagger.dynamic.governance import GovernanceGuard
from dagger.dynamic.models import AssignmentDecision, AssignmentRequest, DiscoveredModel
from dagger.dynamic.provider_discovery import ProviderRegistry, SimulatedProviderAdapter
from dagger.dynamic.resource_manager import ResourceManager
from dagger.schema import MilestoneTask


class _TestControlPlane:
    """Lightweight control-plane facade wiring real dynamic modules for integration tests."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.governance = GovernanceGuard(db)
        self.providers = ProviderRegistry(register_defaults=False)
        self.providers.register(
            SimulatedProviderAdapter(
                provider_id="sim-sub-a",
                display_name="Simulated Sub A",
                category="subscription_cli",
                cost_tier="flat_subscription",
                models=[
                    DiscoveredModel(provider_id="sim-sub-a", model_id="model-fast", display_name="Fast Model", context_window=32000),
                    DiscoveredModel(provider_id="sim-sub-a", model_id="model-deep", display_name="Deep Model", context_window=128000),
                ],
            )
        )
        self.providers.register(
            SimulatedProviderAdapter(
                provider_id="sim-sub-b",
                display_name="Simulated Sub B",
                category="subscription_cli",
                cost_tier="flat_subscription",
                models=[DiscoveredModel(provider_id="sim-sub-b", model_id="model-backup", display_name="Backup Model", context_window=64000)],
            )
        )
        self.capabilities = ModelCapabilityRegistry(db)
        self.resources = ResourceManager(db, self.governance)
        self.assignment = DynamicAssignmentEngine(db, self.resources, self.governance)
        self.failover = FailoverCoordinator(db, self.governance, max_failover_hops=3)
        self.analytics = PerformanceAnalytics(db)

    async def initialize(self) -> None:
        await self.capabilities.seed_defaults()
        descs = await self.providers.discover_and_persist(self.db)
        await self.capabilities.ensure_profiles_for_providers(descs)
        await self.resources.sync_pools_from_providers(descs)

    async def assign_role(self, request: AssignmentRequest) -> AssignmentDecision:
        providers = await self.db.list_dynamic_providers()
        profiles = await self.capabilities.list_profiles()
        return await self.assignment.evaluate(
            request,
            providers=providers,
            profiles=profiles,
        )


@pytest.mark.asyncio
async def test_orchestrator_candidate_governance_uses_task_project() -> None:
    projects: list[str] = []

    class _Governance:
        async def is_provider_authorized(
            self, project_id: str, provider_id: str, cost_tier: str
        ) -> tuple[bool, str]:
            projects.append(project_id)
            return True, "authorized"

    orch = Orchestrator.__new__(Orchestrator)
    orch.dynamic_control_plane = SimpleNamespace(governance=_Governance())
    allowed = await orch._is_candidate_governed(
        SimpleNamespace(provider="sim-sub-a", cost_tier="flat_subscription"),
        primary_cost_tier="flat_subscription",
        project_id="project-specific",
    )
    assert allowed is True
    assert projects == ["project-specific"]


@pytest.mark.asyncio
async def test_orchestrator_dynamic_integration(tmp_path: Path) -> None:
    db_path = tmp_path / "orch.db"
    async with DatabaseManager(db_path, seed_path=False) as db:
        cp = _TestControlPlane(db)
        await cp.initialize()

        pm = ProjectManager(workspace=tmp_path, dynamic_control_plane=cp)
        orch = Orchestrator(
            db=db,
            registry=None,
            project_manager=pm,
            worktree_path=tmp_path,
            bus_path=tmp_path / "bus",
            dynamic_control_plane=cp,
        )

        # 1. Single-authoritative orchestrator lease
        lease = await orch.acquire_orchestrator_lease("proj-1", "orch-primary")
        assert lease is not None
        assert lease.owner_id == "orch-primary"
        with pytest.raises(LeaseConflictError):
            await orch.acquire_orchestrator_lease("proj-1", "orch-rogue")

        # 2. Dynamic role selection + read-only auditor constraint
        auditor_decision = await orch.select_dynamic_assignment(
            role="auditor",
            task_id="task-audit-1",
            project_id="proj-1",
            complexity="high",
        )
        assert auditor_decision is not None
        assert auditor_decision.selected_provider in ("sim-sub-a", "sim-sub-b")

        # 3. Dynamic failover with redacted checkpoint
        failover_ev = await orch.handle_dynamic_failover(
            run_id="run-1",
            task_id="task-1",
            project_id="proj-1",
            role="developer",
            from_provider="sim-sub-a",
            from_model="model-fast",
            reason="provider_outage",
            checkpoint_payload={
                "current_task_state": "using OPENAI_API_KEY=sk-secret1234567890abcdef",
                "completed_work": ["step-1"],
                "remaining_actions": ["step-2"],
            },
        )
        assert failover_ev is not None
        assert failover_ev.to_provider == "sim-sub-b"
        latest_cp = await cp.failover.get_latest_checkpoint("task-1", run_id="run-1")
        assert latest_cp is not None
        assert "sk-secret1234567890abcdef" not in str(latest_cp.state_payload)

        # 4. Record independently validated DoD outcome & verify capability refinement
        before = await cp.capabilities.get_profile("sim-sub-b", "model-backup")
        assert before is not None
        outcome = await orch.record_dod_outcome(
            provider_id="sim-sub-b",
            model_id="model-backup",
            role="developer",
            task_category="backend",
            complexity="medium",
            duration_ms=1200,
            dod_passed=True,
        )
        assert outcome.quality_score is not None
        assert outcome.quality_score > 0.90
        after = await cp.capabilities.get_profile("sim-sub-b", "model-backup")
        assert after is not None
        assert after.sample_count == 1
        assert after.capabilities["reliability"] > before.capabilities["reliability"]


@pytest.mark.asyncio
async def test_project_manager_dynamic_integration(tmp_path: Path) -> None:
    db_path = tmp_path / "pm.db"
    async with DatabaseManager(db_path, seed_path=False) as db:
        cp = _TestControlPlane(db)
        await cp.initialize()

        pm = ProjectManager(workspace=tmp_path, dynamic_control_plane=cp)

        # 1. PM lease acquisition
        pm_lease = await pm.acquire_pm_lease("proj-1", "pm-primary")
        assert pm_lease is not None
        assert pm_lease.owner_id == "pm-primary"

        # 2. Multi-instance milestone assignment
        milestones = [
            MilestoneTask(
                title="Implement API",
                description="Build endpoint",
                dod={"acceptance_criteria": ["pytest"]},
            ),
            MilestoneTask(
                title="Security Audit",
                description="Audit endpoint",
                dod={"acceptance_criteria": ["audit"]},
            ),
        ]
        assignments = await pm.recommend_milestone_assignments(milestones, project_id="proj-1")
        assert set(assignments.keys()) == {m.milestone_id for m in milestones}
        assert assignments[milestones[0].milestone_id].selected_provider in ("sim-sub-a", "sim-sub-b")
        assert assignments[milestones[1].milestone_id].selected_provider in ("sim-sub-a", "sim-sub-b")

        # 3. Register workstream tasks in kanban_tasks
        created = await pm.register_workstream_tasks(
            db,
            [
                {
                    "id": "ws-1",
                    "title": "Dynamic Integration",
                    "description": "Wire control plane",
                    "role": "developer",
                    "dependencies": [],
                    "acceptance_criteria": ["All tests pass"],
                }
            ],
        )
        assert created == ["ws-1"]
        stored = await db.get_task("ws-1")
        assert stored is not None
        assert stored.title == "Dynamic Integration"


@pytest.mark.asyncio
async def test_orchestrator_start_end_to_end_live_dynamic_wiring(tmp_path: Path) -> None:
    import json
    from dagger.agents.orchestrator import Orchestrator
    from dagger.providers.base import ProviderError
    from dagger.schema import AgentContainer, EndpointCapability, KanbanTask

    db_path = tmp_path / "e2e_dynamic.db"
    async with DatabaseManager(db_path, seed_path=False) as db:
        for existing in await db.list_containers():
            await db.upsert_container(existing.model_copy(update={"active": False}))
        await db.upsert_container(
            AgentContainer(
                container_id="c-sub-a",
                name="Sub A",
                role="developer",
                provider="claude",
                model="claude-sonnet-4-6",
                allowed_tools=["read", "write"],
                cost_tier="flat_subscription",
            )
        )
        await db.upsert_container(
            AgentContainer(
                container_id="c-sub-b",
                name="Sub B",
                role="developer",
                provider="codex",
                model="gpt-5",
                allowed_tools=["read", "write"],
                cost_tier="flat_subscription",
            )
        )
        await db.upsert_capability(EndpointCapability(provider="claude", model_name="claude-sonnet-4-6", healthy=True))
        await db.upsert_capability(EndpointCapability(provider="codex", model_name="gpt-5", healthy=True))

        cp = _TestControlPlane(db)
        await cp.initialize()

        class _PlanExecutor:
            async def __call__(self, prompt: str) -> str:
                return json.dumps(
                    {
                        "milestones": [
                            {
                                "milestone_id": "ms-e2e-1",
                                "title": "Build feature",
                                "description": "Implement",
                                "dod": {
                                    "acceptance_criteria": ["true"],
                                    "expected_artifacts": [],
                                    "verification_commands": ["true"],
                                },
                            },
                            {
                                "milestone_id": "ms-e2e-2",
                                "title": "Verify feature",
                                "description": "Verify",
                                "depends_on": ["ms-e2e-1"],
                                "dod": {
                                    "acceptance_criteria": ["true"],
                                    "expected_artifacts": [],
                                    "verification_commands": ["true"],
                                },
                            },
                        ]
                    }
                )

        class _FlakyRegistry:
            def __init__(self) -> None:
                self.calls = 0

            def get(self, provider: str):
                reg = self

                class _Runner:
                    async def run(self, container, envelope, usage_context=None):
                        reg.calls += 1
                        if reg.calls == 1:
                            raise ProviderError("503 service unavailable")
                        return "done"

                return _Runner()

        pm = ProjectManager(workspace=tmp_path, planner=_PlanExecutor(), dynamic_control_plane=cp)
        orch = Orchestrator(
            db=db,
            registry=_FlakyRegistry(),
            project_manager=pm,
            worktree_path=tmp_path,
            bus_path=tmp_path / "bus",
            dynamic_control_plane=cp,
        )
        await db.upsert_task(KanbanTask(task_id="t-e2e", title="E2E", description="Run E2E"))
        result = await orch.start("run-e2e-1", "t-e2e")
        assert result is not None

        async with db._lock:
            leases = await db._connection.execute_fetchall("SELECT * FROM authoritative_leases")
            decisions = await db._connection.execute_fetchall("SELECT * FROM assignment_decisions")
            reservations = await db._connection.execute_fetchall("SELECT status FROM resource_reservations")
            failovers = await db._connection.execute_fetchall("SELECT * FROM failover_events")
            checkpoints = await db._connection.execute_fetchall("SELECT * FROM execution_checkpoints")
            audits = await db._connection.execute_fetchall("SELECT * FROM governance_audit_log")

        outcomes = await db.list_performance_outcomes()
        assert len(leases) >= 1
        assert len(decisions) >= 1
        assert any(r[0] == "consumed" for r in reservations)
        assert len(outcomes) >= 1
        assert outcomes[0].provider_id != "unknown"
        assert outcomes[0].model_id != "unknown"
        assert outcomes[0].run_id == "run-e2e-1"
        assert outcomes[0].task_id in ("ms-e2e-1", "ms-e2e-2")
        assert len(failovers) >= 1
        assert len(checkpoints) >= 1
        assert len(audits) >= 1


@pytest.mark.asyncio
async def test_orchestrator_run_provider_failover_updates_milestone_assigned_container_and_persists_event(
    tmp_path: Path,
) -> None:
    import json
    from dagger.agents.orchestrator import Orchestrator
    from dagger.providers.base import ProviderError
    from dagger.schema import AgentContainer, EndpointCapability, KanbanTask

    db_path = tmp_path / "failover_container_key.db"
    async with DatabaseManager(db_path, seed_path=False) as db:
        for existing in await db.list_containers():
            await db.upsert_container(existing.model_copy(update={"active": False}))
        await db.upsert_container(
            AgentContainer(
                container_id="c-primary",
                name="Primary",
                role="tdd_engineer",
                provider="claude",
                model="claude-sonnet-4-6",
                allowed_tools=["read", "write"],
                cost_tier="flat_subscription",
            )
        )
        await db.upsert_container(
            AgentContainer(
                container_id="c-fallback",
                name="Fallback",
                role="code_patcher",
                provider="codex",
                model="gpt-5",
                allowed_tools=["read", "write"],
                cost_tier="flat_subscription",
            )
        )
        await db.upsert_capability(
            EndpointCapability(provider="claude", model_name="claude-sonnet-4-6", healthy=True)
        )
        await db.upsert_capability(
            EndpointCapability(provider="codex", model_name="gpt-5", healthy=True)
        )

        cp = _TestControlPlane(db)
        await cp.initialize()

        class _PlanExecutor:
            async def __call__(self, prompt: str) -> str:
                return json.dumps(
                    {
                        "milestones": [
                            {
                                "milestone_id": "ms-fo-1",
                                "title": "Failover task",
                                "description": "Implement",
                                "dod": {
                                    "acceptance_criteria": ["true"],
                                    "expected_artifacts": [],
                                    "verification_commands": ["true"],
                                },
                            },
                            {
                                "milestone_id": "ms-fo-2",
                                "title": "Verify task",
                                "description": "Verify",
                                "depends_on": ["ms-fo-1"],
                                "dod": {
                                    "acceptance_criteria": ["true"],
                                    "expected_artifacts": [],
                                    "verification_commands": ["true"],
                                },
                            },
                        ]
                    }
                )

        class _Runner:
            def __init__(self, provider: str) -> None:
                self.provider = provider

            async def run(self, prompt: str, **kwargs: object) -> str:
                if self.provider == "claude":
                    raise ProviderError("timed out")
                return "ok"

        class _Registry:
            def get(self, provider: str) -> _Runner:
                return _Runner(provider)

        pm = ProjectManager(workspace=tmp_path, planner=_PlanExecutor(), dynamic_control_plane=cp)
        orch = Orchestrator(
            db=db,
            registry=_Registry(),  # type: ignore[arg-type]
            project_manager=pm,
            worktree_path=tmp_path,
            bus_path=tmp_path / "bus",
            dynamic_control_plane=cp,
        )
        await db.upsert_task(KanbanTask(task_id="t-fo", title="Failover", description="Run failover"))
        result = await orch.start("run-fo-1", "t-fo")
        assert result is not None

        task = await db.get_task(result["kanban_id"])
        assert task is not None
        ms = next(m for m in task.milestones if m.milestone_id == "ms-fo-1")
        assert ms.assigned_container_id == "c-fallback"

        async with db._lock:
            failovers = await db._connection.execute_fetchall(
                "SELECT * FROM failover_events WHERE run_id = ?",
                ("run-fo-1",),
            )
        assert len(failovers) >= 1
