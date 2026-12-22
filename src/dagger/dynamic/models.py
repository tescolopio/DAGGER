"""Pydantic v2 models for DAGGER's Dynamic Agent Orchestration & Resource Management."""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from dagger.schema import CostTier, StrictModel

DataConfidence = Literal["verified", "estimated", "unknown"]
ProviderCategory = Literal["subscription_cli", "local_inference", "metered_api", "aggregator", "custom"]
AuthStatus = Literal["authenticated", "unauthenticated", "expired", "unknown", "not_required"]
SchedulingStrategy = Literal[
    "subscription_first",
    "local_first",
    "quality_first",
    "balanced",
    "cost_minimization",
    "latency_first",
]
AssignmentSelectionMode = Literal["AUTOMATIC", "PROVIDER_PREFERENCE", "MANUAL"]
FailoverReason = Literal[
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

CAPABILITY_DIMENSIONS: tuple[str, ...] = (
    "general_reasoning",
    "strategic_planning",
    "project_management",
    "agent_orchestration",
    "software_architecture",
    "code_generation",
    "debugging",
    "code_review",
    "research",
    "technical_documentation",
    "mathematical_reasoning",
    "visual_understanding",
    "computer_interaction",
    "tool_utilization",
    "long_context_processing",
    "instruction_adherence",
    "response_speed",
    "reliability",
    "resource_efficiency",
)

STANDARD_ROLES: tuple[str, ...] = (
    "orchestrator",
    "project_manager",
    "lead_architect",
    "technical_lead",
    "developer",
    "researcher",
    "reviewer",
    "quality_assurance",
    "security_reviewer",
    "documentation_specialist",
    "visual_operator",
    "custom",
)

LEGACY_ROLE_ALIASES: dict[str, str] = {
    "planner": "project_manager",
    "worker": "developer",
    "auditor": "reviewer",
    "intake": "project_manager",
    "backlog": "project_manager",
}


def _id() -> str:
    return str(uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: Any) -> Any:
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


class DiscoveredModel(StrictModel):
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    display_name: str | None = None
    model_version: str = "default"
    model_version_confidence: DataConfidence = "unknown"
    execution_config: str = "default"
    execution_config_confidence: DataConfidence = "unknown"
    model_developer: str = "unknown"
    model_developer_confidence: DataConfidence = "unknown"
    model_developer_source: str = "unknown"
    available: bool = True
    is_llm: bool = True
    context_window: int = Field(default=0, ge=0)
    supports_tools: bool = True
    supports_vision: bool = False
    cost_tier: CostTier = "flat_subscription"
    estimated_cost_per_1k_tokens: float = Field(default=0.0, ge=0.0)
    discovery_source: str = "static"
    last_checked: datetime = Field(default_factory=_now)

    @field_validator("last_checked", mode="before")
    @classmethod
    def _val_last_checked(cls, v: Any) -> Any:
        return _parse_dt(v)


class ProviderDescriptor(StrictModel):
    provider_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    category: ProviderCategory
    cost_tier: CostTier = "flat_subscription"
    auth_status: AuthStatus = "unknown"
    enabled: bool = True
    healthy: bool = True
    base_url: str | None = None
    binary_path: str | None = None
    api_key_env: str | None = None
    models: list[DiscoveredModel] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("updated_at", mode="before")
    @classmethod
    def _val_updated_at(cls, v: Any) -> Any:
        return _parse_dt(v)


class ModelCapabilityProfile(StrictModel):
    profile_key: str = Field(min_length=1)
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    model_version: str = "default"
    model_version_confidence: DataConfidence = "unknown"
    execution_config: str = "default"
    execution_config_confidence: DataConfidence = "unknown"
    model_developer: str = "unknown"
    model_developer_confidence: DataConfidence = "unknown"
    model_developer_source: str = "unknown"
    capabilities: dict[str, float] = Field(default_factory=dict)
    source: str = "curated"
    confidence: DataConfidence = "estimated"
    sample_count: int = Field(default=0, ge=0)
    context_window: int = Field(default=0, ge=0)
    supports_tools: bool = True
    supports_vision: bool = False
    cost_tier: CostTier = "flat_subscription"
    estimated_cost_per_1k_tokens: float = Field(default=0.0, ge=0.0)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("updated_at", mode="before")
    @classmethod
    def _val_updated_at(cls, v: Any) -> Any:
        return _parse_dt(v)

    @classmethod
    def make_key(
        cls,
        provider_id: str,
        model_id: str,
        model_version: str = "default",
        execution_config: str = "default",
    ) -> str:
        return f"{provider_id}:{model_id}:{model_version}:{execution_config}"


class AllowancePool(StrictModel):
    pool_id: str = Field(default_factory=_id, min_length=1)
    provider_id: str = Field(min_length=1)
    account_id: str = "default"
    window_type: Literal["rolling_5h", "daily", "monthly", "unlimited", "custom"] = "daily"
    total_units: float = Field(default=0.0, ge=0.0)
    used_units: float = Field(default=0.0, ge=0.0)
    reserved_units: float = Field(default=0.0, ge=0.0)
    unit_name: str = "tokens"
    confidence: DataConfidence = "estimated"
    reset_at: datetime | None = None
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("reset_at", "updated_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class ResourceReservation(StrictModel):
    reservation_id: str = Field(default_factory=_id, min_length=1)
    pool_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    task_id: str | None = None
    reserved_units: float = Field(default=0.0, ge=0.0)
    provider_id: str | None = None
    model_id: str | None = None
    project_id: str | None = None
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    idempotency_key: str | None = None
    status: Literal["active", "released", "consumed", "expired"] = "active"
    created_at: datetime = Field(default_factory=_now)
    expires_at: datetime | None = None

    @field_validator("created_at", "expires_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class SpendingLimitConfig(StrictModel):
    config_id: str = Field(default_factory=_id, min_length=1)
    scope_type: Literal["global", "project", "provider", "run"] = "project"
    scope_id: str = Field(min_length=1)
    max_usd_daily: float = Field(default=0.0, ge=0.0)
    max_usd_monthly: float = Field(default=0.0, ge=0.0)
    spent_usd_daily: float = Field(default=0.0, ge=0.0)
    spent_usd_monthly: float = Field(default=0.0, ge=0.0)
    hard_stop: bool = True
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("updated_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class ProviderHealthSnapshot(StrictModel):
    provider_id: str = Field(min_length=1)
    healthy: bool = True
    auth_status: AuthStatus = "unknown"
    latency_ms: float = Field(default=0.0, ge=0.0)
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    consecutive_failures: int = Field(default=0, ge=0)
    last_error: str | None = None
    checked_at: datetime = Field(default_factory=_now)

    @field_validator("checked_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class ConsumptionForecast(StrictModel):
    pool_id: str = Field(min_length=1)
    provider_id: str = Field(min_length=1)
    burn_rate_per_hour: float = Field(default=0.0, ge=0.0)
    estimated_hours_remaining: float | None = Field(default=None, ge=0.0)
    confidence: DataConfidence = "estimated"
    generated_at: datetime = Field(default_factory=_now)

    @field_validator("generated_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class ResourceExhaustionWarning(StrictModel):
    warning_id: str = Field(default_factory=_id, min_length=1)
    pool_id: str = Field(min_length=1)
    provider_id: str = Field(min_length=1)
    severity: Literal["info", "warning", "critical"] = "warning"
    message: str = Field(min_length=1)
    remaining_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    created_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class ResourceOverview(StrictModel):
    pools: list[AllowancePool] = Field(default_factory=list)
    health_snapshots: list[ProviderHealthSnapshot] = Field(default_factory=list)
    warnings: list[ResourceExhaustionWarning] = Field(default_factory=list)
    forecasts: list[ConsumptionForecast] = Field(default_factory=list)
    reservations: list[ResourceReservation] = Field(default_factory=list)
    spending_limits: SpendingLimitConfig | None = None
    generated_at: datetime = Field(default_factory=_now)

    @field_validator("generated_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class RolePolicy(StrictModel):
    role: str = Field(min_length=1)
    required_capabilities: dict[str, float] = Field(default_factory=dict)
    preferred_capabilities: dict[str, float] = Field(default_factory=dict)
    preferred_providers: list[str] = Field(default_factory=list)
    preferred_models: list[str] = Field(default_factory=list)
    preferred_model_developers: list[str] = Field(default_factory=list)
    min_context_window: int = Field(default=0, ge=0)
    requires_tools: bool = False
    requires_vision: bool = False
    allowed_cost_tiers: list[CostTier] = Field(default_factory=lambda: ["flat_subscription", "local_free"])
    scheduling_strategy: SchedulingStrategy = "subscription_first"
    max_concurrency: int = Field(default=2, ge=1)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("updated_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class AssignmentRequest(StrictModel):
    request_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = "default"
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    responsibility: str = ""
    selection_mode: AssignmentSelectionMode | None = None
    preferred_provider: str | None = None
    requested_model: str | None = None
    allow_fallback: bool | None = None
    scheduling_strategy: SchedulingStrategy | None = None
    required_context_tokens: int = Field(default=0, ge=0)
    requires_tools: bool = False
    requires_vision: bool = False
    required_capabilities: dict[str, float] = Field(default_factory=dict)
    preferred_capabilities: dict[str, float] = Field(default_factory=dict)
    data_classification: str = "internal"
    excluded_providers: list[str] = Field(default_factory=list)
    independent_of_provider: str | None = None
    independent_of_model: str | None = None
    priority: str = "normal"


class FactorScore(StrictModel):
    factor: str = Field(min_length=1)
    weight: float = 1.0
    raw_score: float = 0.0
    weighted_score: float = 0.0
    reason: str = ""


class AssignmentDecision(StrictModel):
    decision_id: str = Field(default_factory=_id, min_length=1)
    request_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    responsibility: str = "Not recorded"
    selection_mode: AssignmentSelectionMode = "AUTOMATIC"
    requested_provider: str | None = None
    requested_model: str | None = None
    allow_fallback: bool = False
    assignment_rationale: str = "Not recorded"
    selected_provider: str = Field(min_length=1)
    selected_model: str = Field(min_length=1)
    model_developer: str = "unknown"
    model_developer_confidence: DataConfidence = "unknown"
    model_developer_source: str = "unknown"
    model_version: str = "default"
    model_version_confidence: DataConfidence = "unknown"
    execution_config: str = "default"
    execution_config_confidence: DataConfidence = "unknown"
    resource_pool_id: str = "unknown"
    resource_pool_confidence: DataConfidence = "unknown"
    profile_key: str = Field(min_length=1)
    cost_tier: CostTier = "flat_subscription"
    total_score: float = 0.0
    factor_scores: list[FactorScore] = Field(default_factory=list)
    fallback_candidates: list[str] = Field(default_factory=list)
    decided_at: datetime = Field(default_factory=_now)

    @field_validator("decided_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


def assignment_responsibility(request: AssignmentRequest) -> str:
    """Return a human-readable responsibility, including for legacy requests."""
    responsibility = request.responsibility.strip()
    if responsibility:
        return responsibility
    return f"Execute the assigned {request.role} responsibilities for task {request.task_id}."


class ExecutionCheckpoint(StrictModel):
    checkpoint_id: str = Field(default_factory=_id, min_length=1)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    step_index: int = Field(default=0, ge=0)
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    state_payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class AuthoritativeLease(StrictModel):
    lease_key: str = Field(min_length=1)
    owner_id: str = Field(min_length=1)
    fence_token: int = Field(default=1, ge=1)
    acquired_at: datetime = Field(default_factory=_now)
    expires_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("acquired_at", "expires_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)

    @property
    def holder_id(self) -> str:
        return self.owner_id

    @property
    def is_active(self) -> bool:
        expires = (
            self.expires_at
            if self.expires_at.tzinfo is not None
            else self.expires_at.replace(tzinfo=timezone.utc)
        )
        return expires > datetime.now(timezone.utc)


class FailoverEvent(StrictModel):
    event_id: str = Field(default_factory=_id, min_length=1)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    from_provider: str = Field(min_length=1)
    from_model: str = Field(min_length=1)
    to_provider: str | None = None
    to_model: str | None = None
    reason: FailoverReason
    error_detail: str = ""
    occurred_at: datetime = Field(default_factory=_now)

    @field_validator("occurred_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class AssignmentOutcomeRecord(StrictModel):
    outcome_id: str = Field(default_factory=_id, min_length=1)
    decision_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    profile_key: str = Field(min_length=1)
    success: bool
    latency_ms: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    recorded_at: datetime = Field(default_factory=_now)

    @field_validator("recorded_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)


class PerformanceSummary(StrictModel):
    profile_key: str = Field(min_length=1)
    role: str = Field(min_length=1)
    total_runs: int = Field(default=0, ge=0)
    success_count: int = Field(default=0, ge=0)
    success_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    avg_latency_ms: float = Field(default=0.0, ge=0.0)
    avg_quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    total_cost_usd: float = Field(default=0.0, ge=0.0)


class ProjectProviderPolicy(StrictModel):
    project_id: str = Field(min_length=1)
    allowed_providers: list[str] = Field(default_factory=list)
    selection_mode: AssignmentSelectionMode = "AUTOMATIC"
    preferred_provider: str | None = None
    preferred_model: str | None = None
    allow_fallback: bool = False
    execution_trust_confirmed: bool = False
    blocked_providers: list[str] = Field(default_factory=list)
    allowed_cost_tiers: list[CostTier] = Field(default_factory=lambda: ["flat_subscription", "local_free"])
    paid_consumption_authorized: bool = False
    paid_authorized_by: str | None = None
    paid_max_usd: float = Field(default=0.0, ge=0.0)
    paid_reason: str | None = None
    data_classification_max: str = "internal"
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("updated_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)

    @model_validator(mode="after")
    def _validate_selection_preferences(self) -> "ProjectProviderPolicy":
        if self.selection_mode == "PROVIDER_PREFERENCE" and not self.preferred_provider:
            raise ValueError("A preferred provider is required for PROVIDER_PREFERENCE")
        if self.selection_mode == "MANUAL" and (
            not self.preferred_provider or not self.preferred_model
        ):
            raise ValueError("A provider and model are required for MANUAL selection")
        if self.preferred_provider and self.preferred_provider not in self.allowed_providers:
            raise ValueError("The preferred provider must be trusted for this project")
        return self


class GovernanceAuditEvent(StrictModel):
    event_id: str = Field(default_factory=_id, min_length=1)
    project_id: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    action: str = Field(min_length=1)
    provider_id: str | None = None
    allowed: bool = True
    reason: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def _val_dt(cls, v: Any) -> Any:
        return _parse_dt(v)
