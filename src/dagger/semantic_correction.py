"""Draft-only, revision-bound corrective planning.

The caller must supply an independent, trusted semantic/financial validator.
Only authoritative reviews bound to recorded execution evidence are accepted.
"""

from __future__ import annotations

import asyncio
import re
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, Field

from dagger.dynamic.assignment_engine import same_model_identifier
from dagger.dynamic.models import ProjectProviderPolicy
from dagger.project_ai import (
    ProjectAIExecution,
    ProjectAIExecutionError,
    ProjectAIProviderResult,
    ProjectAIResponseValidationError,
    execute_project_ai,
)
from dagger.project_review import _digest
from dagger.project_schema import (
    PlanVersion,
    ProjectAIGenerationProvenance,
    SemanticCorrectionExecution,
    WorkItem,
)
from dagger.project_security import redact_payload
from dagger.schema import StrictModel
from dagger.semantic_reviewer import _verify_execution


class CorrectiveWork(StrictModel):
    finding_ids: list[str] = Field(min_length=1, max_length=30)
    requirement_ref: str = Field(min_length=1, max_length=100)
    target_work_item_id: str | None = None
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=4000)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=20)
    definition_of_done: list[str] = Field(min_length=1, max_length=20)
    test_requirements: list[str] = Field(min_length=1, max_length=20)


class CorrectiveProposal(StrictModel):
    work_items: list[CorrectiveWork] = Field(min_length=1, max_length=30)


class CorrectionValidation(StrictModel):
    """Attestation by a trusted validator, never by the generating model."""

    requirements_compatible: Literal[True]
    decisions_compatible: Literal[True]
    financial_constraints_compatible: Literal[True]
    findings_addressed: Literal[True]


Validator = Callable[
    [dict[str, Any], CorrectiveProposal], Awaitable[CorrectionValidation]
]


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


async def _authoritative_receipt(
    db: Any, review: Any, plan: PlanVersion
) -> dict[str, str]:
    provenance = review.reviewer_provenance
    planner = plan.generation_provenance
    if (
        not review.authoritative
        or review.completed_at is None
        or not review.assessment_digest
        or provenance is None
        or planner is None
        or review.reviewer_assignment_id != provenance.assignment_id
        or review.reviewer_execution_id != provenance.execution_id
        or review.reviewer_provider != provenance.provider_id
        or review.reviewer_model != provenance.model
        or not provenance.model
        or not planner.model
        or not planner.execution_id
        or planner.execution_id == provenance.execution_id
        or same_model_identifier(planner.model, provenance.model)
    ):
        raise ProjectAIExecutionError(
            "Review is not authoritative or has invalid provenance"
        )
    expected_independence = (
        "DIFFERENT_PROVIDER"
        if planner.provider_id != provenance.provider_id
        else "DIFFERENT_MODEL"
    )
    if review.independence != expected_independence:
        raise ProjectAIExecutionError("Authoritative review independence is invalid")
    conn = await db._get_connection()
    async with conn.execute(
        "SELECT execution_id, content_digest, response_digest FROM semantic_review_executions "
        "WHERE project_id = ? AND review_id = ?",
        (review.project_id, review.review_id),
    ) as cursor:
        receipt = await cursor.fetchone()
    if receipt is None or tuple(receipt) != (
        provenance.execution_id,
        review.content_digest,
        review.assessment_digest,
    ):
        raise ProjectAIExecutionError(
            "Authoritative review execution receipt is missing or mismatched"
        )
    await _verify_execution(db, review.project_id, planner, operation="planning")
    await _verify_execution(
        db,
        review.project_id,
        provenance,
        operation="semantic_review",
        review_id=review.review_id,
        content_digest=review.content_digest,
        response_digest=review.assessment_digest,
    )
    return {
        "execution_id": receipt[0],
        "content_digest": receipt[1],
        "response_digest": receipt[2],
    }


