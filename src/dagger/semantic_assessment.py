"""Validation and outcome calculation for revision-bound requirements assessments.

This module does not execute reviewers or authorize review completion.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from dagger.project_schema import (
    ReviewOutcome,
    ReviewRevisionEvidence,
    SemanticCoverage,
)
from dagger.schema import StrictModel

DimensionResult = Literal[
    "SATISFIED", "DEFICIENT", "NOT_APPLICABLE", "REQUIRES_USER_DECISION"
]


class AssessmentDimensions(StrictModel):
    intent_coverage: DimensionResult
    implementation_sufficiency: DimensionResult
    acceptance_criteria_quality: DimensionResult
    verification_adequacy: DimensionResult
    dependency_completeness: DimensionResult
    edge_case_coverage: DimensionResult
    constraint_compatibility: DimensionResult
    contradiction_detection: DimensionResult
    requirement_specificity: DimensionResult
    scope_integrity: DimensionResult


class AssessmentFinding(StrictModel):
    category: str = Field(min_length=1, max_length=100)
    severity: Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
    description: str = Field(min_length=1, max_length=2000)
    rationale: str = Field(min_length=1, max_length=2000)
    corrective_action: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[str] = Field(min_length=1, max_length=30)
    blocking: bool
    requires_user_decision: bool


class RequirementAssessment(StrictModel):
    requirement_ref: str = Field(min_length=1, max_length=100)
    semantic_coverage: SemanticCoverage
    work_item_ids: list[str] = Field(max_length=100)
    evidence_refs: list[str] = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=2000)
    deficiencies: list[AssessmentFinding] = Field(max_length=50)
    recommended_action: str = Field(max_length=2000)
    severity: Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
    confidence: float = Field(ge=0, le=1)
    requires_user_decision: bool
    dimensions: AssessmentDimensions


class SemanticAssessmentResponse(StrictModel):
    review_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    plan_version_id: str = Field(min_length=1)
    content_digest: str = Field(min_length=1)
    assessments: list[RequirementAssessment] = Field(min_length=1, max_length=500)


def validate_assessment(
    response: SemanticAssessmentResponse, evidence: ReviewRevisionEvidence
) -> None:
    """Reject incomplete, foreign, or unsupported references against captured evidence."""
    if (
        response.review_id != evidence.review_id
        or response.project_id != evidence.project_id
        or response.plan_version_id != evidence.plan_version_id
        or response.content_digest != evidence.content_digest
    ):
        raise ValueError("Assessment does not match review evidence")
    content = evidence.content
    requirements = [item for item in content["requirements"] if item["mvp"]]
    requirement_by_alias = {
        alias: item
        for item in requirements
        for alias in (item["knowledge_id"], item["ref_code"])
    }
    if not requirements or len(requirement_by_alias) != 2 * len(requirements):
        raise ValueError("Review requires uniquely identified MVP requirements")
    actual_refs = [assessment.requirement_ref for assessment in response.assessments]
    if (
        any(ref not in requirement_by_alias for ref in actual_refs)
        or len(actual_refs) != len(requirements)
        or len({requirement_by_alias[ref]["knowledge_id"] for ref in actual_refs})
        != len(requirements)
    ):
        raise ValueError("Assessment must contain each MVP requirement exactly once")

    plan_items = {
        item["work_item_id"]: item
        for item in content["work_items"]
        if item["in_plan"]
        and item.get("project_id", evidence.project_id) == evidence.project_id
    }
    context_refs = {f"context:{item['knowledge_id']}" for item in content["context"]}
    decision_refs = {f"decision:{item['decision_id']}" for item in content["decisions"]}
    sprint_refs = {
        f"sprint:{item['sprint_id']}" for item in content["sprints"] if item["in_plan"]
    }
    shared_refs = (
        context_refs
        | decision_refs
        | sprint_refs
        | {f"plan:{evidence.plan_version_id}"}
    )
    for assessment in response.assessments:
        if assessment.semantic_coverage == "UNREVIEWED":
            raise ValueError("An unreviewed requirement is not a completed assessment")
        for field in (
            "intent_coverage",
            "implementation_sufficiency",
            "acceptance_criteria_quality",
            "verification_adequacy",
            "requirement_specificity",
        ):
            if getattr(assessment.dimensions, field) == "NOT_APPLICABLE":
                raise ValueError("A mandatory assessment dimension is not applicable")
        item_ids = assessment.work_item_ids
        if len(item_ids) != len(set(item_ids)) or not set(item_ids).issubset(
            plan_items
        ):
            raise ValueError(
                "Assessment references unknown or duplicate plan work items"
            )
        requirement = requirement_by_alias[assessment.requirement_ref]
        aliases = {requirement["knowledge_id"], requirement["ref_code"]}
        if any(
            not aliases.intersection(
                plan_items[item_id].get("related_requirements", [])
            )
            for item_id in item_ids
        ):
            raise ValueError("Assessment work item is not linked to the requirement")
        if assessment.semantic_coverage == "COVERED":
            supported = any(
                f"work_item:{item_id}" in assessment.evidence_refs
                and plan_items[item_id].get("item_type") != "user_decision"
                and plan_items[item_id].get("coverage_eligible", True)
                and any(
                    plan_items[item_id].get(key)
                    for key in (
                        "description",
                        "acceptance_criteria",
                        "definition_of_done",
                        "test_requirements",
                    )
                )
                for item_id in item_ids
            )
            if not supported:
                raise ValueError(
                    "Positive coverage requires supporting work-item evidence"
                )
        allowed_refs = (
            shared_refs
            | {f"requirement:{assessment.requirement_ref}"}
            | {f"work_item:{item_id}" for item_id in item_ids}
        )
        if (
            f"requirement:{assessment.requirement_ref}" not in assessment.evidence_refs
            or not set(assessment.evidence_refs).issubset(allowed_refs)
        ):
            raise ValueError("Assessment references nonexistent or unrelated evidence")
        for finding in assessment.deficiencies:
            if not set(finding.evidence_refs).issubset(allowed_refs):
                raise ValueError("Finding references nonexistent or unrelated evidence")


def calculate_assessment_outcome(
    response: SemanticAssessmentResponse,
    evidence: ReviewRevisionEvidence,
    *,
    independence_verified: bool,
    evidence_current: bool,
) -> ReviewOutcome:
    """Calculate a provisional outcome; this function grants no completion authority."""
    validate_assessment(response, evidence)
    if not independence_verified or not evidence_current:
        return "BLOCKED"
    findings = [
        finding
        for assessment in response.assessments
        for finding in assessment.deficiencies
    ]
    dimensions = [
        result
        for assessment in response.assessments
        for result in assessment.dimensions.model_dump().values()
    ]
    if (
        any(
            assessment.requires_user_decision
            or assessment.semantic_coverage in {"CONFLICTING", "REQUIRES_USER_DECISION"}
            for assessment in response.assessments
        )
        or "REQUIRES_USER_DECISION" in dimensions
        or any(finding.requires_user_decision for finding in findings)
    ):
        return "BLOCKED"
    if (
        any(
            assessment.semantic_coverage != "COVERED"
            for assessment in response.assessments
        )
        or any(
            assessment.severity in {"MEDIUM", "HIGH", "CRITICAL"}
            for assessment in response.assessments
        )
        or "DEFICIENT" in dimensions
        or any(
            finding.blocking or finding.severity in {"HIGH", "CRITICAL"}
            for finding in findings
        )
    ):
        return "CORRECTIONS_REQUIRED"
    return (
        "PASSED_WITH_OBSERVATIONS"
        if findings
        or any(assessment.severity == "LOW" for assessment in response.assessments)
        else "PASSED"
    )
