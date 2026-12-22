"""Offline corrective planning exercises real persistence and assignment."""

import asyncio
import json

import pytest

from dagger.db import DatabaseManager
from dagger.dynamic.control_plane import DynamicControlPlane
from dagger.identity import LocalIdentityStore
from dagger.project_ai import (
    DiscoveryModelResponse,
    ProjectAIExecutionError,
    execute_project_ai,
)
from dagger.project_schema import (
    KnowledgeItem,
    ProjectPlanSnapshot,
    RequirementCoverageRecord,
    SemanticCorrectionExecution,
    SemanticReviewFinding,
    UserDecisionItem,
    WorkItem,
)
from dagger.semantic_correction import (
    CorrectionValidation,
    CorrectiveProposal,
    execute_semantic_correction,
    validate_trusted_constraints,
)
from dagger.semantic_review_workflow import execute_authoritative_review
from tests.test_semantic_reviewer_execution import _add_provider, _review_response


@pytest.fixture
async def setup():
    async with DatabaseManager(":memory:", seed_path=False) as db:
        cp = DynamicControlPlane(db)
        await cp.initialize()
        await _add_provider(db, cp, "synthetic")
        project, _, _ = await db.projects.create_project(
            "Synthetic", create_setup=False
        )

        async def fake_planner(**kwargs):
            return json.dumps(
                {
                    "assistant_message": "Synthetic plan",
                    "questions": [],
                    "recommended_next_action": "Review",
                }
            )

        planning = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=fake_planner,
            project_id=project.project_id,
            operation="planning",
            role="project_manager",
            structured_context={"goal": "Synthetic planning"},
            response_schema=DiscoveryModelResponse,
        )
        requirement = await db.projects.upsert_knowledge_item(
            KnowledgeItem(
                project_id=project.project_id,
                ref_code="REQ-1",
                kind="requirement",
                title="Search",
                description="Search by name",
                validation_status="approved",
            )
        )
        work = WorkItem(
            project_id=project.project_id,
            ref_code="WI-1",
            title="Search",
            description="Match names",
            related_requirements=[requirement.ref_code],
        )
        plan = await db.projects.create_plan_bundle(
            project.project_id,
            ProjectPlanSnapshot(
                executive_summary="Search", expenditure_items=[{"item": "hosting"}]
            ),
            releases=[],
            sprints=[],
            work_items=[work],
            generation_provenance=planning.provenance,
        )
        await _add_provider(db, cp, "synthetic-reviewer")
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )

        async def fake_reviewer(**kwargs):
            response = _review_response(kwargs["prompt"])
            assessment = response["assessments"][0]
            assessment["semantic_coverage"] = "INSUFFICIENT_COVERAGE"
            assessment["severity"] = "HIGH"
            assessment["dimensions"]["verification_adequacy"] = "DEFICIENT"
            assessment["deficiencies"] = [
                {
                    "category": "gap",
                    "severity": "HIGH",
                    "description": "Missing empty search test",
                    "rationale": "Empty search is untested",
                    "corrective_action": "Test empty search",
                    "evidence_refs": assessment["evidence_refs"],
                    "blocking": True,
                    "requires_user_decision": False,
                }
            ]
            return json.dumps(response)

        review = await execute_authoritative_review(
            dynamic_control_plane=cp,
            invoke_provider=fake_reviewer,
            project_id=project.project_id,
            review_id=review.review_id,
        )
        assert review.authoritative and review.outcome == "CORRECTIONS_REQUIRED"
        (finding,) = await db.projects.list_review_findings(
            project.project_id, review.review_id
        )
        yield db, cp, project, requirement, work, plan, review, finding


def _proposal(finding):
    return {
        "work_items": [
            {
                "finding_ids": [finding.finding_id],
                "requirement_ref": finding.requirement_ref,
                "title": "Handle empty search",
                "description": "Specify and test empty search behavior",
                "acceptance_criteria": ["Empty search has defined behavior"],
                "definition_of_done": ["Tests pass"],
                "test_requirements": ["Exercise empty search"],
            }
        ]
    }


