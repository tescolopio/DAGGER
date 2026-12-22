"""Synthetic, offline tests for the semantic assessment boundary."""

import copy

import pytest
from pydantic import ValidationError

from dagger.project_schema import ReviewRevisionEvidence
from dagger.semantic_assessment import (
    SemanticAssessmentResponse,
    calculate_assessment_outcome,
    validate_assessment,
)


@pytest.fixture
def evidence() -> ReviewRevisionEvidence:
    return ReviewRevisionEvidence(
        review_id="review-1",
        project_id="project-1",
        plan_version_id="plan-1",
        plan_revision=1,
        content_digest="digest-1",
        requirements_digest="requirements-digest",
        content={
            "requirements": [
                {"knowledge_id": "req-id-1", "ref_code": "REQ-1", "mvp": True},
                {"knowledge_id": "req-id-2", "ref_code": "REQ-2", "mvp": False},
            ],
            "work_items": [
                {
                    "work_item_id": "work-1",
                    "in_plan": True,
                    "related_requirements": ["REQ-1"],
                    "description": "Implement and test the requirement",
                },
                {
                    "work_item_id": "other-plan-work",
                    "in_plan": False,
                    "related_requirements": ["REQ-1"],
                    "description": "Other work",
                },
            ],
            "context": [{"knowledge_id": "constraint-1"}],
            "decisions": [],
            "sprints": [],
        },
    )


@pytest.fixture
def payload() -> dict:
    return {
        "review_id": "review-1",
        "project_id": "project-1",
        "plan_version_id": "plan-1",
        "content_digest": "digest-1",
        "assessments": [
            {
                "requirement_ref": "REQ-1",
                "semantic_coverage": "COVERED",
                "work_item_ids": ["work-1"],
                "evidence_refs": ["requirement:REQ-1", "work_item:work-1"],
                "rationale": "The proposed work and its test address the requirement.",
                "deficiencies": [],
                "recommended_action": "",
                "severity": "INFO",
                "confidence": 0.8,
                "requires_user_decision": False,
                "dimensions": {
                    "intent_coverage": "SATISFIED",
                    "implementation_sufficiency": "SATISFIED",
                    "acceptance_criteria_quality": "SATISFIED",
                    "verification_adequacy": "SATISFIED",
                    "dependency_completeness": "SATISFIED",
                    "edge_case_coverage": "SATISFIED",
                    "constraint_compatibility": "SATISFIED",
                    "contradiction_detection": "SATISFIED",
                    "requirement_specificity": "SATISFIED",
                    "scope_integrity": "SATISFIED",
                },
            }
        ],
    }


def _outcome(payload: dict, evidence: ReviewRevisionEvidence, **kwargs: bool) -> str:
    return calculate_assessment_outcome(
        SemanticAssessmentResponse.model_validate(payload),
        evidence,
        independence_verified=kwargs.get("independence_verified", True),
        evidence_current=kwargs.get("evidence_current", True),
    )