async def _context(db: Any, project_id: str, review_id: str) -> dict[str, Any]:
    store = db.projects
    review = await store.get_semantic_review(project_id, review_id)
    if review.status != "COMPLETED" or review.outcome != "CORRECTIONS_REQUIRED":
        raise ProjectAIExecutionError(
            "A completed corrections-required review is required"
        )
    evidence = await store.get_current_review_evidence(project_id, review_id)
    if not await store._valid_stored_evidence(review):
        raise ProjectAIExecutionError("Review evidence is invalid")
    plan = await store.get_plan_version(review.plan_version_id)
    project = await store.get_project(project_id)
    if (
        plan is None
        or project is None
        or plan.project_id != project_id
        or plan.work_item_ids is None
        or plan.sprint_ids is None
        or len(set(plan.work_item_ids)) != len(plan.work_item_ids)
        or len(set(plan.sprint_ids)) != len(plan.sprint_ids)
    ):
        raise ProjectAIExecutionError("Plan membership is unavailable or invalid")
    receipt = await _authoritative_receipt(db, review, plan)
    findings = await store.list_review_findings(project_id, review_id)
    findings = [item for item in findings if item.resolution_status == "OPEN"]
    requirements = {item["ref_code"]: item for item in evidence.content["requirements"]}
    if len(requirements) != len(evidence.content["requirements"]):
        raise ProjectAIExecutionError("Requirement references are ambiguous")
    requirements_by_id = {item["knowledge_id"]: item for item in requirements.values()}
    if len(requirements_by_id) != len(requirements):
        raise ProjectAIExecutionError("Requirement identifiers are ambiguous")
    plan_items = {
        item["work_item_id"]: item
        for item in evidence.content["work_items"]
        if item["in_plan"]
    }
    if not findings or any(
        finding.project_id != project_id
        or finding.review_id != review_id
        or finding.requirement_ref not in requirements
        or not finding.corrective_action.strip()
        or not set(finding.work_item_ids).issubset(plan_items)
        or any(
            not {
                finding.requirement_ref,
                requirements[finding.requirement_ref]["knowledge_id"],
            }.intersection(plan_items[item_id]["related_requirements"])
            for item_id in finding.work_item_ids
        )
        for finding in findings
    ):
        raise ProjectAIExecutionError(
            "Review lacks actionable, project-scoped findings"
        )
    coverage = await store.get_requirement_coverage_matrix(project_id, review_id)
    if (
        len(coverage) != len(requirements)
        or {item.requirement_id for item in coverage}
        != {item["knowledge_id"] for item in requirements.values()}
        or any(
            item.project_id != project_id
            or item.review_id != review_id
            or item.plan_version_id != plan.plan_version_id
            or item.semantic_coverage == "UNREVIEWED"
            or item.requirement_id not in requirements_by_id
            or item.requirement_revision
            != requirements_by_id[item.requirement_id]["revision"]
            or any(
                item_id not in plan_items
                or not {
                    item.requirement_id,
                    requirements_by_id[item.requirement_id]["ref_code"],
                }.intersection(plan_items[item_id]["related_requirements"])
                for item_id in item.work_item_ids
            )
            for item in coverage
        )
    ):
        raise ProjectAIExecutionError("Review coverage is incomplete or invalid")
    decisions = await store.list_decisions(project_id)
    if any(item.status == "pending" and item.blocking for item in decisions):
        raise ProjectAIExecutionError("A blocking user decision is pending")
    current_work_items = await store.list_work_items(project_id)
    work_item_statuses = {
        item.work_item_id: item.status for item in current_work_items
    }
    if not set(plan.work_item_ids).issubset(work_item_statuses):
        raise ProjectAIExecutionError("Plan work-item status is unavailable")
    conn = await db._get_connection()
    async with conn.execute(
        "SELECT data FROM project_provider_policies WHERE project_id = ?",
        (project_id,),
    ) as cursor:
        row = await cursor.fetchone()
    policy = ProjectProviderPolicy.model_validate_json(row[0]) if row else None
    context = {
        "review": review.model_dump(mode="json"),
        "review_execution_receipt": receipt,
        "review_id": review_id,
        "content_digest": review.content_digest,
        "evidence": evidence.model_dump(mode="json"),
        "findings": [item.model_dump(mode="json") for item in findings],
        "coverage": [item.model_dump(mode="json") for item in coverage],
        "project": project.model_dump(mode="json"),
        "decisions": [item.model_dump(mode="json") for item in decisions],
        "work_item_statuses": work_item_statuses,
        "provider_policy": policy.model_dump(mode="json") if policy else None,
        "plan": plan.model_dump(mode="json"),
    }
    _, sensitive = redact_payload(context)
    if sensitive:
        raise ProjectAIExecutionError("Correction context contains sensitive material")
    return context