async def _attest(context, proposal):
    assert context["plan"]["snapshot"]["expenditure_items"] == [{"item": "hosting"}]
    return CorrectionValidation(
        requirements_compatible=True,
        decisions_compatible=True,
        financial_constraints_compatible=True,
        findings_addressed=True,
    )


@pytest.mark.asyncio
async def test_trusted_constraint_validator_rejects_out_of_scope_requirements():
    context = {
        "project": {"project_id": "project-a"},
        "plan": {"project_id": "project-a", "plan_version_id": "plan-a"},
        "review": {"project_id": "project-a", "plan_version_id": "plan-a"},
        "content_digest": "digest-a",
        "evidence": {
            "project_id": "project-a",
            "plan_version_id": "plan-a",
            "content_digest": "digest-a",
            "content": {
                "requirements": [{"ref_code": "REQ-1", "kind": "requirement"}]
            },
        },
        "findings": [{"finding_id": "finding-a", "requirement_ref": "REQ-1"}],
        "decisions": [],
    }
    proposal = CorrectiveProposal.model_validate(
        {
            "work_items": [
                {
                    "finding_ids": ["finding-a"],
                    "requirement_ref": "REQ-1",
                    "title": "Add the missing test",
                    "description": "Test the missing edge case.",
                    "acceptance_criteria": ["The edge case is covered."],
                    "definition_of_done": ["The test passes."],
                    "test_requirements": ["Run the focused test."],
                }
            ]
        }
    )
    validation = await validate_trusted_constraints(context, proposal)
    assert validation.requirements_compatible is True

    out_of_scope = proposal.model_copy(
        update={
            "work_items": [
                proposal.work_items[0].model_copy(update={"requirement_ref": "REQ-UNKNOWN"})
            ]
        }
    )
    with pytest.raises(ValueError, match="approved requirement"):
        await validate_trusted_constraints(context, out_of_scope)


@pytest.mark.asyncio
async def test_creates_separate_unapproved_draft_and_preserves_original(setup):
    db, cp, project, _, work, plan, review, finding = setup

    async def invoke(**kwargs):
        assert kwargs["permitted_tools"] == []
        return json.dumps(_proposal(finding))

    draft = await execute_semantic_correction(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
        validate_constraints=_attest,
    )
    assert draft.status == "draft" and not draft.immutable
    assert not draft.development_authorized and not draft.expenditure_approved
    assert draft.generation_provenance.source == "provider_model"
    assert draft.snapshot == plan.snapshot
    assert draft.work_item_ids[0] == work.work_item_id
    assert await db.projects.get_plan_version(plan.plan_version_id) == plan
    assert await db.projects.get_work_item(work.work_item_id) == work
    added = await db.projects.get_work_item(draft.work_item_ids[1])
    assert added.related_requirements == ["REQ-1"] and added.sprint_id is None
    assert added.revision_history[0]["finding_ids"] == [finding.finding_id]
    assert (
        await db.projects.get_semantic_review(project.project_id, review.review_id)
    ).status == "INVALIDATED"
    correction_reviews = await db.projects.list_semantic_reviews(
        project.project_id, draft.plan_version_id
    )
    assert len(correction_reviews) == 1
    assert correction_reviews[0].status == "PENDING"
    assert correction_reviews[0] in await db.projects.list_recoverable_semantic_reviews()
    identities = LocalIdentityStore(db)
    owner = await identities.enroll_first_owner(
        "correction-test-owner", "Correction Test Owner", "correction-test-passphrase"
    )
    await identities.attach_new_project_owner(project.project_id, owner)
    with pytest.raises(ValueError, match="latest semantic review must be complete and passing"):
        await db.projects.approve_plan_version(
            project.project_id, draft.plan_version_id, owner.principal_id
        )


