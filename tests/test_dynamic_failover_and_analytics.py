"""Tests for Phase 7 (Failover & Checkpointing) and Phase 8 (Performance Analytics)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dagger.db import DatabaseManager
from dagger.dynamic.analytics import PerformanceAnalytics
from dagger.dynamic.failover import (
    FailoverCoordinator,
    FailoverLoopExceededError,
    LeaseConflictError,
)
from dagger.dynamic.governance import GovernanceGuard
from dagger.dynamic.models import AssignmentOutcomeRecord, FailoverReason, ModelCapabilityProfile


@pytest.mark.asyncio
async def test_checkpoint_redaction_and_resume_handoff(tmp_path: Path) -> None:
    db_path = tmp_path / "dagger.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    try:
        gov = GovernanceGuard(db)
        coord = FailoverCoordinator(db, gov)

        cp = await coord.capture_checkpoint(
            task_id="task-1",
            run_id="run-1",
            role="developer",
            agent_instance_id="dev-1",
            provider_id="openai",
            model_id="gpt-4o",
            step_index=3,
            current_task_state="implementing failover with OPENAI_API_KEY=sk-secret1234567890abcdef",
            completed_work=["designed schema", "wrote models"],
            project_context={"repo": "dagger", "api_key": "sk-supersecretkey123456789"},
            outstanding_requirements=["add unit tests"],
            technical_decisions=["use monotonic fence_token"],
            modified_files=["src/dagger/dynamic/failover.py"],
            test_results={"passed": 5, "failed": 0},
            known_issues=["none"],
            remaining_actions=["run pytest"],
        )

        # Verify secrets were redacted
        assert "sk-secret1234567890abcdef" not in cp.state_payload["current_task_state"]
        assert "sk-supersecretkey123456789" not in str(cp.state_payload["project_context"])
        assert "[REDACTED]" in cp.state_payload["current_task_state"]
        assert cp.state_payload["project_context"]["api_key"] == "[REDACTED]"

        # Verify full field preservation & resume handoff
        latest = await coord.get_latest_checkpoint("task-1", run_id="run-1")
        assert latest is not None
        assert latest.checkpoint_id == cp.checkpoint_id

        handoff = coord.build_resume_handoff(latest)
        assert handoff["checkpoint_id"] == cp.checkpoint_id
        assert handoff["completed_work"] == ["designed schema", "wrote models"]
        assert handoff["remaining_actions"] == ["run pytest"]
        assert handoff["modified_files"] == ["src/dagger/dynamic/failover.py"]
        assert "Do NOT duplicate 2 completed work item(s)" in handoff["resume_instructions"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_single_authoritative_lease_and_fencing(tmp_path: Path) -> None:
    db_path = tmp_path / "dagger.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    try:
        gov = GovernanceGuard(db)
        coord = FailoverCoordinator(db, gov)

        lease1 = await coord.acquire_control_lease("proj-1", "orchestrator", "orch-A")
        assert lease1.fence_token == 1
        assert await coord.validate_lease("proj-1", "orchestrator", "orch-A", lease1.fence_token)

        # Another orchestrator cannot acquire while orch-A holds active lease
        with pytest.raises(LeaseConflictError):
            await coord.acquire_control_lease("proj-1", "orchestrator", "orch-B")

        # Project manager lease is independent
        pm_lease = await coord.acquire_control_lease("proj-1", "project_manager", "pm-A")
        assert pm_lease.fence_token == 1

        # Transfer orchestrator leadership to orch-B
        lease2 = await coord.transfer_control_lease(
            project_id="proj-1",
            role="orchestrator",
            from_holder_id="orch-A",
            to_holder_id="orch-B",
            reason="provider_outage",
            checkpoint_id="cp-1",
        )
        assert lease2.fence_token == 2
        assert lease2.owner_id == "orch-B"

        # Stale orch-A is immediately fenced off
        assert not await coord.validate_lease("proj-1", "orchestrator", "orch-A", lease1.fence_token)
        assert await coord.validate_lease("proj-1", "orchestrator", "orch-B", lease2.fence_token)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_all_failover_reasons_and_bounded_loop_escalation(tmp_path: Path) -> None:
    db_path = tmp_path / "dagger.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    try:
        gov = GovernanceGuard(db)
        coord = FailoverCoordinator(db, gov, max_failover_hops=3)

        all_reasons: list[FailoverReason] = [
            "usage_exhaustion",
            "provider_outage",
            "auth_expiration",
            "model_unavailable",
            "excessive_latency",
            "repeated_failure",
            "context_limit",
            "resource_constraint",
            "manual_override",
        ]

        for idx, reason in enumerate(all_reasons):
            ev = await coord.execute_failover(
                run_id=f"run-{idx}",
                task_id=f"task-{idx}",
                project_id="proj-1",
                role="developer",
                from_provider="prov-a",
                from_model="model-1",
                reason=reason,
                candidate_selector=lambda excluded: ("prov-b", "model-2", "cli"),
                checkpoint_payload={"current_task_state": f"failing on {reason}"},
            )
            assert ev.reason == reason
            assert ev.to_provider == "prov-b"

        # Duplicate-failure fail-fast escalation
        await coord.execute_failover(
            run_id="run-dup",
            task_id="task-dup",
            project_id="proj-1",
            role="developer",
            from_provider="prov-a",
            from_model="model-1",
            reason="provider_outage",
            candidate_selector=lambda excluded: ("prov-b", "model-2", "cli"),
        )
        with pytest.raises(FailoverLoopExceededError, match="Duplicate failure"):
            await coord.execute_failover(
                run_id="run-dup",
                task_id="task-dup",
                project_id="proj-1",
                role="developer",
                from_provider="prov-a",
                from_model="model-1",
                reason="provider_outage",
                candidate_selector=lambda excluded: ("prov-c", "model-3", "cli"),
            )

        # Max hop bound escalation
        await coord.execute_failover(
            run_id="run-hop",
            task_id="task-hop",
            project_id="proj-1",
            role="developer",
            from_provider="prov-a",
            from_model="model-1",
            reason="usage_exhaustion",
            candidate_selector=lambda excluded: ("prov-b", "model-2", "cli"),
            max_hops=2,
        )
        await coord.execute_failover(
            run_id="run-hop",
            task_id="task-hop",
            project_id="proj-1",
            role="developer",
            from_provider="prov-b",
            from_model="model-2",
            reason="excessive_latency",
            candidate_selector=lambda excluded: ("prov-c", "model-3", "cli"),
            max_hops=2,
        )
        with pytest.raises(FailoverLoopExceededError, match="hop limit"):
            await coord.execute_failover(
                run_id="run-hop",
                task_id="task-hop",
                project_id="proj-1",
                role="developer",
                from_provider="prov-c",
                from_model="model-3",
                reason="context_limit",
                candidate_selector=lambda excluded: ("prov-d", "model-4", "cli"),
                max_hops=2,
            )

        history = await coord.list_failover_history(run_id="run-hop", task_id="task-hop")
        assert len(history) == 2
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_analytics_validated_scoring_and_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "dagger.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    refined_records: list[AssignmentOutcomeRecord] = []

    try:
        analytics = PerformanceAnalytics(db)

        # Fast, self-reported, unvalidated agent
        fast_unvalidated = AssignmentOutcomeRecord(
            decision_id="dec-1",
            run_id="run-1",
            task_id="task-1",
            role="developer",
            provider_id="fast-prov",
            model_id="fast-model",
            profile_key=ModelCapabilityProfile.make_key("fast-prov", "fast-model"),
            success=True,
            latency_ms=200,
            quality_score=1.0,
        )
        rec1 = await analytics.record_outcome(
            fast_unvalidated,
            capability_refiner=refined_records.append,
            independently_validated=False,
            acceptance_status="accepted",
        )
        assert rec1.quality_score is not None
        assert rec1.quality_score <= 0.45

        # Slower, independently validated agent
        slow_validated = AssignmentOutcomeRecord(
            decision_id="dec-2",
            run_id="run-1",
            task_id="task-2",
            role="developer",
            provider_id="solid-prov",
            model_id="solid-model",
            profile_key=ModelCapabilityProfile.make_key("solid-prov", "solid-model"),
            success=True,
            latency_ms=4500,
            quality_score=0.9,
        )
        rec2 = await analytics.record_outcome(
            slow_validated,
            independently_validated=True,
            acceptance_status="accepted",
        )
        assert rec2.quality_score is not None
        assert rec2.quality_score > 0.90
        assert rec2.quality_score > rec1.quality_score
        assert len(refined_records) == 1

        ranked = await analytics.compare_models(role="developer")
        assert ranked[0]["profile_key"] == ModelCapabilityProfile.make_key("solid-prov", "solid-model")
        assert ranked[1]["profile_key"] == ModelCapabilityProfile.make_key("fast-prov", "fast-model")
    finally:
        await db.close()

    # Reopen DB and verify persistence
    db2 = DatabaseManager(db_path)
    await db2.initialize()
    try:
        analytics2 = PerformanceAnalytics(db2)
        score, conf, count = await analytics2.get_model_reliability_score(
            "solid-prov", "solid-model", role="developer"
        )
        assert count == 1
        assert conf == "estimated"
        assert score > 0.90
    finally:
        await db2.close()