def _validate_proposal(context: dict[str, Any], proposal: CorrectiveProposal) -> None:
    if redact_payload(proposal.model_dump(mode="json"))[1]:
        raise ValueError("Corrective work contains sensitive material")
    findings = {item["finding_id"]: item for item in context["findings"]}
    addressed: set[str] = set()
    signatures: set[tuple[str, str]] = set()
    targets: set[str] = set()
    plan_items = {
        item["work_item_id"]: item
        for item in context["evidence"]["content"]["work_items"]
        if item["in_plan"]
    }
    existing = {
        (_normalized(item["title"]), _normalized(item["description"]))
        for item in plan_items.values()
    }
    for item in proposal.work_items:
        signature = (_normalized(item.title), _normalized(item.description))
        if not all(
            value.strip()
            for value in [
                item.title,
                item.description,
                *item.acceptance_criteria,
                *item.definition_of_done,
                *item.test_requirements,
            ]
        ):
            raise ValueError("Empty corrective work")
        if len(set(item.finding_ids)) != len(item.finding_ids) or any(
            finding_id not in findings
            or findings[finding_id]["requirement_ref"] != item.requirement_ref
            for finding_id in item.finding_ids
        ):
            raise ValueError("Corrective work references unrelated findings")
        if item.target_work_item_id:
            target = plan_items.get(item.target_work_item_id)
            if (
                target is None
                or context["work_item_statuses"].get(item.target_work_item_id)
                not in {"Backlog", "Ready"}
                or item.target_work_item_id in targets
            ):
                raise ValueError(
                    "Only an unstarted in-plan work item can be corrected"
                )
            target_findings = {
                finding_id
                for finding_id in item.finding_ids
                if item.target_work_item_id
                in findings[finding_id].get("work_item_ids", [])
            }
            if target_findings != set(item.finding_ids):
                raise ValueError("Correction target is not linked to every finding")
            if (
                signature
                == (
                    _normalized(target["title"]),
                    _normalized(target["description"]),
                )
                and item.acceptance_criteria == target.get("acceptance_criteria", [])
                and item.definition_of_done == target.get("definition_of_done", [])
                and item.test_requirements == target.get("test_requirements", [])
            ):
                raise ValueError("Corrective work makes no progress")
            targets.add(item.target_work_item_id)
        elif signature in existing or signature in signatures:
            raise ValueError("Duplicate or no-progress corrective work")
        signatures.add(signature)
        addressed.update(item.finding_ids)
    if addressed != set(findings):
        raise ValueError("Corrective work must address every open finding")


async def validate_trusted_constraints(
    context: dict[str, Any], proposal: CorrectiveProposal
) -> CorrectionValidation:
    """Validate server-owned project and approval invariants for an additive draft."""
    project = context.get("project")
    plan = context.get("plan")
    evidence = context.get("evidence")
    if (
        not isinstance(project, dict)
        or not isinstance(plan, dict)
        or not isinstance(evidence, dict)
        or project.get("project_id") != context.get("review", {}).get("project_id")
        or plan.get("project_id") != project.get("project_id")
        or plan.get("plan_version_id") != context.get("review", {}).get("plan_version_id")
        or evidence.get("project_id") != project.get("project_id")
        or evidence.get("plan_version_id") != plan.get("plan_version_id")
        or evidence.get("content_digest") != context.get("content_digest")
    ):
        raise ValueError("Correction evidence is not bound to the current project and plan")
    requirements = {
        item["ref_code"]: item
        for item in evidence.get("content", {}).get("requirements", [])
    }
    findings = {
        item["finding_id"]: item for item in context.get("findings", [])
    }
    if not requirements or not findings:
        raise ValueError("Approved requirements and open findings are required")
    for item in proposal.work_items:
        requirement = requirements.get(item.requirement_ref)
        if requirement is None or requirement.get("kind") not in {"requirement", "nfr"}:
            raise ValueError("Corrective work must remain within an approved requirement")
        if not item.finding_ids or any(
            finding_id not in findings
            or findings[finding_id].get("requirement_ref") != item.requirement_ref
            for finding_id in item.finding_ids
        ):
            raise ValueError("Corrective work must address findings for its approved requirement")
    if any(
        decision.get("status") == "pending" and decision.get("blocking")
        for decision in context.get("decisions", [])
    ):
        raise ValueError("A blocking user decision requires human resolution")
    # This schema is additive-only: financial limits, providers, requirements,
    # decisions, project scope, and approval state are not writable proposal fields.
    return CorrectionValidation(
        requirements_compatible=True,
        decisions_compatible=True,
        financial_constraints_compatible=True,
        findings_addressed=True,
    )