@pytest.mark.asyncio
async def test_repeated_correction_submission_returns_same_draft(setup):
    db, cp, project, _, _, _, review, finding = setup
    calls = 0

    async def invoke(**kwargs):
        nonlocal calls
        calls += 1
        return json.dumps(_proposal(finding))

    first = await execute_semantic_correction(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
        request_id="same-correction-request",
        validate_constraints=_attest,
    )
    second = await execute_semantic_correction(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
        request_id="same-correction-request",
        validate_constraints=_attest,
    )
    correction = await db.projects.get_semantic_correction_execution(
        project.project_id, review.review_id
    )
    assert first.plan_version_id == second.plan_version_id
    assert calls == 1
    assert correction is not None
    assert correction.status == "COMPLETED"
    assert correction.attempt_count == 1
    assert correction.resulting_draft_version_id == first.plan_version_id
    assert correction.resulting_re_review_id is not None
    assert len(await db.projects.list_plan_versions(project.project_id)) == 2
    assert len(
        await db.projects.list_semantic_reviews(
            project.project_id, first.plan_version_id
        )
    ) == 1


@pytest.mark.asyncio
async def test_corrects_linked_unstarted_work_without_replacing_other_plan_membership(setup):
    db, cp, project, _, work, _, review, finding = setup

    async def invoke(**kwargs):
        proposal = _proposal(finding)
        proposal["work_items"][0]["target_work_item_id"] = work.work_item_id
        return json.dumps(proposal)

    draft = await execute_semantic_correction(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
        validate_constraints=_attest,
    )
    corrected = await db.projects.get_work_item(work.work_item_id)
    assert corrected is not None
    assert draft.work_item_ids == [work.work_item_id]
    assert corrected.title == "Handle empty search"
    assert corrected.test_requirements == ["Exercise empty search"]
    assert corrected.revision_history[-1]["source"] == "semantic_correction"
    assert corrected.revision_history[-1]["previous_title"] == work.title


@pytest.mark.asyncio
async def test_concurrent_correction_submission_does_not_duplicate_provider_call(setup):
    _, cp, project, _, _, _, review, finding = setup
    provider_started = asyncio.Event()
    release_provider = asyncio.Event()
    calls = 0

    async def invoke(**kwargs):
        nonlocal calls
        calls += 1
        provider_started.set()
        await release_provider.wait()
        return json.dumps(_proposal(finding))

    first_task = asyncio.create_task(
        execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    )
    await provider_started.wait()
    with pytest.raises(ProjectAIExecutionError, match="in progress"):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    release_provider.set()
    await first_task
    assert calls == 1


@pytest.mark.asyncio
async def test_interrupted_correction_attempts_persist_and_require_owner_confirmation(tmp_path):
    database_path = tmp_path / "corrections.sqlite3"
    async with DatabaseManager(database_path, seed_path=False) as db:
        project, _, _ = await db.projects.create_project(
            "Persistent correction", create_setup=False
        )
        plan = await db.projects.create_plan_bundle(
            project.project_id,
            ProjectPlanSnapshot(),
            releases=[],
            sprints=[],
            work_items=[],
        )
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        execution = SemanticCorrectionExecution(
            request_id="persistent-correction",
            project_id=project.project_id,
            source_plan_version_id=plan.plan_version_id,
            source_review_id=review.review_id,
            findings_digest="repeatable-findings",
            finding_ids=["finding-1"],
            attempt_budget=2,
        )
        execution, created = await db.projects.create_or_get_semantic_correction_execution(
            execution
        )
        assert created
        execution, claimed = await db.projects.claim_semantic_correction_execution(
            project.project_id, execution.correction_id
        )
        assert claimed
        await db.projects.record_semantic_correction_attempt(
            project.project_id, execution.correction_id, "synthetic", "model-a"
        )
        await db.projects.recover_interrupted_semantic_corrections()

    async with DatabaseManager(database_path, seed_path=False) as recovered_db:
        recovered = await recovered_db.projects.get_semantic_correction_execution(
            project.project_id, review.review_id
        )
        assert recovered is not None
        assert recovered.status == "INTERRUPTED"
        assert recovered.attempt_count == 1
        assert recovered.attempts[0]["provider_id"] == "synthetic"
        with pytest.raises(ValueError, match="Explicit Project Owner confirmation"):
            await recovered_db.projects.resume_interrupted_semantic_correction(
                project.project_id, recovered.correction_id, owner_confirmed=False
            )
        resumed = await recovered_db.projects.resume_interrupted_semantic_correction(
            project.project_id, recovered.correction_id, owner_confirmed=True
        )
        assert resumed.status == "PENDING"
        assert resumed.attempt_count == 1
        await recovered_db.projects.claim_semantic_correction_execution(
            project.project_id, resumed.correction_id
        )
        await recovered_db.projects.record_semantic_correction_attempt(
            project.project_id, resumed.correction_id, "synthetic", "model-b"
        )
        with pytest.raises(ValueError, match="attempt budget is exhausted"):
            await recovered_db.projects.record_semantic_correction_attempt(
                project.project_id, resumed.correction_id, "synthetic", "model-c"
            )


