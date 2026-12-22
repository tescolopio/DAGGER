"""Internal, provisional execution of an independent requirements review."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel

from dagger.dynamic.assignment_engine import same_model_identifier
from dagger.dynamic.models import AssignmentDecision
from dagger.project_ai import (
    ProjectAIExecutionError,
    ProjectAIProviderResult,
    ProjectAIResponseValidationError,
    execute_project_ai,
)
from dagger.project_schema import ProjectAIGenerationProvenance, ReviewOutcome
from dagger.project_review import _digest
from dagger.schema import StrictModel
from dagger.semantic_assessment import (
    SemanticAssessmentResponse,
    calculate_assessment_outcome,
    validate_assessment,
)


class ProvisionalReviewExecution(StrictModel):
    review_id: str
    project_id: str
    plan_version_id: str
    plan_version: int
    content_digest: str
    provenance: ProjectAIGenerationProvenance
    independence: Literal["DIFFERENT_PROVIDER", "DIFFERENT_MODEL"]
    assessments: SemanticAssessmentResponse
    outcome: ReviewOutcome
    status: Literal["SUCCEEDED"] = "SUCCEEDED"
    usage_confidence: Literal["observed", "estimated", "unknown"]


async def _verify_execution(
    db: Any,
    project_id: str,
    provenance: ProjectAIGenerationProvenance,
    *,
    operation: Literal["planning", "semantic_review"],
    review_id: str | None = None,
    content_digest: str | None = None,
    response_digest: str | None = None,
) -> AssignmentDecision:
    if (
        provenance.mode != "AI_DRIVEN"
        or provenance.source != "provider_model"
        or provenance.operation != operation
        or not all(
            (
                provenance.assignment_id,
                provenance.execution_id,
                provenance.provider_id,
                provenance.model,
            )
        )
        or not any(
            attempt.status == "succeeded"
            and attempt.provider_id == provenance.provider_id
            and attempt.model == provenance.model
            for attempt in provenance.attempts
        )
    ):
        raise ProjectAIExecutionError(f"Missing or incomplete {operation} provenance")
    conn = await db._get_connection()
    async with conn.execute(
        "SELECT data FROM assignment_decisions WHERE run_id = ?", (provenance.execution_id,)
    ) as cursor:
        assignments = [AssignmentDecision.model_validate_json(row[0]) for row in await cursor.fetchall()]
    assignment = next(
        (item for item in assignments if item.decision_id == provenance.assignment_id),
        None,
    )
    roles = {"project_manager", "planner"} if operation == "planning" else {"reviewer"}
    if (
        assignment is None
        or assignment.role not in roles
        or assignment.selected_provider != provenance.provider_id
        or assignment.selected_model != provenance.model
        or assignment.run_id != provenance.execution_id
        or assignment.task_id != f"{operation}:{provenance.execution_id}"
    ):
        raise ProjectAIExecutionError(f"Unverified {operation} assignment")
    async with conn.execute(
        "SELECT 1 FROM governance_audit_log WHERE project_id = ? AND action = 'assignment_decision' "
        "AND json_extract(data, '$.provider_id') = ? AND json_extract(data, '$.allowed') = 1 "
        "AND json_extract(data, '$.actor') = 'dynamic_assignment_engine' "
        "AND json_extract(data, '$.details.decision_id') = ? "
        "AND json_extract(data, '$.details.model_id') = ? LIMIT 1",
        (
            project_id,
            provenance.provider_id,
            provenance.assignment_id,
            provenance.model,
        ),
    ) as cursor:
        assignment_audit = await cursor.fetchone()
    execution_query = (
        "SELECT 1 FROM governance_audit_log WHERE project_id = ? AND action = 'project_ai_execution' "
        "AND json_extract(data, '$.provider_id') = ? AND json_extract(data, '$.allowed') = 1 "
        "AND json_extract(data, '$.actor') = 'dagger_project_ai' "
        "AND json_extract(data, '$.details.assignment_id') = ? "
        "AND json_extract(data, '$.details.execution_id') = ? "
        "AND json_extract(data, '$.details.operation') = ? "
        "AND json_extract(data, '$.details.model') = ? "
    )
    params = (
        project_id, provenance.provider_id, provenance.assignment_id,
        provenance.execution_id, operation, provenance.model,
    )
    if operation == "semantic_review":
        if not all((review_id, content_digest, response_digest)):
            raise ProjectAIExecutionError("Review execution is not bound to a response")
        execution_query += (
            "AND json_extract(data, '$.details.review_id') = ? "
            "AND json_extract(data, '$.details.content_digest') = ? "
            "AND json_extract(data, '$.details.response_digest') = ? "
        )
        params += (review_id, content_digest, response_digest)
    async with conn.execute(execution_query + "LIMIT 1", params) as cursor:
        execution_audit = await cursor.fetchone()
    if assignment_audit is None or execution_audit is None:
        raise ProjectAIExecutionError(f"Unverified {operation} execution audit")
    return assignment


async def execute_semantic_review(
    *,
    dynamic_control_plane: Any,
    invoke_provider: Callable[..., Awaitable[str | ProjectAIProviderResult]],
    project_id: str,
    review_id: str,
) -> ProvisionalReviewExecution:
    """Run a fresh read-only review; no findings or passing outcomes are persisted."""
    if dynamic_control_plane is None:
        raise ProjectAIExecutionError("Dynamic Control Plane is unavailable")
    db = dynamic_control_plane.db
    review = await db.projects.get_semantic_review(project_id, review_id)
    if review.status not in {"PENDING", "IN_PROGRESS"}:
        raise ProjectAIExecutionError("Review is not available for execution")
    if not await db.projects.evaluate_review_freshness(project_id, review_id):
        raise ProjectAIExecutionError("Review evidence is stale or invalid")
    evidence = await db.projects.get_current_review_evidence(project_id, review_id)
    plan = await db.projects.get_plan_version(review.plan_version_id)
    if (
        plan is None
        or plan.project_id != project_id
        or plan.generation_provenance is None
    ):
        raise ProjectAIExecutionError("Missing planner provenance")
    planner = plan.generation_provenance
    await _verify_execution(db, project_id, planner, operation="planning")

    content = deepcopy(evidence.content)
    content["work_items"] = [item for item in content["work_items"] if item["in_plan"]]
    content["sprints"] = [item for item in content["sprints"] if item["in_plan"]]
    context = {
        "review_id": review_id,
        "project_id": project_id,
        "plan_version_id": review.plan_version_id,
        "content_digest": review.content_digest,
        "review_evidence": content,
        "evidence_reference_format": (
            "Use requirement:<reference>, work_item:<work_item_id>, context:<knowledge_id>, "
            "decision:<decision_id>, sprint:<sprint_id>, or plan:<plan_version_id>. "
            "COVERED requires a linked work item and its work_item evidence reference."
        ),
    }

    async def require_eligible_work(response: SemanticAssessmentResponse) -> None:
        for assessment in response.assessments:
            if assessment.semantic_coverage != "COVERED":
                continue
            for item_id in assessment.work_item_ids:
                item = await db.projects.get_work_item(item_id)
                if (
                    item is None
                    or item.project_id != project_id
                    or item.status == "Cancelled"
                ):
                    raise ValueError(
                        "Positive coverage references unavailable or cancelled work"
                    )

    async def validate(response: BaseModel) -> None:
        if not isinstance(response, SemanticAssessmentResponse):
            raise ProjectAIResponseValidationError("assessments", "invalid_response")
        try:
            validate_assessment(response, evidence)
            await require_eligible_work(response)
        except ValueError as exc:
            raise ProjectAIResponseValidationError(
                "assessments", "semantic_validation_failed"
            ) from exc

    execution = await execute_project_ai(
        dynamic_control_plane=dynamic_control_plane,
        invoke_provider=invoke_provider,
        project_id=project_id,
        operation="semantic_review",
        role="reviewer",
        structured_context=context,
        response_schema=SemanticAssessmentResponse,
        validate_response=validate,
        permitted_tools=[],
        assignment_constraints={
            "independent_of_provider": planner.provider_id,
            "independent_of_model": planner.model,
            "planner_execution_id": planner.execution_id,
        },
    )
    provenance = execution.provenance
    if not isinstance(execution.response, SemanticAssessmentResponse):
        raise ProjectAIExecutionError("Invalid semantic review response")
    await _verify_execution(
        db, project_id, provenance, operation="semantic_review", review_id=review_id,
        content_digest=review.content_digest,
        response_digest=_digest(execution.response.model_dump(mode="json")),
    )
    if (
        provenance.execution_id == planner.execution_id
        or provenance.model is None
        or planner.model is None
        or same_model_identifier(provenance.model, planner.model)
    ):
        raise ProjectAIExecutionError("Reviewer execution is not independent")
    try:
        conn = await db._get_connection()
        async with db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                current_review = await db.projects._get_review(
                    conn, project_id, review_id
                )
                current_plan = await db.projects.get_plan_version(
                    review.plan_version_id
                )
                if (
                    current_review.status not in {"PENDING", "IN_PROGRESS"}
                    or current_review.content_digest != review.content_digest
                    or current_plan is None
                    or current_plan.project_id != project_id
                    or current_plan.generation_provenance != planner
                ):
                    raise ValueError("Review or planner provenance changed")
                await db.projects._require_fresh_review(conn, current_review)
                await require_eligible_work(execution.response)
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
    except ValueError as exc:
        raise ProjectAIExecutionError(
            "Review evidence changed during execution"
        ) from exc
    independence = (
        "DIFFERENT_PROVIDER"
        if provenance.provider_id != planner.provider_id
        else "DIFFERENT_MODEL"
    )
    return ProvisionalReviewExecution(
        review_id=review_id,
        project_id=project_id,
        plan_version_id=review.plan_version_id,
        plan_version=plan.version_number,
        content_digest=review.content_digest,
        provenance=provenance,
        independence=independence,
        assessments=execution.response,
        outcome=calculate_assessment_outcome(
            execution.response,
            evidence,
            independence_verified=True,
            evidence_current=True,
        ),
        usage_confidence=provenance.usage_confidence,
    )