def test_complete_assessment_and_independence(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    assert _outcome(payload, evidence) == "PASSED"
    assert _outcome(payload, evidence, independence_verified=False) == "BLOCKED"
    assert _outcome(payload, evidence, evidence_current=False) == "BLOCKED"


def test_five_referenced_requirements_do_not_override_semantic_deficiencies(
    evidence: ReviewRevisionEvidence, payload: dict,
) -> None:
    classifications = ["COVERED", "INSUFFICIENT_COVERAGE", "PARTIAL_COVERAGE", "COVERED", "CONFLICTING"]
    content = copy.deepcopy(evidence.content)
    content["requirements"] = [
        {"knowledge_id": f"req-id-{i}", "ref_code": f"REQ-{i:03}", "mvp": True}
        for i in range(1, 6)
    ]
    content["work_items"] = [
        {
            "work_item_id": f"work-{i}", "in_plan": True,
            "related_requirements": [f"REQ-{i:03}"], "description": f"Planned work {i}",
        }
        for i in range(1, 6)
    ]
    evidence = evidence.model_copy(update={"content": content})
    template = payload["assessments"][0]
    payload["assessments"] = [
        {
            **copy.deepcopy(template),
            "requirement_ref": f"REQ-{i:03}",
            "work_item_ids": [f"work-{i}"],
            "evidence_refs": [f"requirement:REQ-{i:03}", f"work_item:work-{i}"],
            "semantic_coverage": classification,
        }
        for i, classification in enumerate(classifications, start=1)
    ]
    response = SemanticAssessmentResponse.model_validate(payload)
    validate_assessment(response, evidence)
    assert _outcome(payload, evidence) == "BLOCKED"
    payload["assessments"].pop()
    with pytest.raises(ValueError, match="requirement"):
        validate_assessment(SemanticAssessmentResponse.model_validate(payload), evidence)


@pytest.mark.parametrize(
    "classification",
    [
        "MISSING_COVERAGE",
        "INSUFFICIENT_COVERAGE",
        "PARTIAL_COVERAGE",
    ],
)
def test_material_coverage_gaps_require_corrections(
    evidence: ReviewRevisionEvidence, payload: dict, classification: str
) -> None:
    payload["assessments"][0]["semantic_coverage"] = classification
    assert _outcome(payload, evidence) == "CORRECTIONS_REQUIRED"


@pytest.mark.parametrize("classification", ["CONFLICTING", "REQUIRES_USER_DECISION"])
def test_conflicts_and_decisions_block(
    evidence: ReviewRevisionEvidence, payload: dict, classification: str
) -> None:
    payload["assessments"][0]["semantic_coverage"] = classification
    assert _outcome(payload, evidence) == "BLOCKED"


def test_findings_and_deficient_dimensions_drive_outcome(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    assessment = payload["assessments"][0]
    assessment["deficiencies"] = [
        {
            "category": "verification",
            "severity": "LOW",
            "description": "A minor observation",
            "rationale": "Evidence is limited",
            "corrective_action": "Improve the test",
            "evidence_refs": ["work_item:work-1"],
            "blocking": False,
            "requires_user_decision": False,
        }
    ]
    assert _outcome(payload, evidence) == "PASSED_WITH_OBSERVATIONS"
    assessment["deficiencies"][0]["severity"] = "HIGH"
    assert _outcome(payload, evidence) == "CORRECTIONS_REQUIRED"
    assessment["deficiencies"][0]["severity"] = "LOW"
    assessment["deficiencies"][0]["blocking"] = True
    assert _outcome(payload, evidence) == "CORRECTIONS_REQUIRED"
    assessment["deficiencies"][0]["requires_user_decision"] = True
    assert _outcome(payload, evidence) == "BLOCKED"
    assessment["deficiencies"] = []
    assessment["dimensions"]["verification_adequacy"] = "DEFICIENT"
    assert _outcome(payload, evidence) == "CORRECTIONS_REQUIRED"


@pytest.mark.parametrize("change", ["missing", "duplicate", "foreign", "unreviewed"])
def test_missing_duplicate_or_foreign_requirements_are_rejected(
    evidence: ReviewRevisionEvidence, payload: dict, change: str
) -> None:
    if change == "missing":
        payload["assessments"] = []
        with pytest.raises(ValidationError):
            SemanticAssessmentResponse.model_validate(payload)
        return
    if change == "duplicate":
        payload["assessments"].append(copy.deepcopy(payload["assessments"][0]))
    elif change == "foreign":
        payload["assessments"][0]["requirement_ref"] = "REQ-foreign"
    else:
        payload["assessments"][0]["semantic_coverage"] = "UNREVIEWED"
    with pytest.raises(ValueError):
        validate_assessment(
            SemanticAssessmentResponse.model_validate(payload), evidence
        )


@pytest.mark.parametrize("change", ["project", "digest", "plan", "work", "evidence"])
def test_unrelated_references_are_rejected(
    evidence: ReviewRevisionEvidence, payload: dict, change: str
) -> None:
    if change == "project":
        payload["project_id"] = "other-project"
    elif change == "digest":
        payload["content_digest"] = "other-revision"
    elif change == "plan":
        payload["plan_version_id"] = "other-plan"
    elif change == "work":
        payload["assessments"][0]["work_item_ids"] = ["other-plan-work"]
    else:
        payload["assessments"][0]["evidence_refs"] = ["work_item:invented"]
    with pytest.raises(ValueError):
        validate_assessment(
            SemanticAssessmentResponse.model_validate(payload), evidence
        )


def test_invalid_shape_and_unauthorized_fields_are_rejected(payload: dict) -> None:
    payload["approve_plan"] = True
    with pytest.raises(ValidationError):
        SemanticAssessmentResponse.model_validate(payload)


def test_missing_assessment_among_multiple_requirements_is_rejected(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    evidence.content["requirements"].append(
        {"knowledge_id": "req-id-3", "ref_code": "REQ-3", "mvp": True}
    )
    with pytest.raises(ValueError, match="exactly once"):
        validate_assessment(
            SemanticAssessmentResponse.model_validate(payload), evidence
        )


def test_mandatory_dimensions_must_be_assessed(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    payload["assessments"][0]["dimensions"]["verification_adequacy"] = "NOT_APPLICABLE"
    with pytest.raises(ValueError, match="mandatory assessment"):
        validate_assessment(
            SemanticAssessmentResponse.model_validate(payload), evidence
        )


def test_positive_coverage_requires_supporting_work(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    payload["assessments"][0].update(
        work_item_ids=[], evidence_refs=["requirement:REQ-1"]
    )
    with pytest.raises(ValueError, match="supporting"):
        _outcome(payload, evidence)
    payload["assessments"][0]["semantic_coverage"] = "MISSING_COVERAGE"
    assert _outcome(payload, evidence) == "CORRECTIONS_REQUIRED"


def test_assessment_critical_severity_cannot_pass(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    payload["assessments"][0]["severity"] = "CRITICAL"
    assert _outcome(payload, evidence) == "CORRECTIONS_REQUIRED"


@pytest.mark.parametrize(
    "severity, outcome",
    [
        ("LOW", "PASSED_WITH_OBSERVATIONS"),
        ("MEDIUM", "CORRECTIONS_REQUIRED"),
    ],
)
def test_assessment_severity_contributes_to_outcome(
    evidence: ReviewRevisionEvidence, payload: dict, severity: str, outcome: str
) -> None:
    payload["assessments"][0]["severity"] = severity
    assert _outcome(payload, evidence) == outcome


def test_work_must_be_linked_to_assessed_requirement(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    evidence.content["work_items"][0]["related_requirements"] = ["REQ-2"]
    with pytest.raises(ValueError, match="linked"):
        _outcome(payload, evidence)
    evidence.content["work_items"][0]["related_requirements"] = ["req-id-1"]
    assert _outcome(payload, evidence) == "PASSED"


def test_stable_requirement_id_and_project_membership(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    assessment = payload["assessments"][0]
    assessment["requirement_ref"] = "req-id-1"
    assessment["evidence_refs"][0] = "requirement:req-id-1"
    assert _outcome(payload, evidence) == "PASSED"
    evidence.content["work_items"][0]["project_id"] = "another-project"
    with pytest.raises(ValueError, match="unknown"):
        _outcome(payload, evidence)


def test_positive_coverage_requires_specific_work_item_reference(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    payload["assessments"][0]["evidence_refs"] = ["requirement:REQ-1", "plan:plan-1"]
    with pytest.raises(ValueError, match="supporting"):
        _outcome(payload, evidence)


def test_empty_work_item_does_not_establish_positive_coverage(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    evidence.content["work_items"][0]["description"] = ""
    with pytest.raises(ValueError, match="supporting"):
        _outcome(payload, evidence)


def test_unresolved_user_decision_is_not_supporting_work(
    evidence: ReviewRevisionEvidence, payload: dict
) -> None:
    evidence.content["work_items"][0]["item_type"] = "user_decision"
    with pytest.raises(ValueError, match="supporting"):
        _outcome(payload, evidence)