@pytest.mark.asyncio
async def test_failed_correction_retry_requires_owner_and_preserves_attempt_budget(setup):
    db, _, project, _, _, plan, review, _ = setup
    correction, _ = await db.projects.create_or_get_semantic_correction_execution(
        SemanticCorrectionExecution(
            request_id="failed-correction",
            project_id=project.project_id,
            source_plan_version_id=plan.plan_version_id,
            source_review_id=review.review_id,
            findings_digest="failed-findings",
            finding_ids=["finding-1"],
            attempt_budget=2,
        )
    )
    await db.projects.set_semantic_correction_status(
        project.project_id,
        correction.correction_id,
        status="FAILED",
        failure_reason="No eligible provider",
    )
    with pytest.raises(ValueError, match="Explicit Project Owner confirmation"):
        await db.projects.retry_failed_semantic_correction(
            project.project_id, correction.correction_id, owner_confirmed=False
        )
    retried = await db.projects.retry_failed_semantic_correction(
        project.project_id, correction.correction_id, owner_confirmed=True
    )
    assert retried.status == "PENDING"
    assert retried.attempt_count == 0


@pytest.mark.asyncio
async def test_identical_correction_findings_escalate_after_two_persisted_jobs(setup):
    db, _, project, _, _, plan, first_review, _ = setup
    reviews = [
        first_review,
        await db.projects.create_semantic_review(project.project_id, plan.plan_version_id),
        await db.projects.create_semantic_review(project.project_id, plan.plan_version_id),
    ]
    records = []
    for index, review in enumerate(reviews):
        record, _ = await db.projects.create_or_get_semantic_correction_execution(
            SemanticCorrectionExecution(
                request_id=f"repeat-{index}",
                project_id=project.project_id,
                source_plan_version_id=plan.plan_version_id,
                source_review_id=review.review_id,
                findings_digest="same-deficiency",
                finding_ids=["finding-1"],
                attempt_budget=2,
            )
        )
        records.append(record)

    assert [record.status for record in records] == ["PENDING", "PENDING", "ESCALATED"]
    assert "Identical corrective findings" in records[-1].failure_reason


