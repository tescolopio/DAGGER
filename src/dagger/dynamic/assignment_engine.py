"""Phase 5: Dynamic Role Assignment Engine for DAGGER."""

from __future__ import annotations

import inspect
import re
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.capability_registry import ModelCapabilityRegistry
from dagger.dynamic.governance import GovernanceGuard, redact_secrets
from dagger.dynamic.models import (
    LEGACY_ROLE_ALIASES,
    AssignmentDecision,
    AssignmentRequest,
    DiscoveredModel,
    FactorScore,
    ModelCapabilityProfile,
    ProviderDescriptor,
    RolePolicy,
    assignment_responsibility,
)
from dagger.dynamic.resource_manager import ResourceManager


class NoQualifiedModelError(RuntimeError):
    """Raised when no candidate (provider, model) satisfies all hard constraints."""

    def __init__(self, message: str, rejections: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.rejections = rejections or {}


def same_model_identifier(first: str, second: str) -> bool:
    """Conservatively match known provider prefixes and dated model aliases."""
    def normalize(value: str) -> str:
        model = value.strip().casefold().rsplit("/", 1)[-1].replace("_", "-")
        if model.startswith(("copilot-gpt-", "copilot-claude-", "copilot-gemini-")):
            model = model.removeprefix("copilot-")
        return re.sub(r"-(?:latest|20\d{2}-\d{2}-\d{2})$", "", model)

    return normalize(first) == normalize(second)


def qualified_reviewer_profile(profile: ModelCapabilityProfile | None) -> bool:
    required = (
        "general_reasoning", "software_architecture", "instruction_adherence",
        "reliability", "technical_documentation",
    )
    return bool(
        profile is not None
        and profile.confidence == "verified"
        and all(profile.capabilities.get(cap, 0.0) >= 0.55 for cap in required)
    )


class DynamicAssignmentEngine:
    """12-factor dynamic model & provider assignment engine."""

    def __init__(
        self,
        db: DatabaseManager,
        resource_manager: ResourceManager,
        governance: GovernanceGuard,
        *,
        historical_reliability_fn: Callable[[str, str], float] | None = None,
    ) -> None:
        self.db = db
        self.resource_manager = resource_manager
        self.governance = governance
        self.historical_reliability_fn = historical_reliability_fn

    @staticmethod
    def _strategy_weights(strategy: str) -> dict[str, float]:
        if strategy == "quality_first":
            return {"capability": 0.45, "cost": 0.05, "headroom": 0.15, "latency": 0.10, "reliability": 0.25}
        if strategy == "local_first":
            return {"capability": 0.20, "cost": 0.40, "headroom": 0.15, "latency": 0.10, "reliability": 0.15}
        if strategy == "cost_minimization":
            return {"capability": 0.15, "cost": 0.45, "headroom": 0.15, "latency": 0.10, "reliability": 0.15}
        if strategy == "latency_first":
            return {"capability": 0.20, "cost": 0.10, "headroom": 0.15, "latency": 0.40, "reliability": 0.15}
        if strategy == "balanced":
            return {"capability": 0.25, "cost": 0.20, "headroom": 0.20, "latency": 0.15, "reliability": 0.20}
        # subscription_first (default)
        return {"capability": 0.25, "cost": 0.30, "headroom": 0.20, "latency": 0.10, "reliability": 0.15}

    async def evaluate(
        self,
        request: AssignmentRequest,
        *,
        providers: list[ProviderDescriptor] | None = None,
        profiles: list[ModelCapabilityProfile] | None = None,
    ) -> AssignmentDecision:
        """Score eligible models against task requirements and return a persisted decision."""
        await self.resource_manager.check_and_reset_expired_windows()
        canonical_role = LEGACY_ROLE_ALIASES.get(request.role, request.role)
        if bool(request.independent_of_provider) != bool(request.independent_of_model):
            raise ValueError("Both planner provider and model are required for independent assignment")
        providers_list = providers if providers is not None else await self.db.list_dynamic_providers()
        profiles_list = profiles if profiles is not None else await self.db.list_capability_profiles()

        profile_map: dict[tuple[str, str, str, str], ModelCapabilityProfile] = {}
        for p in profiles_list:
            profile_map.setdefault(
                (p.provider_id, p.model_id, p.model_version, p.execution_config), p
            )

        role_policy: RolePolicy | None = await self.db.get_role_policy(canonical_role)
        if role_policy is None and request.role != canonical_role:
            role_policy = await self.db.get_role_policy(request.role)
        project_policy = (
            await self.db.get_project_provider_policy(request.project_id)
            if request.project_id
            else None
        )
        selection_mode = request.selection_mode or (
            project_policy.selection_mode if project_policy else "AUTOMATIC"
        )
        preferred_provider = request.preferred_provider or (
            project_policy.preferred_provider if project_policy else None
        )
        requested_model = request.requested_model or (
            project_policy.preferred_model if project_policy else None
        )
        allow_fallback = (
            request.allow_fallback
            if request.allow_fallback is not None
            else (project_policy.allow_fallback if project_policy else False)
        )
        if selection_mode == "PROVIDER_PREFERENCE" and not preferred_provider:
            raise ValueError("A preferred provider is required for PROVIDER_PREFERENCE")
        if selection_mode == "MANUAL" and not preferred_provider:
            raise ValueError("A provider is required for MANUAL selection")
        if selection_mode == "MANUAL" and not requested_model:
            raise ValueError("A model is required for MANUAL selection")
        project_record = (
            await self.db.projects.get_project(request.project_id)
            if request.project_id and getattr(self.db, "projects", None) is not None
            else None
        )
        requires_explicit_trust = bool(
            project_record and project_record.deployment_profile == "PERSONAL_LOCAL"
        )

        strategy = request.scheduling_strategy or (
            role_policy.scheduling_strategy if role_policy else "subscription_first"
        )
        weights = self._strategy_weights(strategy)
        est_tokens, est_cost_base = self.resource_manager.estimate_task_consumption(
            canonical_role, "medium", request.required_context_tokens
        )

        rejections: dict[str, str] = {}
        scored_candidates: list[
            tuple[float, ProviderDescriptor, DiscoveredModel, list[FactorScore], float, str, str]
        ] = []

        for prov in providers_list:
            if not prov.enabled or not prov.healthy:
                rejections[prov.provider_id] = "provider disabled or unhealthy"
                continue
            if (
                selection_mode in {"PROVIDER_PREFERENCE", "MANUAL"}
                and preferred_provider != prov.provider_id
                and not allow_fallback
            ):
                rejections[prov.provider_id] = "not the requested provider and fallback is disabled"
                continue
            if prov.auth_status in {"unauthenticated", "expired"}:
                rejections[prov.provider_id] = f"auth_status={prov.auth_status}"
                continue
            health = self.resource_manager.get_health(prov.provider_id)
            if not health.healthy:
                rejections[prov.provider_id] = "circuit breaker open"
                continue

            if project_policy:
                if (
                    project_policy.allowed_providers
                    and prov.provider_id not in project_policy.allowed_providers
                ):
                    rejections[prov.provider_id] = "not in project allowed_providers"
                    continue
                if prov.provider_id in project_policy.blocked_providers:
                    rejections[prov.provider_id] = "blocked by project policy"
                    continue
            if requires_explicit_trust and (
                project_policy is None
                or not project_policy.execution_trust_confirmed
                or prov.provider_id not in project_policy.allowed_providers
            ):
                rejections[prov.provider_id] = (
                    "provider is not explicitly trusted for local project execution"
                )
                continue

            if role_policy and prov.provider_id in getattr(role_policy, "excluded_providers", []):
                rejections[prov.provider_id] = "excluded by role policy"
                continue
            if prov.provider_id in request.excluded_providers:
                rejections[prov.provider_id] = "excluded by request"
                continue

            authorized, auth_reason = await self.governance.is_provider_authorized(
                request.project_id,
                prov.provider_id,
                prov.cost_tier,
                data_classification=request.data_classification,
            )
            if not authorized:
                rejections[prov.provider_id] = auth_reason
                continue

            is_paid_api = prov.cost_tier == "metered_api" or bool(
                prov.metadata.get("requires_paid_opt_in")
            )
            if is_paid_api:
                allowed = await self.governance.is_paid_consumption_allowed(
                    request.project_id, prov.provider_id
                )
                if not allowed:
                    rejections[prov.provider_id] = "paid API requires explicit opt-in"
                    continue

            if role_policy and role_policy.allowed_cost_tiers and prov.cost_tier not in role_policy.allowed_cost_tiers:
                rejections[prov.provider_id] = f"cost tier '{prov.cost_tier}' not allowed by role policy"
                continue

            pool = await self.resource_manager.ensure_pool_for_provider(
                prov.provider_id,
                prov.metadata.get("shared_allowance_group"),
                local=prov.cost_tier == "local_free",
            )
            headroom_score = 0.75
            if pool is not None and pool.total_units > 0:
                eff_total = pool.total_units * (0.25 if pool.confidence == "unknown" else 1.0)
                is_critical = (
                    canonical_role in self.resource_manager.CRITICAL_ROLES
                    or request.role in self.resource_manager.CRITICAL_ROLES
                    or request.priority == "critical"
                )
                reserve_floor = (
                    0.0 if is_critical else (eff_total * self.resource_manager.critical_reserve_ratio)
                )
                avail = max(0.0, eff_total - pool.used_units - pool.reserved_units - reserve_floor)
                if est_tokens > avail:
                    rejections[prov.provider_id] = f"insufficient headroom ({avail:.0f} < {est_tokens})"
                    continue
                headroom_score = min(1.0, avail / max(1.0, eff_total))

            req_ctx = max(
                request.required_context_tokens,
                role_policy.min_context_window if role_policy else 0,
            )
            req_vision = request.requires_vision or (
                role_policy.requires_vision if role_policy else False
            )

            for model in prov.models:
                cand_key = f"{prov.provider_id}:{model.model_id}"
                if (
                    selection_mode == "MANUAL"
                    and prov.provider_id == preferred_provider
                    and model.model_id != requested_model
                    and not allow_fallback
                ):
                    rejections[cand_key] = "not the requested model and fallback is disabled"
                    continue
                if not model.available or not model.is_llm:
                    rejections[cand_key] = "model unavailable or non-LLM"
                    continue
                if role_policy and model.model_id in getattr(role_policy, "excluded_models", []):
                    rejections[cand_key] = "excluded by role policy"
                    continue
                if req_ctx > model.context_window:
                    rejections[cand_key] = (
                        f"context {model.context_window} < required {req_ctx}"
                    )
                    continue
                if request.requires_tools and not model.supports_tools:
                    rejections[cand_key] = "missing tool support"
                    continue
                if req_vision and not model.supports_vision:
                    rejections[cand_key] = "missing vision support"
                    continue

                prof = profile_map.get(
                    (
                        prov.provider_id,
                        model.model_id,
                        model.model_version,
                        model.execution_config,
                    )
                )
                if request.independent_of_provider:
                    if same_model_identifier(model.model_id, request.independent_of_model):
                        rejections[cand_key] = "same model as planner"
                        continue
                    if not qualified_reviewer_profile(prof):
                        rejections[cand_key] = "insufficient reviewer capability profile"
                        continue
                required_capabilities = dict(
                    role_policy.required_capabilities if role_policy else {}
                )
                for capability, threshold in request.required_capabilities.items():
                    required_capabilities[capability] = max(
                        threshold, required_capabilities.get(capability, 0.0)
                    )
                if required_capabilities:
                    missing_caps = [
                        cap
                        for cap, min_val in required_capabilities.items()
                        if (prof.capabilities.get(cap, 0.0) if prof else 0.0) < min_val
                    ]
                    if missing_caps:
                        rejections[cand_key] = f"missing required capabilities: {', '.join(missing_caps)}"
                        continue
                cap_score = (
                    ModelCapabilityRegistry.score_for_role(prof, canonical_role)
                    if prof is not None
                    else 0.50
                )
                preferred_capabilities = dict(
                    role_policy.preferred_capabilities if role_policy else {}
                )
                for capability, weight in request.preferred_capabilities.items():
                    preferred_capabilities[capability] = max(
                        weight, preferred_capabilities.get(capability, 0.0)
                    )
                if preferred_capabilities:
                    preference_weight = sum(preferred_capabilities.values())
                    preferred_capability_score = sum(
                        (prof.capabilities.get(capability, 0.0) if prof else 0.0) * weight
                        for capability, weight in preferred_capabilities.items()
                    ) / preference_weight
                    cap_score = 0.75 * cap_score + 0.25 * preferred_capability_score

                # Cost & strategy alignment
                if strategy == "local_first":
                    cost_score = 1.0 if prov.cost_tier == "local_free" else (0.6 if prov.cost_tier == "flat_subscription" else 0.1)
                elif strategy == "subscription_first":
                    cost_score = 1.0 if prov.cost_tier == "flat_subscription" else (0.8 if prov.cost_tier == "local_free" else 0.1)
                else:
                    cost_score = 1.0 if model.estimated_cost_per_1k_tokens == 0.0 else max(0.1, 1.0 - model.estimated_cost_per_1k_tokens * 50.0)

                speed_score = prof.capabilities.get("response_speed", 0.7) if prof else 0.7
                if self.historical_reliability_fn:
                    rel_val = self.historical_reliability_fn(prov.provider_id, model.model_id)
                    if inspect.isawaitable(rel_val):
                        rel_val = await rel_val
                    if isinstance(rel_val, tuple):
                        rel_val = rel_val[0]
                    rel_score = float(rel_val)
                else:
                    rel_score = prof.capabilities.get("reliability", 0.8) if prof else 0.8

                # Preference boost
                override_boost = 0.0
                matched_preferences: list[str] = []
                if role_policy:
                    if prov.provider_id in getattr(role_policy, "preferred_providers", []):
                        override_boost += 0.10
                        matched_preferences.append(f"provider={prov.provider_id}")
                    if model.model_id in getattr(role_policy, "preferred_models", []):
                        override_boost += 0.10
                        matched_preferences.append(f"model={model.model_id}")
                    if (
                        model.model_developer != "unknown"
                        and model.model_developer.casefold()
                        in {value.casefold() for value in role_policy.preferred_model_developers}
                    ):
                        override_boost += 0.10
                        matched_preferences.append(f"developer={model.model_developer}")
                if preferred_capabilities:
                    matched_preferences.append("task capability preferences")

                total_score = (
                    weights["capability"] * cap_score
                    + weights["cost"] * cost_score
                    + weights["headroom"] * headroom_score
                    + weights["latency"] * speed_score
                    + weights["reliability"] * rel_score
                    + override_boost
                )

                est_cost = round((est_tokens / 1000.0) * model.estimated_cost_per_1k_tokens, 6)
                factors = [
                    FactorScore(factor="role_requirements", raw_score=cap_score, weighted_score=cap_score * weights["capability"], weight=weights["capability"], reason=f"role={canonical_role}"),
                    FactorScore(factor="task_complexity", raw_score=0.9, weighted_score=0.045, weight=0.05, reason="complexity=medium"),
                    FactorScore(factor="model_capabilities", raw_score=cap_score, weighted_score=cap_score * weights["capability"], weight=weights["capability"], reason="19-dim capability match"),
                    FactorScore(factor="provider_availability", raw_score=1.0, weighted_score=0.05, weight=0.05, reason="healthy & authenticated"),
                    FactorScore(factor="remaining_resources", raw_score=headroom_score, weighted_score=headroom_score * weights["headroom"], weight=weights["headroom"], reason="pool headroom"),
                    FactorScore(factor="estimated_consumption", raw_score=0.8, weighted_score=0.04, weight=0.05, reason=f"est_tokens={est_tokens}"),
                    FactorScore(factor="historical_performance", raw_score=rel_score, weighted_score=rel_score * weights["reliability"], weight=weights["reliability"], reason="historical reliability"),
                    FactorScore(factor="required_permissions", raw_score=1.0, weighted_score=0.05, weight=0.05, reason="read_only_auditor" if canonical_role == "reviewer" else "standard"),
                    FactorScore(factor="context_requirements", raw_score=1.0, weighted_score=0.05, weight=0.05, reason=f"ctx={model.context_window}"),
                    FactorScore(factor="project_priority", raw_score=0.8, weighted_score=0.04, weight=0.05, reason="priority=standard"),
                    FactorScore(factor="latency_sla", raw_score=speed_score, weighted_score=speed_score * weights["latency"], weight=weights["latency"], reason="response_speed"),
                    FactorScore(factor="financial_constraints", raw_score=cost_score, weighted_score=cost_score * weights["cost"], weight=weights["cost"], reason=f"tier={prov.cost_tier}"),
                    FactorScore(
                        factor="user_preferences",
                        raw_score=1.0 if matched_preferences else 0.0,
                        weighted_score=override_boost,
                        weight=0.10,
                        reason=", ".join(matched_preferences) or "no matching preference",
                    ),
                ]
                scored_candidates.append(
                    (
                        total_score,
                        prov,
                        model,
                        factors,
                        est_cost,
                        pool.pool_id,
                        pool.confidence,
                    )
                )

        if not scored_candidates:
            raise NoQualifiedModelError(
                f"No qualified model for role={request.role}: {rejections}",
                rejections=rejections,
            )

        def selection_priority(candidate: tuple[float, ProviderDescriptor, DiscoveredModel, list[FactorScore], float, str, str]) -> int:
            provider_id = candidate[1].provider_id
            model_id = candidate[2].model_id
            if selection_mode == "MANUAL":
                if provider_id == preferred_provider and model_id == requested_model:
                    return 2
                if provider_id == preferred_provider:
                    return 1
            elif selection_mode == "PROVIDER_PREFERENCE" and provider_id == preferred_provider:
                return 1
            return 0

        scored_candidates.sort(
            key=lambda item: (
                bool(request.independent_of_provider and item[1].provider_id != request.independent_of_provider),
                selection_priority(item),
                item[0],
            ),
            reverse=True,
        )
        (
            best_score,
            best_prov,
            best_model,
            best_factors,
            _best_cost,
            best_pool_id,
            best_pool_confidence,
        ) = scored_candidates[0]
        fallbacks = [
            f"{p.provider_id}:{m.model_id}"
            for _, p, m, _, _, _, _ in scored_candidates[1:4]
        ]
        profile_key = ModelCapabilityProfile.make_key(
            best_prov.provider_id,
            best_model.model_id,
            best_model.model_version,
            best_model.execution_config,
        )
        decision = AssignmentDecision(
            request_id=request.request_id,
            run_id=request.run_id,
            task_id=request.task_id,
            role=request.role,
            responsibility=redact_secrets(assignment_responsibility(request)),
            selection_mode=selection_mode,
            requested_provider=preferred_provider,
            requested_model=requested_model,
            allow_fallback=allow_fallback,
            assignment_rationale=(
                f"Matched requested provider/model {preferred_provider}:{requested_model}."
                if selection_mode == "MANUAL"
                and best_prov.provider_id == preferred_provider
                and best_model.model_id == requested_model
                else (
                    f"Used fallback {best_prov.provider_id}:{best_model.model_id}; "
                    f"requested {preferred_provider}"
                    + (f":{requested_model}" if requested_model else "")
                    + " was not eligible."
                    if selection_mode != "AUTOMATIC"
                    and (best_prov.provider_id != preferred_provider or (
                        selection_mode == "MANUAL" and best_model.model_id != requested_model
                    ))
                    else (
                        f"Selected the most suitable eligible model from {preferred_provider}."
                        if selection_mode == "PROVIDER_PREFERENCE"
                        else "Selected the highest-scoring eligible provider and model."
                    )
                )
            ),
            selected_provider=best_prov.provider_id,
            selected_model=best_model.model_id,
            model_developer=best_model.model_developer,
            model_developer_confidence=best_model.model_developer_confidence,
            model_developer_source=best_model.model_developer_source,
            model_version=best_model.model_version,
            model_version_confidence=best_model.model_version_confidence,
            execution_config=best_model.execution_config,
            execution_config_confidence=best_model.execution_config_confidence,
            resource_pool_id=best_pool_id,
            resource_pool_confidence=best_pool_confidence,
            profile_key=profile_key,
            cost_tier=best_prov.cost_tier,
            total_score=round(best_score, 4),
            factor_scores=best_factors,
            fallback_candidates=fallbacks,
        )
        await self.db.record_assignment_decision(decision)
        await self.governance.record_audit_event(
            action="assignment_decision",
            actor="dynamic_assignment_engine",
            project_id=request.project_id,
            provider_id=best_prov.provider_id,
            details={
                "decision_id": decision.decision_id,
                "role": request.role,
                "selection_mode": decision.selection_mode,
                "requested_provider": decision.requested_provider,
                "requested_model": decision.requested_model,
                "actual_provider": decision.selected_provider,
                "actual_model": decision.selected_model,
                "model_id": decision.selected_model,
                "model_developer": decision.model_developer,
                "model_version": decision.model_version,
                "execution_config": decision.execution_config,
                "resource_pool_id": decision.resource_pool_id,
                "assignment_rationale": decision.assignment_rationale,
                "allow_fallback": decision.allow_fallback,
                "strategy": strategy,
            },
        )
        return decision
