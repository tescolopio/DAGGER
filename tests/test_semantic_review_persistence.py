"""Offline tests for semantic review persistence and revision evidence."""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore
from dagger.dynamic.models import AssignmentDecision, GovernanceAuditEvent
from dagger.project_schema import (
    KnowledgeItem,
    ProjectAIGenerationProvenance,
    ProjectPlanSnapshot,
    RequirementCoverageRecord,
    SemanticReviewFinding,
    SprintRecord,
    UserDecisionItem,
    WorkItem,
)


async def _candidate(db: DatabaseManager):
    project, _, _ = await db.projects.create_project(
        "Review project", create_setup=False
    )
    requirement = await db.projects.upsert_knowledge_item(
        KnowledgeItem(
            project_id=project.project_id,
            ref_code="REQ-001",
            kind="requirement",
            title="Search items",
            description="Search by name",
            validation_status="approved",
            acceptance_criteria=["Results match the name"],
        )
    )
    work = WorkItem(
        project_id=project.project_id,
        ref_code="WI-001",
        title="Implement search",
        description="Match names",
        related_requirements=[requirement.ref_code],
    )
    plan = await db.projects.create_plan_bundle(
        project.project_id,
        ProjectPlanSnapshot(executive_summary="Search"),
        releases=[],
        sprints=[],
        work_items=[work],
    )
    return project, requirement, work, plan


@pytest.mark.asyncio
async def test_review_request_is_atomic_across_connections_and_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "requests.db"
    async with DatabaseManager(path, seed_path=False) as first:
        project, _, work, plan = await _candidate(first)
        async with DatabaseManager(path, seed_path=False) as second:
            requests = await asyncio.gather(
                first.projects.request_semantic_review(project.project_id, plan.plan_version_id, "one"),
                second.projects.request_semantic_review(project.project_id, plan.plan_version_id, "two"),
            )
            assert requests[0].review_id == requests[1].review_id
            await first.projects.upsert_work_item(work.model_copy(update={"description": "Revised"}))
            revised = await second.projects.request_semantic_review(
                project.project_id, plan.plan_version_id, "three",
            )
            assert revised.review_id != requests[0].review_id
    async with DatabaseManager(path, seed_path=False) as reopened:
        original = await reopened.projects.request_semantic_review(
            project.project_id, plan.plan_version_id, "one",
        )
        assert original.review_id == requests[0].review_id
        assert original.status == "INVALIDATED"


@pytest.mark.asyncio
async def test_missing_provenance_cannot_bypass_ai_plan_governance(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "governance.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        assert plan.generation_provenance is None
        identities = LocalIdentityStore(db)
        owner = await identities.enroll_first_owner(
            "review-test-owner", "Review Test Owner", "review-test-passphrase"
        )
        await identities.attach_new_project_owner(project.project_id, owner)
        operations = (
            db.projects.approve_plan_version,
            db.projects.publish_plan_version,
            db.projects.authorize_development,
        )
        for operation in operations:
            with pytest.raises(ValueError, match="independent semantic review"):
                await operation(project.project_id, plan.plan_version_id, owner.principal_id)


@pytest.mark.asyncio
async def test_recovery_waits_for_active_lease_and_ignores_unrequested_reviews(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "recovery.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        other_plan = await db.projects.create_plan_bundle(
            project.project_id, ProjectPlanSnapshot(executive_summary="Other"),
            releases=[], sprints=[], work_items=[],
        )
        await db.projects.create_semantic_review(project.project_id, other_plan.plan_version_id)
        requested = await db.projects.request_semantic_review(project.project_id, plan.plan_version_id, "restart")
        assert [r.review_id for r in await db.projects.list_recoverable_semantic_reviews()] == [requested.review_id]
        lease = await db.acquire_authoritative_lease(
            f"semantic-review:{project.project_id}:{plan.plan_version_id}", "other-process", ttl_seconds=120,
        )
        assert await db.projects.list_recoverable_semantic_reviews() == []
        conn = await db._get_connection()
        await conn.execute(
            "UPDATE authoritative_leases SET expires_at = ? WHERE lease_key = ?",
            ("2000-01-01T00:00:00+00:00", lease.lease_key),
        )
        await conn.commit()
        assert [r.review_id for r in await db.projects.list_recoverable_semantic_reviews()] == [requested.review_id]


@pytest.mark.asyncio
async def test_review_evidence_tracks_plan_and_material_changes(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        evidence = await db.projects.get_current_review_evidence(
            project.project_id, review.review_id
        )
        assert evidence.content["work_items"][0]["work_item_id"] == work.work_item_id
        assert await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )

        await db.projects.upsert_work_item(
            work.model_copy(update={"status": "In Progress"})
        )
        assert await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )
        await db.projects.upsert_work_item(
            work.model_copy(update={"description": "Match names and aliases"})
        )
        assert not await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )
        assert (
            await db.projects.get_semantic_review(project.project_id, review.review_id)
        ).status == "INVALIDATED"