@pytest.mark.asyncio
async def test_rejects_nonauthoritative_completed_review_before_invocation(setup):
    db, cp, project, requirement, work, plan, _, _ = setup
    review = await db.projects.create_semantic_review(
        project.project_id, plan.plan_version_id
    )
    await db.projects.start_semantic_review(project.project_id, review.review_id)
    finding = SemanticReviewFinding(
        project_id=project.project_id,
        review_id=review.review_id,
        requirement_ref=requirement.ref_code,
        work_item_ids=[work.work_item_id],
        category="gap",
        severity="HIGH",
        description="Missing test",
        corrective_action="Add test",
    )
    await db.projects.record_review_findings(
        project.project_id, review.review_id, [finding]
    )
    await db.projects.record_requirement_coverage(
        project.project_id,
        review.review_id,
        [
            RequirementCoverageRecord(
                project_id=project.project_id,
                review_id=review.review_id,
                plan_version_id=plan.plan_version_id,
                requirement_id=requirement.knowledge_id,
                requirement_revision=requirement.revision,
                work_item_ids=[work.work_item_id],
                reference_coverage="REFERENCED",
                semantic_coverage="INSUFFICIENT_COVERAGE",
            )
        ],
    )
    completed = await db.projects.complete_semantic_review(
        project.project_id, review.review_id, "CORRECTIONS_REQUIRED"
    )
    assert not completed.authoritative

    async def never(**kwargs):
        pytest.fail("nonauthoritative review must not reach a provider")

    with pytest.raises(ProjectAIExecutionError, match="authoritative"):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=never,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.parametrize(
    "column",
    ["missing", "project_id", "execution_id", "content_digest", "response_digest"],
)
@pytest.mark.asyncio
async def test_rejects_missing_or_mismatched_execution_receipt(setup, column):
    db, cp, project, _, _, _, review, _ = setup
    conn = await db._get_connection()
    if column == "project_id":
        await conn.execute("PRAGMA foreign_keys = OFF")
    if column == "missing":
        await conn.execute(
            "DELETE FROM semantic_review_executions WHERE review_id = ?",
            (review.review_id,),
        )
    else:
        await conn.execute(
            f"UPDATE semantic_review_executions SET {column} = ? WHERE review_id = ?",
            ("mismatched", review.review_id),
        )
    await conn.commit()
    if column == "project_id":
        await conn.execute("PRAGMA foreign_keys = ON")

    async def never(**kwargs):
        pytest.fail("invalid receipt must not reach a provider")

    with pytest.raises(ProjectAIExecutionError, match="receipt"):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=never,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.parametrize(
    "field",
    [
        "reviewer_assignment_id",
        "reviewer_execution_id",
        "reviewer_provider",
        "reviewer_model",
        "reviewer_provenance",
        "assessment_digest",
        "independence",
    ],
)
@pytest.mark.asyncio
async def test_rejects_mismatched_review_provenance(setup, field):
    db, cp, project, _, _, _, review, _ = setup
    value = (
        None
        if field == "reviewer_provenance"
        else ("UNVERIFIED" if field == "independence" else "mismatched")
    )
    altered = review.model_copy(update={field: value})
    conn = await db._get_connection()
    await db.projects._save_review(conn, altered)
    await conn.commit()

    async def never(**kwargs):
        pytest.fail("invalid provenance must not reach a provider")

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=never,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.parametrize("mutation", ["deleted", "response_digest"])
@pytest.mark.asyncio
async def test_rejects_review_without_matching_execution_audit(setup, mutation):
    db, cp, project, _, _, _, review, _ = setup
    conn = await db._get_connection()
    if mutation == "deleted":
        await conn.execute(
            "DELETE FROM governance_audit_log WHERE project_id = ? "
            "AND action = 'project_ai_execution' "
            "AND json_extract(data, '$.details.execution_id') = ?",
            (project.project_id, review.reviewer_execution_id),
        )
    else:
        await conn.execute(
            "UPDATE semantic_review_executions SET response_digest = ? WHERE review_id = ?",
            ("substituted", review.review_id),
        )
        await db.projects._save_review(
            conn, review.model_copy(update={"assessment_digest": "substituted"})
        )
    await conn.commit()

    async def never(**kwargs):
        pytest.fail("unverified execution must not reach a provider")

    with pytest.raises(ProjectAIExecutionError, match="execution audit"):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=never,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.parametrize("record", ["receipt", "audit"])
@pytest.mark.asyncio
async def test_rechecks_authoritative_execution_inside_final_transaction(setup, record):
    db, cp, project, _, _, plan, review, finding = setup

    async def invoke(**kwargs):
        return json.dumps(_proposal(finding))

    async def remove_execution_record(context, proposal):
        conn = await db._get_connection()
        if record == "receipt":
            await conn.execute(
                "DELETE FROM semantic_review_executions WHERE review_id = ?",
                (review.review_id,),
            )
        else:
            await conn.execute(
                "DELETE FROM governance_audit_log WHERE project_id = ? "
                "AND action = 'project_ai_execution' "
                "AND json_extract(data, '$.details.execution_id') = ?",
                (project.project_id, review.reviewer_execution_id),
            )
        await conn.commit()
        return await _attest(context, proposal)

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=remove_execution_record,
        )
    assert await db.projects.get_plan_version(plan.plan_version_id) == plan
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.asyncio
async def test_rejects_foreign_or_noncompleted_review_without_invocation(setup):
    db, cp, project, _, _, plan, _, _ = setup
    pending = await db.projects.create_semantic_review(
        project.project_id, plan.plan_version_id
    )
    other, _, _ = await db.projects.create_project("Other", create_setup=False)

    async def never(**kwargs):
        pytest.fail("provider must not be called")

    for pid, rid in [
        (project.project_id, pending.review_id),
        (other.project_id, pending.review_id),
    ]:
        with pytest.raises((ProjectAIExecutionError, ValueError)):
            await execute_semantic_correction(
                dynamic_control_plane=cp,
                invoke_provider=never,
                project_id=pid,
                review_id=rid,
                validate_constraints=_attest,
            )


