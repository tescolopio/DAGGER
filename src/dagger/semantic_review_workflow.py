"""Internal lease-bound, atomic semantic review execution and persistence."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from uuid import uuid4

from dagger.dynamic.assignment_engine import qualified_reviewer_profile, same_model_identifier
from dagger.dynamic.models import ModelCapabilityProfile
from dagger.project_ai import ProjectAIExecutionError, ProjectAIProviderResult
from dagger.project_review import _digest
from dagger.project_schema import RequirementCoverageRecord, SemanticReviewFinding
from dagger.project_security import redact_payload
from dagger.semantic_assessment import calculate_assessment_outcome, validate_assessment
from dagger.semantic_reviewer import ProvisionalReviewExecution, _verify_execution, execute_semantic_review

logger = logging.getLogger(__name__)


async def _lease_owned(conn: Any, lease: Any) -> bool:
    async with conn.execute(
        "SELECT owner_id, fence_token, expires_at FROM authoritative_leases WHERE lease_key = ?",
        (lease.lease_key,),
    ) as cursor:
        row = await cursor.fetchone()
    return bool(
        row and row[0] == lease.owner_id and row[1] == lease.fence_token
        and datetime.fromisoformat(row[2].replace("Z", "+00:00")) > datetime.now(timezone.utc)
    )


async def _commit_review(db: Any, lease: Any, result: ProvisionalReviewExecution) -> Any:
    """Commit only a fresh response bound to a successful recorded execution."""
    project_id, review_id = result.project_id, result.review_id
    response_digest = _digest(result.assessments.model_dump(mode="json"))
    conn = await db._get_connection()
    async with db._lock:
        await conn.execute("BEGIN IMMEDIATE")
        try:
            if not await _lease_owned(conn, lease):
                raise ProjectAIExecutionError("Review execution ownership expired or changed")
            review = await db.projects._get_review(conn, project_id, review_id)
            if lease.lease_key != f"semantic-review:{project_id}:{review.plan_version_id}":
                raise ProjectAIExecutionError("Review execution ownership is scoped to another plan")
            if review.status != "IN_PROGRESS" or review.plan_version_id != result.plan_version_id:
                raise ProjectAIExecutionError("Review is no longer available for completion")
            async with conn.execute(
                "SELECT 1 FROM semantic_review_findings WHERE review_id = ? "
                "UNION ALL SELECT 1 FROM semantic_review_coverage WHERE review_id = ? LIMIT 1",
                (review_id, review_id),
            ) as cursor:
                if await cursor.fetchone() is not None:
                    raise ProjectAIExecutionError("Review already contains untrusted partial records")
            if review.content_digest != result.content_digest:
                raise ProjectAIExecutionError("Review content digest changed")
            await db.projects._require_fresh_review(conn, review)
            evidence = await db.projects.get_current_review_evidence(project_id, review_id)
            validate_assessment(result.assessments, evidence)
            current_plan = await db.projects.get_plan_version(review.plan_version_id)
            if current_plan is None or current_plan.project_id != project_id or current_plan.generation_provenance is None:
                raise ProjectAIExecutionError("Planner provenance is unavailable")
            project = await db.projects.get_project(project_id)
            if project is None:
                raise ProjectAIExecutionError("Review project is unavailable")
            planner = current_plan.generation_provenance
            await _verify_execution(db, project_id, planner, operation="planning")
            await _verify_execution(
                db, project_id, result.provenance, operation="semantic_review",
                review_id=review_id, content_digest=review.content_digest,
                response_digest=response_digest,
            )
            if (
                not planner.model or not result.provenance.model
                or planner.execution_id == result.provenance.execution_id
                or same_model_identifier(planner.model, result.provenance.model)
            ):
                raise ProjectAIExecutionError("Reviewer execution is not independent")
            async with conn.execute(
                "SELECT data FROM model_capability_profiles WHERE provider_id = ? ORDER BY profile_key",
                (result.provenance.provider_id,),
            ) as cursor:
                reviewer_profiles = [
                    ModelCapabilityProfile.model_validate_json(row[0])
                    for row in await cursor.fetchall()
                ]
            reviewer_profile = next(
                (item for item in reviewer_profiles if item.model_id == result.provenance.model), None
            )
            if not qualified_reviewer_profile(reviewer_profile):
                raise ProjectAIExecutionError("Reviewer competence is not verified")
            independence = (
                "DIFFERENT_PROVIDER" if planner.provider_id != result.provenance.provider_id
                else "DIFFERENT_MODEL"
            )
            if result.independence != independence:
                raise ProjectAIExecutionError("Reviewer independence does not match provenance")
            async with conn.execute(
                "SELECT 1 FROM semantic_reviews WHERE project_id = ? AND plan_version_id = ? "
                "AND (created_at > ? OR (created_at = ? AND review_id > ?)) LIMIT 1",
                (project_id, review.plan_version_id, review.created_at.isoformat(),
                 review.created_at.isoformat(), review.review_id),
            ) as cursor:
                if await cursor.fetchone() is not None:
                    raise ProjectAIExecutionError("A newer review supersedes this execution")

            requirements = evidence.content["requirements"]
            req_by_alias = {
                alias: req for req in requirements
                for alias in (req["knowledge_id"], req["ref_code"])
            }
            plan_items = {item["work_item_id"]: item for item in evidence.content["work_items"] if item["in_plan"]}
            assessments = {req_by_alias[a.requirement_ref]["knowledge_id"]: a for a in result.assessments.assessments}
            for assessment in result.assessments.assessments:
                if assessment.semantic_coverage == "COVERED":
                    for item_id in assessment.work_item_ids:
                        item = await db.projects.get_work_item(item_id)
                        if item is None or item.project_id != project_id or item.status == "Cancelled":
                            raise ProjectAIExecutionError("Supporting work is no longer eligible")
                for finding in assessment.deficiencies:
                    record = SemanticReviewFinding(
                        review_id=review_id, project_id=project_id,
                        requirement_ref=req_by_alias[assessment.requirement_ref]["ref_code"],
                        work_item_ids=assessment.work_item_ids, category=finding.category,
                        severity=finding.severity, description=finding.description,
                        rationale=finding.rationale, corrective_action=finding.corrective_action,
                        blocking=finding.blocking, requires_user_decision=finding.requires_user_decision,
                        evidence_refs=finding.evidence_refs,
                    )
                    clean, _ = redact_payload(record.model_dump(mode="json"))
                    safe = SemanticReviewFinding.model_validate(clean)
                    await conn.execute(
                        "INSERT INTO semantic_review_findings (finding_id, review_id, project_id, data) VALUES (?, ?, ?, ?)",
                        (safe.finding_id, review_id, project_id, safe.model_dump_json()),
                    )
                if assessment.semantic_coverage != "COVERED" and not assessment.deficiencies:
                    record = SemanticReviewFinding(
                        review_id=review_id, project_id=project_id,
                        requirement_ref=req_by_alias[assessment.requirement_ref]["ref_code"],
                        work_item_ids=assessment.work_item_ids, category="semantic_coverage",
                        severity=assessment.severity,
                        description=f"Requirement classified as {assessment.semantic_coverage}",
                        rationale=assessment.rationale, corrective_action=assessment.recommended_action,
                        blocking=True, requires_user_decision=assessment.requires_user_decision,
                        evidence_refs=assessment.evidence_refs,
                    )
                    clean, _ = redact_payload(record.model_dump(mode="json"))
                    safe = SemanticReviewFinding.model_validate(clean)
                    await conn.execute(
                        "INSERT INTO semantic_review_findings (finding_id, review_id, project_id, data) VALUES (?, ?, ?, ?)",
                        (safe.finding_id, review_id, project_id, safe.model_dump_json()),
                    )
            for req in requirements:
                assessment = assessments.get(req["knowledge_id"])
                aliases = {req["knowledge_id"], req["ref_code"]}
                linked = [
                    item for item in plan_items.values()
                    if aliases.intersection(item["related_requirements"])
                ]
                chosen = [plan_items[item_id] for item_id in assessment.work_item_ids] if assessment else []
                record = RequirementCoverageRecord(
                    project_id=project_id, requirement_id=req["knowledge_id"],
                    requirement_revision=req["revision"], review_id=review_id,
                    plan_version_id=review.plan_version_id,
                    work_item_ids=assessment.work_item_ids if assessment else [],
                    acceptance_criteria=req["acceptance_criteria"],
                    verification_activities=[activity for item in chosen for activity in item["test_requirements"]],
                    reference_coverage="REFERENCED" if linked else "MISSING",
                    semantic_coverage=assessment.semantic_coverage if assessment else "UNREVIEWED",
                    evidence_refs=assessment.evidence_refs if assessment else [],
                    assessment_rationale=assessment.rationale if assessment else "",
                    assessment_severity=assessment.severity if assessment else None,
                    confidence=assessment.confidence if assessment else None,
                    requires_user_decision=assessment.requires_user_decision if assessment else False,
                    assessment_dimensions=assessment.dimensions.model_dump() if assessment else {},
                )
                clean, _ = redact_payload(record.model_dump(mode="json"))
                safe = RequirementCoverageRecord.model_validate(clean)
                await conn.execute(
                    "INSERT INTO semantic_review_coverage (review_id, project_id, requirement_id, data) VALUES (?, ?, ?, ?)",
                    (review_id, project_id, safe.requirement_id, safe.model_dump_json()),
                )
            outcome = calculate_assessment_outcome(
                result.assessments, evidence, independence_verified=True, evidence_current=True,
            )
            await conn.execute(
                "INSERT INTO semantic_review_executions "
                "(review_id, project_id, execution_id, content_digest, response_digest, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (review_id, project_id, result.provenance.execution_id, review.content_digest,
                 response_digest, datetime.now(timezone.utc).isoformat()),
            )
            # PERSONAL_LOCAL IR-2 uses reported provenance and a separate execution; canonical
            # identity and OS isolation remain explicitly unverified.
            completed = review.model_copy(update={
                "status": "COMPLETED", "outcome": outcome, "authoritative": True,
                "reviewer_assignment_id": result.provenance.assignment_id,
                "reviewer_provider": result.provenance.provider_id,
                "reviewer_model": result.provenance.model,
                "reviewer_execution_id": result.provenance.execution_id,
                "reviewer_provenance": result.provenance,
                "assessment_digest": response_digest,
                "independence": independence, "completed_at": datetime.now(timezone.utc),
                "achieved_assurance": (
                    "IR-2" if project.deployment_profile == "PERSONAL_LOCAL" else "IR-0"
                ),
                "reviewer_canonical_model_id": result.provenance.canonical_model_id,
                "reviewer_model_family": result.provenance.model_family,
                "reviewer_model_identity_confidence": result.provenance.model_identity_confidence,
                "provider_isolation_status": "unverified",
            })
            await db.projects._save_review(conn, completed)
            await db.projects._review_audit(conn, project_id, "SEMANTIC_REVIEW_COMPLETED", {
                "review_id": review_id, "outcome": outcome, "authoritative": True,
                "execution_id": result.provenance.execution_id, "response_digest": response_digest,
            })
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return completed


async def execute_authoritative_review(
    *, dynamic_control_plane: Any, invoke_provider: Callable[..., Awaitable[str | ProjectAIProviderResult]],
    project_id: str, review_id: str,
) -> Any:
    """Claim a review, invoke the existing reviewer, and atomically commit its result."""
    if dynamic_control_plane is None:
        raise ProjectAIExecutionError("Dynamic Control Plane is unavailable")
    db = dynamic_control_plane.db
    review = await db.projects.get_semantic_review(project_id, review_id)
    lease = await db.acquire_authoritative_lease(
        f"semantic-review:{project_id}:{review.plan_version_id}", str(uuid4()), ttl_seconds=420,
        metadata={"project_id": project_id, "review_id": review_id},
    )
    if lease is None:
        raise ProjectAIExecutionError("Another review execution is already active for this plan")
    try:
        review = await db.projects.get_semantic_review(project_id, review_id)
        if review.status == "PENDING":
            await db.projects.start_semantic_review(project_id, review_id)
        elif review.status != "IN_PROGRESS":
            raise ProjectAIExecutionError("Review is not available for execution")
        result = await execute_semantic_review(
            dynamic_control_plane=dynamic_control_plane, invoke_provider=invoke_provider,
            project_id=project_id, review_id=review_id,
        )
        return await _commit_review(db, lease, result)
    except Exception:
        conn = await db._get_connection()
        async with db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                current = await db.projects._get_review(conn, project_id, review_id)
                if await _lease_owned(conn, lease) and current.status == "IN_PROGRESS":
                    failed = current.model_copy(update={"status": "FAILED"})
                    await db.projects._save_review(conn, failed)
                    await db.projects._review_audit(conn, project_id, "SEMANTIC_REVIEW_FAILED", {
                        "review_id": review_id, "reason": "review execution or validation failed",
                    })
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        raise
    finally:
        if not await db.release_authoritative_lease(lease.lease_key, lease.owner_id, lease.fence_token):
            logger.warning("Semantic review execution lease was not held at release for review %s", review_id)