@pytest.mark.asyncio
async def test_migrations_are_additive_and_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "existing.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE legacy_data (value TEXT)")
        conn.execute("INSERT INTO legacy_data VALUES ('preserved')")
    for _ in range(2):
        async with DatabaseManager(path, seed_path=False) as db:
            conn = db._connection
            assert (await (await conn.execute("PRAGMA journal_mode")).fetchone())[
                0
            ] == "wal"
            assert (
                await (await conn.execute("SELECT value FROM legacy_data")).fetchone()
            )[0] == "preserved"
            rows = await (
                await conn.execute(
                    "SELECT version FROM schema_migrations WHERE version = 'semantic_review_v1'"
                )
            ).fetchall()
            assert len(rows) == 1


@pytest.mark.asyncio
async def test_review_records_are_project_scoped_idempotent_and_survive_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reviews.db"
    async with DatabaseManager(path, seed_path=False) as db:
        project, req, work, plan = await _candidate(db)
        other, _, _ = await db.projects.create_project("Other", create_setup=False)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        with pytest.raises(ValueError, match="not found"):
            await db.projects.get_semantic_review(other.project_id, review.review_id)
        with pytest.raises(ValueError, match="not in progress"):
            await db.projects.complete_semantic_review(
                project.project_id, review.review_id, "BLOCKED"
            )
        await db.projects.start_semantic_review(project.project_id, review.review_id)
        coverage = RequirementCoverageRecord(
            project_id=project.project_id,
            requirement_id=req.knowledge_id,
            requirement_revision=req.revision,
            review_id=review.review_id,
            plan_version_id=plan.plan_version_id,
            work_item_ids=[work.work_item_id],
            reference_coverage="REFERENCED",
            semantic_coverage="INSUFFICIENT_COVERAGE",
        )
        finding = SemanticReviewFinding(
            review_id=review.review_id,
            project_id=project.project_id,
            requirement_ref=req.ref_code,
            work_item_ids=[work.work_item_id],
            category="gap",
            severity="HIGH",
            description="Missing edge case",
            rationale="API_KEY=sk-abcdefghijklmnop123456789",
        )
        with pytest.raises(ValueError, match="incomplete"):
            await db.projects.complete_semantic_review(
                project.project_id, review.review_id, "BLOCKED"
            )
        with pytest.raises(ValueError, match="another project"):
            await db.projects.record_requirement_coverage(
                project.project_id,
                review.review_id,
                [coverage.model_copy(update={"project_id": other.project_id})],
            )
        await db.projects.record_review_findings(
            project.project_id, review.review_id, [finding]
        )
        await db.projects.record_review_findings(
            project.project_id, review.review_id, [finding]
        )
        await db.projects.record_requirement_coverage(
            project.project_id, review.review_id, [coverage]
        )
        await db.projects.record_requirement_coverage(
            project.project_id, review.review_id, [coverage]
        )
        with pytest.raises(ValueError, match="independently verified"):
            await db.projects.complete_semantic_review(
                project.project_id, review.review_id, "PASSED"
            )
        completed = await db.projects.complete_semantic_review(
            project.project_id, review.review_id, "BLOCKED"
        )
        assert (
            completed.status == "COMPLETED" and completed.independence == "UNVERIFIED"
        )
        review_id, project_id = review.review_id, project.project_id
    async with DatabaseManager(path, seed_path=False) as db:
        persisted = await db.projects.get_semantic_review(project_id, review_id)
        assert persisted.outcome == "BLOCKED"
        assert (
            len(
                await db.projects.get_requirement_coverage_matrix(project_id, review_id)
            )
            == 1
        )
        findings = await db.projects.list_review_findings(project_id, review_id)
        assert len(findings) == 1 and "sk-abcdefghijklmnop" not in findings[0].rationale
        replacement = await db.projects.create_semantic_review(
            project_id, persisted.plan_version_id
        )
        superseded = await db.projects.supersede_semantic_review(
            project_id, review_id, replacement.review_id
        )
        assert superseded.status == "SUPERSEDED"
        assert len(await db.projects.list_semantic_reviews(project_id)) == 2
        assert (
            await db.projects.get_current_review_evidence(project_id, review_id)
        ).content_digest == persisted.content_digest