@pytest.mark.asyncio
async def test_rejects_stale_review_and_blocking_decision(setup):
    db, cp, project, _, _, _, review, _ = setup
    await db.projects.create_decision(
        UserDecisionItem(
            project_id=project.project_id, title="Choose budget", category="expenditure"
        )
    )

    async def never(**kwargs):
        pytest.fail("provider must not be called")

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=never,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )


@pytest.mark.asyncio
async def test_duplicate_invalid_proposal_fails_fast_without_persistence(setup):
    db, cp, project, _, _, _, review, finding = setup
    calls = []

    async def invoke(**kwargs):
        calls.append(1)
        bad = _proposal(finding)
        bad["work_items"][0]["requirement_ref"] = "FOREIGN"
        return json.dumps(bad)

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
        )
    assert len(calls) == 2
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.asyncio
async def test_validator_rejects_financial_conflict_without_draft(setup):
    db, cp, project, _, _, _, review, finding = setup

    async def invoke(**kwargs):
        return json.dumps(_proposal(finding))

    async def reject(context, proposal):
        raise ValueError("Exceeds project financial constraints")

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=reject,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.asyncio
async def test_rejects_non_attestation_from_validator(setup):
    db, cp, project, _, _, _, review, finding = setup

    async def invoke(**kwargs):
        return json.dumps(_proposal(finding))

    async def reject(context, proposal):
        return True

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=reject,
            max_attempts=1,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.asyncio
async def test_invalid_proposal_can_be_repaired_once(setup):
    _, cp, project, _, _, _, review, finding = setup
    calls = []

    async def invoke(**kwargs):
        calls.append(1)
        proposal = _proposal(finding)
        if len(calls) == 1:
            proposal["work_items"][0]["finding_ids"] = ["foreign-finding"]
        return json.dumps(proposal)

    draft = await execute_semantic_correction(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
        validate_constraints=_attest,
    )
    assert len(calls) == 2
    assert draft.status == "draft"


@pytest.mark.asyncio
async def test_existing_work_is_not_accepted_as_progress(setup):
    db, cp, project, _, work, _, review, finding = setup

    async def invoke(**kwargs):
        proposal = _proposal(finding)
        proposal["work_items"][0].update(title=work.title, description=work.description)
        return json.dumps(proposal)

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
            max_attempts=1,
        )
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1


@pytest.mark.parametrize("max_attempts", [0, 3, True])
@pytest.mark.asyncio
async def test_attempt_budget_is_bounded(setup, max_attempts):
    _, cp, project, _, _, _, review, _ = setup
    with pytest.raises(ValueError, match="max_attempts"):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=None,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=_attest,
            max_attempts=max_attempts,
        )


@pytest.mark.asyncio
async def test_rechecks_evidence_after_execution_before_persistence(setup):
    db, cp, project, _, work, plan, review, finding = setup

    async def invoke(**kwargs):
        return json.dumps(_proposal(finding))

    async def mutate(context, proposal):
        await db.projects.upsert_work_item(
            work.model_copy(update={"description": "Changed"})
        )
        return await _attest(context, proposal)

    with pytest.raises((ProjectAIExecutionError, ValueError)):
        await execute_semantic_correction(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
            validate_constraints=mutate,
        )
    assert await db.projects.get_plan_version(plan.plan_version_id) == plan
    assert len(await db.projects.list_plan_versions(project.project_id)) == 1
