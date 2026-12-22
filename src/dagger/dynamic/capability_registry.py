"""Phase 4: Model Capability Registry & Continuous Outcome Refinement for DAGGER."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.models import (
    CAPABILITY_DIMENSIONS,
    LEGACY_ROLE_ALIASES,
    STANDARD_ROLES,
    AssignmentOutcomeRecord,
    ModelCapabilityProfile,
    ProviderDescriptor,
)
from dagger.schema import CostTier

ROLE_CAPABILITY_WEIGHTS: dict[str, dict[str, float]] = {
    "orchestrator": {
        "agent_orchestration": 0.25,
        "strategic_planning": 0.20,
        "general_reasoning": 0.20,
        "reliability": 0.20,
        "instruction_adherence": 0.15,
    },
    "project_manager": {
        "project_management": 0.25,
        "strategic_planning": 0.20,
        "general_reasoning": 0.20,
        "instruction_adherence": 0.20,
        "reliability": 0.15,
    },
    "lead_architect": {
        "software_architecture": 0.30,
        "general_reasoning": 0.25,
        "strategic_planning": 0.15,
        "long_context_processing": 0.15,
        "technical_documentation": 0.15,
    },
    "technical_lead": {
        "software_architecture": 0.25,
        "code_review": 0.20,
        "debugging": 0.20,
        "agent_orchestration": 0.15,
        "reliability": 0.20,
    },
    "developer": {
        "code_generation": 0.30,
        "debugging": 0.25,
        "tool_utilization": 0.20,
        "instruction_adherence": 0.15,
        "reliability": 0.10,
    },
    "researcher": {
        "research": 0.35,
        "general_reasoning": 0.25,
        "long_context_processing": 0.20,
        "technical_documentation": 0.20,
    },
    "reviewer": {
        "code_review": 0.35,
        "general_reasoning": 0.20,
        "debugging": 0.20,
        "instruction_adherence": 0.15,
        "reliability": 0.10,
    },
    "quality_assurance": {
        "debugging": 0.30,
        "code_review": 0.25,
        "instruction_adherence": 0.20,
        "tool_utilization": 0.15,
        "reliability": 0.10,
    },
    "security_reviewer": {
        "code_review": 0.30,
        "general_reasoning": 0.25,
        "research": 0.20,
        "instruction_adherence": 0.15,
        "reliability": 0.10,
    },
    "documentation_specialist": {
        "technical_documentation": 0.40,
        "research": 0.20,
        "long_context_processing": 0.20,
        "instruction_adherence": 0.20,
    },
    "visual_operator": {
        "visual_understanding": 0.35,
        "computer_interaction": 0.35,
        "tool_utilization": 0.15,
        "reliability": 0.15,
    },
    "custom": {
        "general_reasoning": 0.30,
        "instruction_adherence": 0.25,
        "tool_utilization": 0.25,
        "reliability": 0.20,
    },
}


def _full_dim_map(
    default: float = 0.55, overrides: dict[str, float] | None = None
) -> dict[str, float]:
    dims = {dim: default for dim in CAPABILITY_DIMENSIONS}
    if overrides:
        for k, v in overrides.items():
            if k in dims:
                dims[k] = max(0.0, min(1.0, float(v)))
    return dims


_SEED_SPECS: list[tuple[str, str, int, bool, bool, CostTier, float, dict[str, float]]] = [
    (
        "codex",
        "gpt-5",
        256000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.85,
            {
                "code_generation": 0.94,
                "debugging": 0.92,
                "general_reasoning": 0.93,
                "software_architecture": 0.90,
                "tool_utilization": 0.91,
                "reliability": 0.90,
            },
        ),
    ),
    (
        "codex",
        "o3",
        200000,
        True,
        False,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.82,
            {
                "general_reasoning": 0.95,
                "mathematical_reasoning": 0.96,
                "debugging": 0.91,
                "strategic_planning": 0.90,
                "response_speed": 0.68,
            },
        ),
    ),
    (
        "claude",
        "claude-opus-4-1",
        200000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.88,
            {
                "software_architecture": 0.95,
                "code_review": 0.94,
                "agent_orchestration": 0.93,
                "strategic_planning": 0.93,
                "code_generation": 0.93,
                "reliability": 0.92,
            },
        ),
    ),
    (
        "claude",
        "claude-sonnet-4",
        200000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.84,
            {
                "code_generation": 0.91,
                "debugging": 0.89,
                "response_speed": 0.86,
                "resource_efficiency": 0.86,
            },
        ),
    ),
    (
        "claude",
        "claude-haiku-3-5",
        200000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.72,
            {
                "response_speed": 0.94,
                "resource_efficiency": 0.94,
                "instruction_adherence": 0.82,
            },
        ),
    ),
    (
        "gemini",
        "gemini-2.5-pro",
        1000000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.86,
            {
                "long_context_processing": 0.96,
                "research": 0.92,
                "general_reasoning": 0.91,
                "visual_understanding": 0.90,
            },
        ),
    ),
    (
        "gemini",
        "gemini-2.5-flash",
        1000000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.76,
            {
                "response_speed": 0.95,
                "resource_efficiency": 0.94,
                "long_context_processing": 0.88,
            },
        ),
    ),
    (
        "gemini",
        "gemini-4-neon",
        1000000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.90,
            {
                "agent_orchestration": 0.95,
                "strategic_planning": 0.94,
                "software_architecture": 0.94,
                "reliability": 0.93,
            },
        ),
    ),
    (
        "gemini",
        "gemini-4-hydrogen",
        512000,
        True,
        True,
        "flat_subscription",
        0.0,
        _full_dim_map(
            0.78,
            {
                "response_speed": 0.95,
                "resource_efficiency": 0.95,
                "code_generation": 0.83,
            },
        ),
    ),
    (
        "copilot",
        "copilot-gpt-5",
        128000,
        True,
        False,
        "flat_subscription",
        0.0,
        _full_dim_map(0.82, {"code_generation": 0.89, "debugging": 0.86}),
    ),
    (
        "ollama",
        "qwen2.5-coder:32b",
        32768,
        True,
        False,
        "local_free",
        0.0,
        _full_dim_map(
            0.68,
            {
                "code_generation": 0.82,
                "debugging": 0.78,
                "resource_efficiency": 0.90,
                "response_speed": 0.78,
            },
        ),
    ),
    (
        "ollama",
        "llama3.3:70b",
        128000,
        True,
        False,
        "local_free",
        0.0,
        _full_dim_map(
            0.72,
            {
                "general_reasoning": 0.80,
                "technical_documentation": 0.80,
                "resource_efficiency": 0.85,
            },
        ),
    ),
    (
        "lmstudio",
        "deepseek-r1:32b",
        65536,
        True,
        False,
        "local_free",
        0.0,
        _full_dim_map(
            0.72,
            {
                "general_reasoning": 0.84,
                "mathematical_reasoning": 0.86,
                "debugging": 0.80,
            },
        ),
    ),
    (
        "openrouter",
        "openrouter/auto",
        128000,
        True,
        True,
        "metered_api",
        0.005,
        _full_dim_map(0.80, {"reliability": 0.85}),
    ),
]


class ModelCapabilityRegistry:
    """Persistent 19-dimension Model Capability Registry with outcome refinement."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    async def seed_defaults(self) -> list[ModelCapabilityProfile]:
        """Seed baseline profiles if not already present in the database."""
        seeded: list[ModelCapabilityProfile] = []
        for (
            provider_id,
            model_id,
            ctx,
            tools,
            vision,
            cost_tier,
            cost_per_1k,
            caps,
        ) in _SEED_SPECS:
            key = ModelCapabilityProfile.make_key(provider_id, model_id)
            existing = await self.db.get_capability_profile(key)
            if existing is None:
                profile = ModelCapabilityProfile(
                    profile_key=key,
                    provider_id=provider_id,
                    model_id=model_id,
                    model_version="default",
                    model_version_confidence="unknown",
                    execution_config="default",
                    execution_config_confidence="unknown",
                    model_developer="unknown",
                    model_developer_confidence="unknown",
                    model_developer_source="unknown",
                    capabilities=caps,
                    source="curated",
                    confidence="estimated",
                    sample_count=0,
                    context_window=ctx,
                    supports_tools=tools,
                    supports_vision=vision,
                    cost_tier=cost_tier,
                    estimated_cost_per_1k_tokens=cost_per_1k,
                )
                seeded.append(await self.db.upsert_capability_profile(profile))
            else:
                seeded.append(existing)
        return seeded

    async def get_profile(
        self,
        provider_id: str,
        model_id: str,
        model_version: str = "default",
        execution_config: str = "default",
    ) -> ModelCapabilityProfile | None:
        key = ModelCapabilityProfile.make_key(
            provider_id, model_id, model_version, execution_config
        )
        return await self.db.get_capability_profile(key)

    async def list_profiles(self, provider_id: str | None = None) -> list[ModelCapabilityProfile]:
        return await self.db.list_capability_profiles(provider_id=provider_id)

    async def upsert_profile(self, profile: ModelCapabilityProfile) -> ModelCapabilityProfile:
        return await self.db.upsert_capability_profile(profile)

    async def ensure_profiles_for_providers(
        self, providers: list[ProviderDescriptor]
    ) -> list[ModelCapabilityProfile]:
        """Ensure every discovered model has a capability profile (conservative default if unknown)."""
        ensured: list[ModelCapabilityProfile] = []
        for provider in providers:
            for model in provider.models:
                key = ModelCapabilityProfile.make_key(
                    provider.provider_id,
                    model.model_id,
                    model.model_version,
                    model.execution_config,
                )
                existing = await self.db.get_capability_profile(key)
                if existing is not None:
                    identity_updates: dict[str, str] = {}
                    for field in (
                        "model_version_confidence",
                        "execution_config_confidence",
                        "model_developer_confidence",
                    ):
                        discovered_confidence = getattr(model, field)
                        if (
                            getattr(existing, field) == "unknown"
                            and discovered_confidence != "unknown"
                        ):
                            value_field = field.removesuffix("_confidence")
                            identity_updates[field] = discovered_confidence
                            identity_updates[value_field] = getattr(model, value_field)
                    if (
                        existing.model_developer_confidence == "unknown"
                        and model.model_developer_confidence != "unknown"
                    ):
                        identity_updates["model_developer_source"] = model.model_developer_source
                    if identity_updates:
                        existing = await self.db.upsert_capability_profile(
                            existing.model_copy(update=identity_updates)
                        )
                    ensured.append(existing)
                    continue
                profile = ModelCapabilityProfile(
                    profile_key=key,
                    provider_id=provider.provider_id,
                    model_id=model.model_id,
                    model_version=model.model_version,
                    model_version_confidence=model.model_version_confidence,
                    execution_config=model.execution_config,
                    execution_config_confidence=model.execution_config_confidence,
                    model_developer=model.model_developer,
                    model_developer_confidence=model.model_developer_confidence,
                    model_developer_source=model.model_developer_source,
                    capabilities=_full_dim_map(0.50),
                    source="discovered_default",
                    confidence="unknown",
                    sample_count=0,
                    context_window=model.context_window,
                    supports_tools=model.supports_tools,
                    supports_vision=model.supports_vision,
                    cost_tier=model.cost_tier,
                    estimated_cost_per_1k_tokens=model.estimated_cost_per_1k_tokens,
                )
                ensured.append(await self.db.upsert_capability_profile(profile))
        return ensured

    async def record_benchmark_result(
        self,
        profile_key: str,
        scores: dict[str, float],
        benchmark_name: str,
    ) -> ModelCapabilityProfile:
        """Merge controlled benchmark scores into an existing capability profile."""
        profile = await self.db.get_capability_profile(profile_key)
        if profile is None:
            raise KeyError(f"Capability profile not found: {profile_key}")
        updated_caps = dict(profile.capabilities)
        for dim, val in scores.items():
            if dim in CAPABILITY_DIMENSIONS:
                clamped = max(0.0, min(1.0, float(val)))
                prev = updated_caps.get(dim, 0.5)
                updated_caps[dim] = round(0.4 * prev + 0.6 * clamped, 4)
        updated = profile.model_copy(
            update={
                "capabilities": updated_caps,
                "source": f"benchmark:{benchmark_name}",
                "confidence": "verified",
                "sample_count": profile.sample_count + 1,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        return await self.db.upsert_capability_profile(updated)

    async def refine_from_outcome(
        self,
        outcome: AssignmentOutcomeRecord,
        *,
        independently_validated: bool = False,
        defect_count: int = 0,
        retry_count: int = 0,
    ) -> ModelCapabilityProfile:
        """Continuously refine capability scores from measured DAGGER outcomes.

        Independently validated outcomes receive full EMA weight; self-reported-only
        successes receive a tiny capped weight. Defects and retries penalize
        `reliability` and task-relevant dimensions.
        """
        profile = await self.db.get_capability_profile(outcome.profile_key)
        if profile is None:
            profile = ModelCapabilityProfile(
                profile_key=outcome.profile_key,
                provider_id=outcome.provider_id,
                model_id=outcome.model_id,
                capabilities=_full_dim_map(0.50),
                source="outcome_init",
                confidence="unknown",
            )

        canonical_role = LEGACY_ROLE_ALIASES.get(outcome.role, outcome.role)
        role_weights = ROLE_CAPABILITY_WEIGHTS.get(
            canonical_role, ROLE_CAPABILITY_WEIGHTS["custom"]
        )

        # Determine target signal and EMA alpha
        raw_quality = outcome.quality_score if outcome.quality_score is not None else (
            0.90 if outcome.success else 0.15
        )
        penalty = min(0.5, 0.12 * defect_count + 0.08 * retry_count)
        target = max(0.0, min(1.0, raw_quality - penalty))

        if independently_validated:
            alpha = 0.25
        else:
            # Self-reported-only success gets tiny/capped weight
            alpha = 0.03
            target = min(target, 0.75)

        updated_caps = dict(profile.capabilities)
        for dim in role_weights:
            prev = updated_caps.get(dim, 0.5)
            updated_caps[dim] = round((1.0 - alpha) * prev + alpha * target, 4)

        # Always update reliability
        rel_prev = updated_caps.get("reliability", 0.5)
        rel_target = max(0.0, min(1.0, (0.95 if outcome.success else 0.10) - penalty))
        updated_caps["reliability"] = round((1.0 - alpha) * rel_prev + alpha * rel_target, 4)

        new_confidence = "verified" if independently_validated else profile.confidence
        updated = profile.model_copy(
            update={
                "capabilities": updated_caps,
                "confidence": new_confidence,
                "sample_count": profile.sample_count + 1,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        return await self.db.upsert_capability_profile(updated)

    @staticmethod
    def score_for_role(
        profile: ModelCapabilityProfile,
        role: str,
        custom_weights: dict[str, float] | None = None,
    ) -> float:
        """Compute weighted capability match (0.0-1.0) for a standard, legacy, or custom role."""
        canonical = LEGACY_ROLE_ALIASES.get(role, role)
        if canonical not in STANDARD_ROLES and custom_weights is None:
            canonical = "custom"
        weights = custom_weights or ROLE_CAPABILITY_WEIGHTS.get(
            canonical, ROLE_CAPABILITY_WEIGHTS["custom"]
        )
        total_w = sum(weights.values())
        if total_w <= 0:
            return 0.0
        score = sum(
            profile.capabilities.get(dim, 0.5) * w for dim, w in weights.items()
        ) / total_w
        return round(max(0.0, min(1.0, score)), 4)