@pytest.mark.asyncio
async def test_revision_and_untracked_database_changes_are_detected(
    tmp_path: Path,
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, req, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        conn = db._connection
        changed = work.model_copy(update={"description": "Out-of-band change"})
        async with db._lock:
            await conn.execute(
                "UPDATE project_work_items SET data = ? WHERE work_item_id = ?",
                (changed.model_dump_json(), work.work_item_id),
            )
            await conn.commit()
        assert not await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )
        await db.projects.upsert_knowledge_item(
            req.model_copy(update={"description": "Changed requirement"})
        )
        invalidated = await db.projects.get_semantic_review(
            project.project_id, review.review_id
        )
        assert invalidated.status == "INVALIDATED"
        events = await db.projects.list_audit_events(project.project_id)
        assert any(e.event_type == "SEMANTIC_REVIEW_INVALIDATED" for e in events)


@pytest.mark.asyncio
async def test_concurrent_review_and_edit_never_leave_review_fresh_for_old_content(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reviews.db"
    async with (
        DatabaseManager(path, seed_path=False) as db,
        DatabaseManager(path, seed_path=False) as other,
    ):
        project, _, work, plan = await _candidate(db)
        review, _ = await asyncio.gather(
            db.projects.create_semantic_review(
                project.project_id, plan.plan_version_id
            ),
            other.projects.upsert_work_item(
                work.model_copy(update={"description": "New description"})
            ),
        )
        evidence = await db.projects.get_current_review_evidence(
            project.project_id, review.review_id
        )
        captured = evidence.content["work_items"][0]["description"]
        if captured != "New description":
            assert not await db.projects.evaluate_review_freshness(
                project.project_id, review.review_id
            )


@pytest.mark.asyncio
async def test_fingerprint_normalizes_dictionary_order_and_plan_edit_invalidates(
    tmp_path: Path,
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        snapshot = ProjectPlanSnapshot(
            components=[{"name": "Search", "purpose": "Find"}]
        )
        plan = await db.projects.update_plan_draft(
            project.project_id, plan.plan_version_id, snapshot
        )
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        reordered = ProjectPlanSnapshot(
            components=[{"purpose": "Find", "name": "Search"}]
        )
        same = await db.projects.update_plan_draft(
            project.project_id, plan.plan_version_id, reordered
        )
        assert same.revision == plan.revision
        assert await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )
        changed = await db.projects.update_plan_draft(
            project.project_id,
            plan.plan_version_id,
            ProjectPlanSnapshot(mvp_scope=["Search by alias"]),
        )
        assert changed.revision == plan.revision + 1
        assert not await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )


@pytest.mark.asyncio
async def test_incomplete_evidence_and_unredacted_source_fail_closed(
    tmp_path: Path,
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        await db.projects.start_semantic_review(project.project_id, review.review_id)
        conn = db._connection
        async with db._lock:
            await conn.execute(
                "DELETE FROM semantic_review_evidence WHERE review_id = ?",
                (review.review_id,),
            )
            await conn.commit()
        assert not await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )
        with pytest.raises(ValueError, match="evidence is missing"):
            await db.projects.complete_semantic_review(
                project.project_id, review.review_id, "BLOCKED"
            )
        await db.projects.upsert_work_item(
            work.model_copy(
                update={"description": "API_KEY=sk-abcdefghijklmnop123456789"}
            )
        )
        with pytest.raises(ValueError, match="sensitive material"):
            await db.projects.create_semantic_review(
                project.project_id, plan.plan_version_id
            )


@pytest.mark.asyncio
async def test_review_creation_rolls_back_if_audit_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)

        async def fail(*args, **kwargs):
            raise RuntimeError("audit failure")

        monkeypatch.setattr(db.projects, "_review_audit", fail)
        with pytest.raises(RuntimeError, match="audit failure"):
            await db.projects.create_semantic_review(
                project.project_id, plan.plan_version_id
            )
        assert await db.projects.list_semantic_reviews(project.project_id) == []


@pytest.mark.parametrize(
    "change",
    ["requirement", "acceptance", "scope", "dependency", "verification", "regenerate"],
)
@pytest.mark.asyncio
async def test_material_changes_invalidate_reviews(tmp_path: Path, change: str) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, req, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        if change == "requirement":
            await db.projects.upsert_knowledge_item(
                req.model_copy(update={"validation_status": "rejected"})
            )
        elif change == "acceptance":
            await db.projects.upsert_knowledge_item(
                req.model_copy(update={"acceptance_criteria": ["New criterion"]})
            )
        elif change == "scope":
            await db.projects.upsert_knowledge_item(
                KnowledgeItem(
                    project_id=project.project_id,
                    ref_code="SCOPE-001",
                    kind="scope_boundary",
                    title="Local only",
                    validation_status="approved",
                )
            )
        elif change == "dependency":
            await db.projects.upsert_work_item(
                work.model_copy(update={"dependencies": ["WI-000"]})
            )
        elif change == "verification":
            await db.projects.upsert_work_item(
                work.model_copy(update={"test_requirements": ["Run integration tests"]})
            )
        else:
            await db.projects.create_plan_version(
                project.project_id, ProjectPlanSnapshot(executive_summary="New plan")
            )
        assert (
            await db.projects.get_semantic_review(project.project_id, review.review_id)
        ).status == "INVALIDATED"
        assert not await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )


@pytest.mark.asyncio
async def test_findings_batch_rolls_back_for_invalid_reference(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, req, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        await db.projects.start_semantic_review(project.project_id, review.review_id)
        valid = SemanticReviewFinding(
            review_id=review.review_id,
            project_id=project.project_id,
            requirement_ref=req.ref_code,
            work_item_ids=[work.work_item_id],
            category="gap",
            severity="HIGH",
            description="Gap",
        )
        invalid = valid.model_copy(
            update={"finding_id": "other", "work_item_ids": ["foreign"]}
        )
        with pytest.raises(ValueError, match="unknown"):
            await db.projects.record_review_findings(
                project.project_id, review.review_id, [valid, invalid]
            )
        assert (
            await db.projects.list_review_findings(project.project_id, review.review_id)
            == []
        )


@pytest.mark.asyncio
async def test_interrupted_review_remains_incomplete_after_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reviews.db"
    async with DatabaseManager(path, seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        await db.projects.start_semantic_review(project.project_id, review.review_id)
    async with DatabaseManager(path, seed_path=False) as db:
        restored = await db.projects.get_semantic_review(
            project.project_id, review.review_id
        )
        assert restored.status == "IN_PROGRESS"
        assert restored.outcome == "NOT_ASSESSED" and restored.completed_at is None
        failed = await db.projects.fail_semantic_review(
            project.project_id, review.review_id, "Interrupted"
        )
        assert failed.status == "FAILED"


@pytest.mark.asyncio
async def test_assignment_must_be_attributable_to_project(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        other, _, _ = await db.projects.create_project("Other", create_setup=False)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        assignment = AssignmentDecision(
            request_id="request",
            run_id="execution",
            task_id="review-task",
            role="reviewer",
            selected_provider="test-provider",
            selected_model="test-model",
            profile_key="profile",
        )
        await db.record_assignment_decision(assignment)
        await db.append_governance_audit_event(
            GovernanceAuditEvent(
                project_id=other.project_id,
                actor="test",
                action="assignment_decision",
                details={"decision_id": assignment.decision_id},
            )
        )
        identity = dict(
            reviewer_assignment_id=assignment.decision_id,
            reviewer_execution_id=assignment.run_id,
            reviewer_provider=assignment.selected_provider,
            reviewer_model=assignment.selected_model,
        )
        with pytest.raises(ValueError, match="not attributable"):
            await db.projects.start_semantic_review(
                project.project_id, review.review_id, **identity
            )
        await db.append_governance_audit_event(
            GovernanceAuditEvent(
                project_id=project.project_id,
                actor="test",
                action="assignment_decision",
                details={"decision_id": assignment.decision_id},
            )
        )
        started = await db.projects.start_semantic_review(
            project.project_id, review.review_id, **identity
        )
        assert started.reviewer_assignment_id == assignment.decision_id
        assert started.independence == "UNVERIFIED"


@pytest.mark.asyncio
async def test_planner_execution_cannot_be_recorded_as_reviewer(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, work, _ = await _candidate(db)
        provenance = ProjectAIGenerationProvenance(
            mode="AI_DRIVEN",
            operation="planning",
            source="provider_model",
            execution_id="planner-run",
            provider_id="test",
            model="model",
            assignment_id="planner-assignment",
        )
        plan = await db.projects.create_plan_bundle(
            project.project_id,
            ProjectPlanSnapshot(),
            releases=[],
            sprints=[],
            work_items=[
                work.model_copy(
                    update={"work_item_id": "new-work", "ref_code": "WI-002"}
                )
            ],
            generation_provenance=provenance,
        )
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        assignment = AssignmentDecision(
            request_id="request",
            run_id="planner-run",
            task_id="review-task",
            role="reviewer",
            selected_provider="test",
            selected_model="model",
            profile_key="profile",
        )
        await db.record_assignment_decision(assignment)
        await db.append_governance_audit_event(
            GovernanceAuditEvent(
                project_id=project.project_id,
                actor="test",
                action="assignment_decision",
                details={"decision_id": assignment.decision_id},
            )
        )
        with pytest.raises(ValueError, match="cannot review itself"):
            await db.projects.start_semantic_review(
                project.project_id,
                review.review_id,
                reviewer_assignment_id=assignment.decision_id,
                reviewer_provider="test",
                reviewer_model="model",
                reviewer_execution_id="planner-run",
            )


@pytest.mark.asyncio
async def test_material_write_and_invalidation_roll_back_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )

        async def fail(*args, **kwargs):
            raise RuntimeError("audit failure")

        monkeypatch.setattr(db.projects, "_review_audit", fail)
        with pytest.raises(RuntimeError, match="audit failure"):
            await db.projects.upsert_work_item(
                work.model_copy(update={"description": "changed"})
            )
        assert (
            await db.projects.get_work_item(work.work_item_id)
        ).description == work.description
        assert (
            await db.projects.get_semantic_review(project.project_id, review.review_id)
        ).status == "PENDING"
        assert await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )


@pytest.mark.asyncio
async def test_unordered_dependency_reordering_is_not_material(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, work, plan = await _candidate(db)
        work = work.model_copy(update={"dependencies": ["a", "b"]})
        await db.projects.upsert_work_item(work)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        await db.projects.upsert_work_item(
            work.model_copy(update={"dependencies": ["b", "a"]})
        )
        assert await db.projects.evaluate_review_freshness(
            project.project_id, review.review_id
        )


@pytest.mark.asyncio
async def test_approved_non_mvp_requirement_changes_invalidate_review(
    tmp_path: Path,
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        later = await db.projects.upsert_knowledge_item(
            KnowledgeItem(
                project_id=project.project_id,
                ref_code="REQ-002",
                kind="requirement",
                title="Export",
                mvp=False,
                validation_status="approved",
            )
        )
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        evidence = await db.projects.get_current_review_evidence(
            project.project_id, review.review_id
        )
        assert later.knowledge_id in {
            item["knowledge_id"] for item in evidence.content["requirements"]
        }
        await db.projects.upsert_knowledge_item(
            later.model_copy(update={"description": "Export as CSV"})
        )
        assert (
            await db.projects.get_semantic_review(project.project_id, review.review_id)
        ).status == "INVALIDATED"


@pytest.mark.asyncio
async def test_invalid_outcome_cannot_corrupt_review(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, req, work, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        await db.projects.start_semantic_review(project.project_id, review.review_id)
        await db.projects.record_requirement_coverage(
            project.project_id,
            review.review_id,
            [
                RequirementCoverageRecord(
                    project_id=project.project_id,
                    requirement_id=req.knowledge_id,
                    requirement_revision=req.revision,
                    review_id=review.review_id,
                    plan_version_id=plan.plan_version_id,
                    work_item_ids=[work.work_item_id],
                    reference_coverage="REFERENCED",
                    semantic_coverage="COVERED",
                )
            ],
        )
        with pytest.raises(ValueError, match="outcome"):
            await db.projects.complete_semantic_review(
                project.project_id, review.review_id, "INVALID"
            )  # type: ignore[arg-type]
        assert (
            await db.projects.get_semantic_review(project.project_id, review.review_id)
        ).status == "IN_PROGRESS"


@pytest.mark.asyncio
async def test_existing_lifecycle_data_survives_review_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "existing-lifecycle.db"
    async with DatabaseManager(path, seed_path=False) as db:
        project, req, work, plan = await _candidate(db)
    with sqlite3.connect(path) as conn:
        for table in (
            "semantic_review_coverage",
            "semantic_review_findings",
            "semantic_review_evidence",
            "semantic_reviews",
        ):
            conn.execute(f"DROP TABLE {table}")
        conn.execute(
            "DELETE FROM schema_migrations WHERE version = 'semantic_review_v1'"
        )
    for _ in range(2):
        async with DatabaseManager(path, seed_path=False) as db:
            assert (
                await db.projects.get_work_item(work.work_item_id)
            ).description == work.description
            review = await db.projects.create_semantic_review(
                project.project_id, plan.plan_version_id
            )
            evidence = await db.projects.get_current_review_evidence(
                project.project_id, review.review_id
            )
            assert (
                evidence.content["requirements"][0]["knowledge_id"] == req.knowledge_id
            )


@pytest.mark.parametrize("kind", ["sprint", "architecture"])
@pytest.mark.asyncio
async def test_sprint_and_architecture_changes_invalidate_review(
    tmp_path: Path, kind: str
) -> None:
    async with DatabaseManager(tmp_path / "reviews.db", seed_path=False) as db:
        project, _, _, plan = await _candidate(db)
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        if kind == "sprint":
            await db.projects.upsert_sprint(
                SprintRecord(
                    project_id=project.project_id,
                    name="Sprint 1",
                    goal="Deliver search",
                )
            )
        else:
            decision = await db.projects.create_decision(
                UserDecisionItem(
                    project_id=project.project_id,
                    title="Data storage",
                    category="architecture",
                )
            )
            assert await db.projects.evaluate_review_freshness(
                project.project_id, review.review_id
            )
            await db.projects.resolve_decision(
                decision.decision_id, resolution_notes="Use SQLite"
            )
        assert (
            await db.projects.get_semantic_review(project.project_id, review.review_id)
        ).status == "INVALIDATED"