async def execute_semantic_correction(
    *,
    dynamic_control_plane: Any,
    invoke_provider: Callable[..., Awaitable[str | ProjectAIProviderResult]],
    project_id: str,
    review_id: str,
    request_id: str | None = None,
    resume_uncertain: bool = False,
    retry_failed: bool = False,
    validate_constraints: Validator = validate_trusted_constraints,
    max_attempts: int = 2,
) -> PlanVersion:
    """Generate an additive draft, with at most two single-attempt invocations.

    ``validate_constraints`` must be an independent trusted validator of the
    complete proposal against the supplied approved evidence, decisions, and
    financial context. Its attestation does not approve the resulting plan.
    """
    if dynamic_control_plane is None or not callable(validate_constraints):
        raise ProjectAIExecutionError(
            "Control plane and trusted validator are required"
        )
    if type(max_attempts) is not int or not 1 <= max_attempts <= 2:
        raise ValueError("max_attempts must be between 1 and 2")
    db = dynamic_control_plane.db
    store = db.projects
    existing_correction = await store.get_semantic_correction_execution(
        project_id, review_id
    )
    if existing_correction is not None:
        if existing_correction.status == "COMPLETED":
            if not existing_correction.resulting_draft_version_id:
                raise ProjectAIExecutionError(
                    "Completed correction is missing its draft reference"
                )
            completed_plan = await store.get_plan_version(
                existing_correction.resulting_draft_version_id
            )
            if completed_plan is None or completed_plan.project_id != project_id:
                raise ProjectAIExecutionError("Completed corrective draft is unavailable")
            return completed_plan
        if existing_correction.status == "INTERRUPTED" and resume_uncertain:
            await store.resume_interrupted_semantic_correction(
                project_id,
                existing_correction.correction_id,
                owner_confirmed=True,
            )
        elif existing_correction.status == "FAILED" and retry_failed:
            await store.retry_failed_semantic_correction(
                project_id,
                existing_correction.correction_id,
                owner_confirmed=True,
            )
        elif existing_correction.status in {
            "IN_PROGRESS", "INTERRUPTED", "FAILED", "ESCALATED"
        }:
            detail = existing_correction.failure_reason or (
                "Correction is already in progress"
                if existing_correction.status == "IN_PROGRESS"
                else f"Correction requires Project Owner action ({existing_correction.status.lower()})"
            )
            raise ProjectAIExecutionError(detail)
    if not await store.evaluate_review_freshness(project_id, review_id):
        raise ProjectAIExecutionError("Review evidence is stale")
    context = await _context(db, project_id, review_id)
    fingerprint = _digest(context)
    findings_digest = _digest(
        sorted(
            (
                finding["requirement_ref"],
                finding["category"],
                finding["severity"],
                _normalized(finding["description"]),
                _normalized(finding["corrective_action"]),
            )
            for finding in context["findings"]
        )
    )
    correction_request_id = request_id or review_id
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", correction_request_id):
        raise ValueError("Invalid corrective planning request ID")
    correction, _ = await store.create_or_get_semantic_correction_execution(
        SemanticCorrectionExecution(
            request_id=correction_request_id,
            project_id=project_id,
            source_plan_version_id=context["plan"]["plan_version_id"],
            source_review_id=review_id,
            findings_digest=findings_digest,
            finding_ids=sorted(item["finding_id"] for item in context["findings"]),
            attempt_budget=max_attempts,
        )
    )
    if correction.status == "COMPLETED":
        if not correction.resulting_draft_version_id:
            raise ProjectAIExecutionError("Completed correction is missing its draft reference")
        completed_plan = await store.get_plan_version(correction.resulting_draft_version_id)
        if completed_plan is None or completed_plan.project_id != project_id:
            raise ProjectAIExecutionError("Completed corrective draft is unavailable")
        return completed_plan
    if correction.status in {"IN_PROGRESS", "INTERRUPTED", "FAILED", "ESCALATED"}:
        detail = correction.failure_reason or (
            "Correction is already in progress"
            if correction.status == "IN_PROGRESS"
            else f"Correction requires Project Owner action ({correction.status.lower()})"
        )
        raise ProjectAIExecutionError(detail)

    if correction.status == "PENDING":
        correction, claimed = await store.claim_semantic_correction_execution(
            project_id, correction.correction_id
        )
        if correction is None or not claimed:
            raise ProjectAIExecutionError("Correction is already being processed")
    elif correction.status != "RECOVERABLE" or correction.recovery_payload is None:
        raise ProjectAIExecutionError("Correction recovery state is unavailable")

    seen: set[str] = set()
    feedback = ""
    execution: ProjectAIExecution | None = None

    if correction.status == "RECOVERABLE":
        saved = correction.recovery_payload or {}
        try:
            execution = ProjectAIExecution(
                response=CorrectiveProposal.model_validate(saved["proposal"]),
                provenance=ProjectAIGenerationProvenance.model_validate(
                    saved["provenance"]
                ),
            )
        except (KeyError, ValueError) as exc:
            await store.set_semantic_correction_status(
                project_id,
                correction.correction_id,
                status="ESCALATED",
                failure_reason="Saved correction checkpoint is invalid",
            )
            raise ProjectAIExecutionError(
                "Saved correction checkpoint is invalid"
            ) from exc

    async def invoke_tracked(**kwargs: Any) -> str | ProjectAIProviderResult:
        await store.record_semantic_correction_attempt(
            project_id,
            correction.correction_id,
            str(kwargs["provider_id"]),
            str(kwargs["model"]),
        )
        try:
            result = await invoke_provider(**kwargs)
        except Exception as exc:
            await store.finish_semantic_correction_attempt(
                project_id,
                correction.correction_id,
                succeeded=False,
                failure_reason=type(exc).__name__,
            )
            raise
        await store.finish_semantic_correction_attempt(
            project_id, correction.correction_id, succeeded=True
        )
        return result

    remaining_attempts = correction.attempt_budget - correction.attempt_count
    failed_providers: list[str] = []
    for _ in range(remaining_attempts if execution is None else 0):
        validation_error = ""

        async def validate(response: BaseModel) -> None:
            nonlocal validation_error
            if not isinstance(response, CorrectiveProposal):
                raise ProjectAIResponseValidationError("work_items", "invalid_response")
            signature = _digest(response.model_dump(mode="json"))
            if signature in seen:
                validation_error = "duplicate proposal"
            else:
                seen.add(signature)
                try:
                    _validate_proposal(context, response)
                    attestation = await asyncio.wait_for(
                        validate_constraints(
                            deepcopy(context), response.model_copy(deep=True)
                        ),
                        timeout=30,
                    )
                    if not isinstance(attestation, CorrectionValidation):
                        raise ValueError("Trusted constraint attestation is missing")
                    CorrectionValidation.model_validate(attestation.model_dump())
                except ValueError as exc:
                    validation_error = str(exc)
            if validation_error:
                raise ProjectAIResponseValidationError(
                    "work_items", "correction_rejected"
                )

        try:
            execution = await execute_project_ai(
                dynamic_control_plane=dynamic_control_plane,
                invoke_provider=invoke_tracked,
                project_id=project_id,
                operation="planning",
                role="project_manager",
                structured_context={
                    **context,
                    "instruction": (
                        "Propose a minimal correction for every open finding. You may revise only an "
                        "unstarted Backlog or Ready work item directly linked to the finding; otherwise "
                        "add unscheduled work. Preserve all unaffected and completed work, requirements, "
                        "decisions and financial constraints. Do not propose spending or approval."
                    ),
                    "previous_validation_failure": feedback,
                },
                response_schema=CorrectiveProposal,
                validate_response=validate,
                permitted_tools=[],
                assignment_constraints={
                    "max_attempts": 1,
                    "excluded_providers": failed_providers,
                },
            )
            break
        except ProjectAIExecutionError as exc:
            if validation_error and validation_error != "duplicate proposal":
                feedback = "The previous proposal failed correction validation."
                continue
            latest_correction = await store.get_semantic_correction_execution(
                project_id, review_id
            )
            latest_attempt = (
                exc.provenance.attempts[-1]
                if exc.provenance and exc.provenance.attempts
                else None
            )
            if latest_attempt is not None and latest_attempt.error_category == "timeout":
                await store.set_semantic_correction_status(
                    project_id,
                    correction.correction_id,
                    status="INTERRUPTED",
                    failure_reason=(
                        "Provider timed out; completion is uncertain and requires "
                        "explicit Project Owner confirmation before retry."
                    ),
                )
                raise
            if (
                latest_attempt is not None
                and latest_correction is not None
                and latest_correction.attempt_count < latest_correction.attempt_budget
            ):
                failed_providers.append(latest_attempt.provider_id)
                continue
            attempts_exhausted = bool(
                latest_correction
                and latest_correction.attempt_count
                >= latest_correction.attempt_budget
            )
            await store.set_semantic_correction_status(
                project_id,
                correction.correction_id,
                status="ESCALATED" if attempts_exhausted else "FAILED",
                failure_reason=(
                    "Duplicate or invalid corrective proposal"
                    if validation_error == "duplicate proposal"
                    else str(exc)
                ),
            )
            raise
    if execution is None:
        latest_correction = await store.get_semantic_correction_execution(
            project_id, review_id
        )
        attempts_exhausted = bool(
            latest_correction
            and latest_correction.attempt_count >= latest_correction.attempt_budget
        )
        await store.set_semantic_correction_status(
            project_id,
            correction.correction_id,
            status="ESCALATED" if attempts_exhausted else "FAILED",
            failure_reason="Corrective planning exhausted its persistent attempt budget",
        )
        raise ProjectAIExecutionError(
            "Corrective planning exhausted its attempt budget"
        )
    if not isinstance(execution.response, CorrectiveProposal):
        raise ProjectAIExecutionError("Invalid corrective proposal")
    await _verify_execution(db, project_id, execution.provenance, operation="planning")
    recovery_payload = {
        "proposal": execution.response.model_dump(mode="json"),
        "provenance": execution.provenance.model_dump(mode="json"),
    }
    safe_recovery_payload, sensitive = redact_payload(recovery_payload)
    if sensitive or not isinstance(safe_recovery_payload, dict):
        await store.set_semantic_correction_status(
            project_id,
            correction.correction_id,
            status="ESCALATED",
            failure_reason="Validated correction checkpoint contains sensitive material",
        )
        raise ProjectAIExecutionError(
            "Validated correction checkpoint contains sensitive material"
        )
    await store.save_semantic_correction_checkpoint(
        project_id, correction.correction_id, safe_recovery_payload
    )

    # One transaction guards freshness and inserts only new work. Existing
    # create_plan_bundle cannot retain old membership or guard its input revision.
    conn = await db._get_connection()
    async with db._lock:
        await conn.execute("BEGIN IMMEDIATE")
        try:
            async with conn.execute(
                "SELECT data FROM semantic_correction_executions "
                "WHERE project_id = ? AND correction_id = ?",
                (project_id, correction.correction_id),
            ) as cursor:
                correction_row = await cursor.fetchone()
            if correction_row is None:
                raise ProjectAIExecutionError("Correction execution record is unavailable")
            current_correction = SemanticCorrectionExecution.model_validate_json(
                correction_row[0]
            )
            if current_correction.status == "COMPLETED":
                if not current_correction.resulting_draft_version_id:
                    raise ProjectAIExecutionError(
                        "Completed correction is missing its draft reference"
                    )
                completed_plan = await store.get_plan_version(
                    current_correction.resulting_draft_version_id
                )
                if completed_plan is None:
                    raise ProjectAIExecutionError(
                        "Completed corrective draft is unavailable"
                    )
                await conn.commit()
                return completed_plan
            if current_correction.status != "RECOVERABLE":
                raise ProjectAIExecutionError("Correction is not ready to be persisted")
            current = await _context(db, project_id, review_id)
            review = await store._get_review(conn, project_id, review_id)
            await store._require_fresh_review(conn, review)
            if _digest(current) != fingerprint:
                raise ProjectAIExecutionError(
                    "Correction inputs changed during execution"
                )
            old_plan = PlanVersion.model_validate(current["plan"])
            existing_items = await store.list_work_items(project_id)
            existing_by_id = {item.work_item_id: item for item in existing_items}
            refs = {item.ref_code for item in existing_items}
            new_items = []
            updated_items = []
            for item in execution.response.work_items:
                if item.target_work_item_id:
                    target = existing_by_id.get(item.target_work_item_id)
                    if target is None or target.status not in {"Backlog", "Ready"}:
                        raise ProjectAIExecutionError(
                            "Correction target is no longer an unstarted work item"
                        )
                    updated_items.append(
                        target.model_copy(
                            update={
                                "title": item.title,
                                "description": item.description,
                                "acceptance_criteria": list(item.acceptance_criteria),
                                "definition_of_done": list(item.definition_of_done),
                                "test_requirements": list(item.test_requirements),
                                "revision_history": [
                                    *target.revision_history,
                                    {
                                        "source": "semantic_correction",
                                        "review_id": review_id,
                                        "content_digest": review.content_digest,
                                        "finding_ids": list(item.finding_ids),
                                        "previous_title": target.title,
                                        "previous_description": target.description,
                                    },
                                ],
                                "updated_at": datetime.now(timezone.utc),
                            }
                        )
                    )
                    continue
                work = WorkItem(
                    project_id=project_id,
                    ref_code=f"CORR-{execution.provenance.execution_id}-{len(new_items) + 1}",
                    title=item.title,
                    description=item.description,
                    related_requirements=[item.requirement_ref],
                    acceptance_criteria=item.acceptance_criteria,
                    definition_of_done=item.definition_of_done,
                    test_requirements=item.test_requirements,
                    revision_history=[
                        {
                            "source": "semantic_correction",
                            "review_id": review_id,
                            "content_digest": review.content_digest,
                            "finding_ids": list(item.finding_ids),
                        }
                    ],
                )
                if work.ref_code in refs:
                    raise ProjectAIExecutionError(
                        "Corrective work reference already exists"
                    )
                refs.add(work.ref_code)
                new_items.append(work)
            plans = await store.list_plan_versions(project_id)
            draft = PlanVersion(
                project_id=project_id,
                version_number=max((p.version_number for p in plans), default=0) + 1,
                snapshot=old_plan.snapshot.model_copy(deep=True),
                work_item_ids=[
                    *old_plan.work_item_ids,
                    *(w.work_item_id for w in new_items),
                ],
                sprint_ids=list(old_plan.sprint_ids),
                generation_provenance=execution.provenance,
            )
            await conn.execute(
                "INSERT INTO project_plan_versions (plan_version_id, project_id, version_number, status, created_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    draft.plan_version_id,
                    project_id,
                    draft.version_number,
                    draft.status,
                    draft.created_at.isoformat(),
                    draft.model_dump_json(),
                ),
            )
            for work in new_items:
                await conn.execute(
                    "INSERT INTO project_work_items (work_item_id, project_id, ref_code, item_type, sprint_id, status, updated_at, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        work.work_item_id,
                        project_id,
                        work.ref_code,
                        work.item_type,
                        work.sprint_id,
                        work.status,
                        work.updated_at.isoformat(),
                        work.model_dump_json(),
                    ),
                )
            for work in updated_items:
                cursor = await conn.execute(
                    "UPDATE project_work_items SET item_type = ?, sprint_id = ?, "
                    "status = ?, updated_at = ?, data = ? "
                    "WHERE work_item_id = ? AND project_id = ?",
                    (
                        work.item_type,
                        work.sprint_id,
                        work.status,
                        work.updated_at.isoformat(),
                        work.model_dump_json(),
                        work.work_item_id,
                        project_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ProjectAIExecutionError(
                        "Corrected work item disappeared before persistence"
                    )
            await store._invalidate_stale_reviews(
                conn, project_id, "create_corrective_plan"
            )
            review_content = await store._review_evidence(
                conn, project_id, draft.plan_version_id
            )
            re_review = await store._create_semantic_review(
                conn, project_id, draft.plan_version_id, review_content
            )
            request_key = "correction:" + _digest(
                {"source_review_id": review_id, "plan_version_id": draft.plan_version_id}
            )
            await conn.execute(
                "INSERT INTO semantic_review_requests "
                "(project_id, plan_version_id, request_key, review_id) VALUES (?, ?, ?, ?)",
                (project_id, draft.plan_version_id, request_key, re_review.review_id),
            )
            completed_correction = current_correction.model_copy(
                update={
                    "status": "COMPLETED",
                    "resulting_draft_version_id": draft.plan_version_id,
                    "resulting_re_review_id": re_review.review_id,
                    "failure_reason": None,
                    "updated_at": datetime.now(timezone.utc),
                    "last_checkpoint": "draft_and_re_review_committed",
                    "last_checkpoint_at": datetime.now(timezone.utc),
                }
            )
            await conn.execute(
                "UPDATE semantic_correction_executions "
                "SET status = ?, updated_at = ?, data = ? "
                "WHERE project_id = ? AND correction_id = ? AND status = 'RECOVERABLE'",
                (
                    completed_correction.status,
                    completed_correction.updated_at.isoformat(),
                    completed_correction.model_dump_json(),
                    project_id,
                    correction.correction_id,
                ),
            )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return draft
