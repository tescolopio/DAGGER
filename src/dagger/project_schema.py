"""Strict Pydantic v2 schemas for DAGGER Project Discovery, Backlog, Sprints, and Lifecycle Management."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from .schema import StrictModel, _id, _now

SetupMode = Literal[
    "guided_discovery",
    "import_existing",
    "import_requirements",
    "quick_setup",
    "manual_planning",
]

ProjectAIMode = Literal["AI_DRIVEN", "ASSISTED_TEMPLATE", "MANUAL"]
ReviewerAssuranceLevel = Literal["IR-0", "IR-1", "IR-2", "IR-3", "IR-4", "IR-5"]
DeploymentProfile = Literal["PERSONAL_LOCAL", "HIGH_ASSURANCE"]

ProjectLifecycleStatus = Literal[
    "Created",
    "Discovery",
    "Awaiting User Input",
    "Requirements Review",
    "Architecture Review",
    "Backlog Generation",
    "Sprint Planning",
    "Awaiting Project Approval",
    "Approved",
    "Completed",
    "Paused",
    "Cancelled",
]

ExperienceLevel = Literal["beginner", "intermediate", "expert"]
DataConfidence = Literal["verified", "estimated", "unknown", "unavailable"]
SchedulingStrategy = Literal[
    "milestone_based",
    "time_based",
    "resource_capacity_based",
    "continuous_delivery",
    "manual_progression",
]

DiscoveryQuestionType = Literal[
    "free_text",
    "single_select",
    "multi_select",
    "yes_no",
    "numeric",
    "ranked",
    "file_attachment",
]

DiscoveryAnswerDisposition = Literal[
    "answered",
    "recommended_accepted",
    "delegated",
    "deferred",
    "unknown",
    "revisited",
]

DiscoveryImportance = Literal["blocking", "important", "optional", "deferred"]

KnowledgeItemKind = Literal[
    "charter",
    "objective",
    "stakeholder",
    "persona",
    "requirement",
    "nfr",
    "constraint",
    "assumption",
    "decision",
    "open_question",
    "risk",
    "architecture_decision",
    "artifact",
    "scope_boundary",
    "release_objective",
    "acceptance_criterion",
]

KnowledgeProvenance = Literal[
    "user_explicit",
    "ai_recommendation",
    "user_approved_recommendation",
    "working_assumption",
    "technical_constraint",
    "deferred",
    "rejected",
]

WorkItemType = Literal[
    "project_setup",
    "release",
    "epic",
    "user_story",
    "task",
    "subtask",
    "research",
    "architecture_decision",
    "technical_task",
    "bug",
    "change_request",
    "security_review",
    "quality_assurance",
    "documentation",
    "deployment",
    "user_decision",
    "maintenance",
    "technical_debt",
]

SprintStatus = Literal[
    "Draft",
    "Planned",
    "Ready",
    "Active",
    "Paused",
    "Review",
    "Completed",
    "Cancelled",
]


def _parse_dt(value: Any) -> Any:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value


class ProjectRecord(StrictModel):
    project_id: str = Field(default_factory=_id, min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    workspace_path: str = ""
    setup_mode: SetupMode = "guided_discovery"
    ai_mode: ProjectAIMode = "AI_DRIVEN"
    deployment_profile: DeploymentProfile = "HIGH_ASSURANCE"
    lifecycle_status: ProjectLifecycleStatus = "Created"
    experience_level: ExperienceLevel = "intermediate"
    scheduling_strategy: SchedulingStrategy = "milestone_based"
    active_plan_version_id: str | None = None
    published_plan_version_id: str | None = None
    development_authorized: bool = False
    authorized_at: datetime | None = None
    required_reviewer_independence: ReviewerAssuranceLevel = "IR-2"
    assurance_policy_revision: int = Field(default=1, ge=1)
    assurance_policy_updated_by: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("authorized_at", "created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ProjectSetupSession(StrictModel):
    session_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    setup_task_id: str = Field(default="RF-001", min_length=1)
    kanban_task_id: str | None = None
    setup_mode: SetupMode = "guided_discovery"
    lifecycle_status: ProjectLifecycleStatus = "Discovery"
    experience_level: ExperienceLevel = "intermediate"
    development_authorized: bool = False
    active: bool = True
    reopened_count: int = Field(default=0, ge=0)
    owner_role: str = "Project Manager"
    priority: str = "Critical"
    current_turn_index: int = Field(default=0, ge=0)
    repo_imported: bool = False
    repo_summary: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class DiscoveryQuestion(StrictModel):
    question_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    turn_index: int = Field(default=1, ge=1)
    prompt: str = Field(min_length=1)
    question_type: DiscoveryQuestionType = "free_text"
    importance: DiscoveryImportance = "important"
    dimension: str = "functional_requirements"
    options: list[str] = Field(default_factory=list)
    recommended_answer: str | None = None
    why_it_matters: str = ""
    disposition: DiscoveryAnswerDisposition | None = None
    answer_value: Any = None
    answer_notes: str = ""
    delegated_to: str | None = None
    invalidated_by: str | None = None
    invalidation_reason: str | None = None
    answered_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)

    @field_validator("answered_at", "created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ProjectAIValidationError(StrictModel):
    path: str
    category: str
    requirement_refs: list[str] = Field(default_factory=list)


class ProjectAIAttempt(StrictModel):
    provider_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    status: Literal["succeeded", "failed"]
    reason: str = ""
    latency_ms: int = Field(default=0, ge=0)
    generation_method: Literal["native_json_schema", "native_json_object", "prompt_json", "unknown"] = "unknown"
    error_category: Literal["provider_http_5xx", "provider_failure", "timeout", "local_invocation", "subscription_auth_unavailable"] | None = None
    finish_reason: Literal["stop", "length", "content_filter", "tool_calls", "unknown"] | None = None
    response_length: int | None = Field(default=None, ge=0)
    validation_errors: list[ProjectAIValidationError] = Field(default_factory=list)


class ProjectAIGenerationProvenance(StrictModel):
    mode: ProjectAIMode
    operation: Literal["discovery", "planning", "semantic_review"]
    source: Literal["provider_model", "deterministic_template", "manual"]
    execution_id: str | None = None
    provider_id: str | None = None
    model: str | None = None
    canonical_model_id: str | None = None
    model_family: str | None = None
    model_identity_confidence: Literal["unknown", "estimated", "verified"] = "unknown"
    execution_session_id: str | None = None
    assignment_id: str | None = None
    attempts: list[ProjectAIAttempt] = Field(default_factory=list)
    estimated_input_tokens: int | None = Field(default=None, ge=0)
    estimated_output_tokens: int | None = Field(default=None, ge=0)
    usage_confidence: Literal["observed", "estimated", "unknown"] = "unknown"
    started_at: datetime = Field(default_factory=_now)
    completed_at: datetime = Field(default_factory=_now)

    @field_validator("started_at", "completed_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class DiscoveryTurn(StrictModel):
    turn_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    turn_index: int = Field(default=1, ge=1)
    user_message: str = ""
    assistant_summary: str = ""
    questions: list[DiscoveryQuestion] = Field(default_factory=list)
    extracted_knowledge_ids: list[str] = Field(default_factory=list)
    readiness_score: int = Field(default=0, ge=0, le=100)
    provider_id: str | None = None
    model: str | None = None
    generation_provenance: ProjectAIGenerationProvenance | None = None
    created_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class DiscoveryAnswerInput(StrictModel):
    question_id: str = Field(min_length=1)
    disposition: DiscoveryAnswerDisposition = "answered"
    answer_value: Any = None
    answer_notes: str = ""
    delegated_to: str | None = None


class DiscoveryInvalidation(StrictModel):
    invalidation_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    trigger_question_id: str = Field(min_length=1)
    affected_question_ids: list[str] = Field(default_factory=list)
    affected_knowledge_ids: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class KnowledgeItem(StrictModel):
    knowledge_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    ref_code: str = Field(min_length=1)
    kind: KnowledgeItemKind
    title: str = Field(min_length=1)
    description: str = ""
    provenance: KnowledgeProvenance = "user_explicit"
    confidence: DataConfidence = "verified"
    validation_status: Literal["draft", "approved", "needs_review", "rejected"] = "draft"
    mvp: bool = True
    acceptance_criteria: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    related_decisions: list[str] = Field(default_factory=list)
    related_work_items: list[str] = Field(default_factory=list)
    contradicts: list[str] = Field(default_factory=list)
    source_question_id: str | None = None
    revision: int = Field(default=1, ge=1)
    revision_history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ReadinessDimension(StrictModel):
    dimension: str = Field(min_length=1)
    score: int = Field(default=0, ge=0, le=100)
    weight: float = Field(default=0.1, ge=0.0, le=1.0)
    status: Literal["complete", "partial", "missing", "blocked"] = "missing"
    notes: str = ""


class ReadinessAssessment(StrictModel):
    project_id: str = Field(min_length=1)
    score: int = Field(default=0, ge=0, le=100)
    score_formula_explanation: str = ""
    dimensions: list[ReadinessDimension] = Field(default_factory=list)
    blocking_count: int = Field(default=0, ge=0)
    important_count: int = Field(default=0, ge=0)
    optional_count: int = Field(default=0, ge=0)
    deferred_count: int = Field(default=0, ge=0)
    contradiction_count: int = Field(default=0, ge=0)
    ready_for_planning: bool = False
    blockers: list[str] = Field(default_factory=list)
    approved_assumptions: list[str] = Field(default_factory=list)
    completion_summary: str = ""
    evaluated_at: datetime = Field(default_factory=_now)

    @field_validator("evaluated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class WorkItem(StrictModel):
    work_item_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    ref_code: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = ""
    item_type: WorkItemType = "task"
    parent_id: str | None = None
    child_ids: list[str] = Field(default_factory=list)
    related_requirements: list[str] = Field(default_factory=list)
    priority: Literal["Critical", "High", "Medium", "Low"] = "Medium"
    severity: Literal["Critical", "High", "Medium", "Low"] | None = None
    complexity_estimate: str = "M"
    estimated_resources: dict[str, Any] = Field(default_factory=dict)
    estimate_confidence: DataConfidence = "estimated"
    dependencies: list[str] = Field(default_factory=list)
    blocking_ids: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    definition_of_done: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    recommended_role: str | None = None
    assignment_status: Literal["unassigned", "recommended", "assigned", "active", "completed"] = "unassigned"
    sprint_id: str | None = None
    milestone: str | None = None
    release_id: str | None = None
    relevant_files: list[str] = Field(default_factory=list)
    test_requirements: list[str] = Field(default_factory=list)
    review_requirements: list[str] = Field(default_factory=list)
    execution_evidence: list[dict[str, Any]] = Field(default_factory=list)
    status: Literal["Backlog", "Ready", "In Progress", "In Review", "Blocked", "Done", "Cancelled"] = "Backlog"
    kanban_task_id: str | None = None
    revision_history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class SprintRecord(StrictModel):
    sprint_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    release_id: str | None = None
    name: str = Field(min_length=1)
    sequence_number: int = Field(default=0, ge=0)
    goal: str = ""
    status: SprintStatus = "Draft"
    scheduling_strategy: SchedulingStrategy = "milestone_based"
    work_item_ids: list[str] = Field(default_factory=list)
    capacity_points: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    usage_basis: DataConfidence = "estimated"
    approved: bool = False
    progression_gate_met: bool = False
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("started_at", "completed_at", "created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ReleaseRecord(StrictModel):
    release_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    version: str = "0.1.0"
    objective: str = ""
    is_mvp: bool = True
    sprint_ids: list[str] = Field(default_factory=list)
    target_date: datetime | None = None
    status: Literal["Planned", "Active", "Released", "Cancelled"] = "Planned"
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("target_date", "created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ArchitectureTradeoff(StrictModel):
    topic: str = Field(min_length=1)
    chosen_option: str = Field(min_length=1)
    alternatives: list[str] = Field(default_factory=list)
    rationale: str = ""
    risks: list[str] = Field(default_factory=list)


class ProjectPlanSnapshot(StrictModel):
    executive_summary: str = ""
    objectives: list[str] = Field(default_factory=list)
    mvp_scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    future_releases: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    architecture_overview: str = ""
    components: list[dict[str, Any]] = Field(default_factory=list)
    data_model: list[dict[str, Any]] = Field(default_factory=list)
    integrations: list[str] = Field(default_factory=list)
    infrastructure: list[str] = Field(default_factory=list)
    security_controls: list[str] = Field(default_factory=list)
    external_dependencies: list[str] = Field(default_factory=list)
    risks: list[dict[str, Any]] = Field(default_factory=list)
    mitigations: list[str] = Field(default_factory=list)
    testing_strategy: str = ""
    deployment_strategy: str = ""
    definition_of_done: list[str] = Field(default_factory=list)
    mermaid_diagrams: dict[str, str] = Field(default_factory=dict)
    tradeoffs: list[ArchitectureTradeoff] = Field(default_factory=list)
    expenditure_items: list[dict[str, Any]] = Field(default_factory=list)
    resource_estimates: dict[str, Any] = Field(default_factory=dict)
    mvp_coverage: dict[str, Any] = Field(default_factory=dict)
    release_boundaries: list[dict[str, Any]] = Field(default_factory=list)


class PlanVersion(StrictModel):
    plan_version_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    version_number: int = Field(default=1, ge=1)
    revision: int = Field(default=1, ge=1)
    work_item_ids: list[str] | None = None
    sprint_ids: list[str] | None = None
    status: Literal["draft", "approved", "published", "superseded"] = "draft"
    immutable: bool = False
    snapshot: ProjectPlanSnapshot = Field(default_factory=ProjectPlanSnapshot)
    generation_provenance: ProjectAIGenerationProvenance | None = None
    approved_at: datetime | None = None
    published_at: datetime | None = None
    published_idempotency_key: str | None = None
    development_authorized: bool = False
    authorized_at: datetime | None = None
    expenditure_approved: bool = False
    lease_fence_token: int | None = None
    created_at: datetime = Field(default_factory=_now)

    @field_validator("approved_at", "published_at", "authorized_at", "created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


ReviewStatus = Literal["PENDING", "IN_PROGRESS", "COMPLETED", "FAILED", "CANCELLED", "INVALIDATED", "SUPERSEDED"]
ReviewOutcome = Literal["NOT_ASSESSED", "PASSED", "PASSED_WITH_OBSERVATIONS", "CORRECTIONS_REQUIRED", "BLOCKED"]
SemanticCoverage = Literal[
    "UNREVIEWED", "MISSING_COVERAGE", "INSUFFICIENT_COVERAGE", "PARTIAL_COVERAGE",
    "COVERED", "CONFLICTING", "REQUIRES_USER_DECISION",
]
ReviewIndependence = Literal[
    "DIFFERENT_PROVIDER", "DIFFERENT_MODEL", "ISOLATED_CONTEXT", "HUMAN_REVIEW", "UNVERIFIED",
]


class ReviewRevisionEvidence(StrictModel):
    review_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    plan_version_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    fingerprint_version: int = 1
    content_digest: str = Field(min_length=1)
    requirements_digest: str = Field(min_length=1)
    content: dict[str, Any]


class SemanticReview(StrictModel):
    review_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    plan_version_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    content_digest: str = Field(min_length=1)
    requirements_digest: str = Field(min_length=1)
    reviewer_assignment_id: str | None = None
    reviewer_provider: str | None = None
    reviewer_model: str | None = None
    reviewer_execution_id: str | None = None
    reviewer_provenance: ProjectAIGenerationProvenance | None = None
    assessment_digest: str | None = None
    authoritative: bool = False
    independence: ReviewIndependence = "UNVERIFIED"
    required_assurance: ReviewerAssuranceLevel = "IR-2"
    achieved_assurance: ReviewerAssuranceLevel = "IR-0"
    reviewer_canonical_model_id: str | None = None
    reviewer_model_family: str | None = None
    reviewer_model_identity_confidence: Literal["unknown", "estimated", "verified"] = "unknown"
    provider_isolation_status: Literal["unverified", "configured", "verified"] = "unverified"
    status: ReviewStatus = "PENDING"
    outcome: ReviewOutcome = "NOT_ASSESSED"
    started_at: datetime | None = None
    completed_at: datetime | None = None
    invalidated_at: datetime | None = None
    invalidation_reason: str | None = None
    superseded_by: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    schema_version: int = 1
    created_at: datetime = Field(default_factory=_now)

    @field_validator("started_at", "completed_at", "invalidated_at", "created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class SemanticCorrectionExecution(StrictModel):
    correction_id: str = Field(default_factory=_id, min_length=1)
    request_id: str = Field(min_length=1, max_length=128)
    project_id: str = Field(min_length=1)
    source_plan_version_id: str = Field(min_length=1)
    source_review_id: str = Field(min_length=1)
    findings_digest: str = Field(min_length=1)
    finding_ids: list[str] = Field(default_factory=list)
    assigned_planner: str = "project_manager"
    provider_id: str | None = None
    model_id: str | None = None
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    attempt_count: int = Field(default=0, ge=0)
    attempt_budget: int = Field(default=2, ge=1, le=2)
    status: Literal[
        "PENDING",
        "IN_PROGRESS",
        "INTERRUPTED",
        "RECOVERABLE",
        "COMPLETED",
        "FAILED",
        "ESCALATED",
    ] = "PENDING"
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
    last_checkpoint: str | None = None
    last_checkpoint_at: datetime | None = None
    recovery_payload: dict[str, Any] | None = None
    resulting_draft_version_id: str | None = None
    resulting_re_review_id: str | None = None
    failure_reason: str | None = None

    @field_validator("created_at", "updated_at", "last_checkpoint_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class SemanticReviewFinding(StrictModel):
    finding_id: str = Field(default_factory=_id, min_length=1)
    review_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    requirement_ref: str = Field(min_length=1)
    work_item_ids: list[str] = Field(default_factory=list)
    category: str = Field(min_length=1)
    severity: Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
    description: str = Field(min_length=1)
    rationale: str = ""
    corrective_action: str = ""
    blocking: bool = True
    requires_user_decision: bool = False
    evidence_refs: list[str] = Field(default_factory=list)
    resolution_status: Literal["OPEN", "RESOLVED", "DISMISSED"] = "OPEN"
    resolution_evidence: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    resolved_at: datetime | None = None

    @field_validator("created_at", "resolved_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class RequirementCoverageRecord(StrictModel):
    project_id: str = Field(min_length=1)
    requirement_id: str = Field(min_length=1)
    requirement_revision: int = Field(ge=1)
    review_id: str = Field(min_length=1)
    plan_version_id: str = Field(min_length=1)
    work_item_ids: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    verification_activities: list[str] = Field(default_factory=list)
    reference_coverage: Literal["REFERENCED", "MISSING"] = "MISSING"
    semantic_coverage: SemanticCoverage = "UNREVIEWED"
    implementation_status: str = "NOT_STARTED"
    verification_status: str = "NOT_STARTED"
    acceptance_status: str = "NOT_ACCEPTED"
    evidence_refs: list[str] = Field(default_factory=list)
    assessment_rationale: str = ""
    assessment_severity: Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    requires_user_decision: bool = False
    assessment_dimensions: dict[str, str] = Field(default_factory=dict)


class UserDecisionOption(StrictModel):
    option_id: str = Field(default_factory=_id, min_length=1)
    label: str = Field(min_length=1)
    description: str = ""
    recommended: bool = False


class UserDecisionItem(StrictModel):
    decision_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = ""
    category: Literal["architecture", "scope", "expenditure", "security", "schedule", "clarification"] = "clarification"
    priority: Literal["Critical", "High", "Medium", "Low"] = "High"
    blocking: bool = True
    options: list[UserDecisionOption] = Field(default_factory=list)
    selected_option_id: str | None = None
    resolution_notes: str = ""
    related_refs: list[str] = Field(default_factory=list)
    status: Literal["pending", "resolved", "deferred", "cancelled"] = "pending"
    resolved_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)

    @field_validator("resolved_at", "created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ChangeRequestImpact(StrictModel):
    affected_requirements: list[str] = Field(default_factory=list)
    affected_work_items: list[str] = Field(default_factory=list)
    affected_sprints: list[str] = Field(default_factory=list)
    completed_work_preserved: list[str] = Field(default_factory=list)
    estimated_effort_delta: str = ""
    risk_summary: str = ""


class ChangeRequest(StrictModel):
    change_request_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = ""
    requested_by: str = "user"
    status: Literal["proposed", "assessed", "approved", "applied", "rejected"] = "proposed"
    impact: ChangeRequestImpact = Field(default_factory=ChangeRequestImpact)
    proposed_changes: dict[str, Any] = Field(default_factory=dict)
    approved_at: datetime | None = None
    applied_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("approved_at", "applied_at", "created_at", "updated_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ProjectAuditEvent(StrictModel):
    event_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    actor: str = "system"
    event_type: str = Field(min_length=1)
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def _v_dt(cls, value: Any) -> Any:
        return _parse_dt(value)


class ProjectOverviewSummary(StrictModel):
    project: ProjectRecord
    active_setup: ProjectSetupSession | None = None
    readiness: ReadinessAssessment | None = None
    work_item_counts: dict[str, int] = Field(default_factory=dict)
    sprint_counts: dict[str, int] = Field(default_factory=dict)
    pending_decisions: int = 0
    open_change_requests: int = 0
    latest_plan_version: PlanVersion | None = None
