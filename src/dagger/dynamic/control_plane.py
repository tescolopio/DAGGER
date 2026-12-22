"""Unified DynamicControlPlane facade for DAGGER's Dynamic Orchestration & Resource Management."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.analytics import PerformanceAnalytics
from dagger.dynamic.assignment_engine import DynamicAssignmentEngine
from dagger.dynamic.capability_registry import ModelCapabilityRegistry
from dagger.dynamic.failover import CONTROL_PLANE_ROLES, FailoverCoordinator
from dagger.dynamic.governance import GovernanceGuard, redact_secrets
from dagger.dynamic.models import (
    LEGACY_ROLE_ALIASES,
    AssignmentDecision,
    AssignmentOutcomeRecord,
    AssignmentRequest,
    FailoverEvent,
    ModelCapabilityProfile,
    ProviderDescriptor,
    assignment_responsibility,
)
from dagger.dynamic.provider_discovery import ProviderRegistry
from dagger.dynamic.resource_manager import ResourceConstraintError, ResourceManager


class DynamicControlPlane:
    """Facade coordinating discovery, capabilities, resources, assignment, failover, and analytics."""

    def __init__(
        self,
        db: DatabaseManager,
        provider_registry: ProviderRegistry | None = None,
        max_failover_hops: int = 3,
    ) -> None:
        self.db = db
        self.governance = GovernanceGuard(db)
        self.providers = provider_registry or ProviderRegistry()
        self.capabilities = ModelCapabilityRegistry(db)
        self.resources = ResourceManager(db, self.governance)
        self.analytics = PerformanceAnalytics(db)
        self.assignment = DynamicAssignmentEngine(
            db,
            self.resources,
            self.governance,
            historical_reliability_fn=self.analytics.get_model_reliability_score,
        )
        self.failover = FailoverCoordinator(db, self.governance, max_failover_hops=max_failover_hops)
        self._assign_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Seed default capability profiles and sync persisted providers & allowance pools."""
        await self.capabilities.seed_defaults()
        persisted = await self.db.list_dynamic_providers()
        if persisted:
            await self.capabilities.ensure_profiles_for_providers(persisted)
            await self.resources.sync_pools_from_providers(persisted)
        await self.failover.reclaim_stale_leases()
        await self.resources.reconcile_reservations_on_startup()

    async def discover_providers(self) -> list[ProviderDescriptor]:
        """Run provider discovery, persist descriptors, ensure capability profiles, and sync pools."""
        discovered = await self.providers.discover_and_persist(self.db)
        await self.capabilities.ensure_profiles_for_providers(discovered)
        await self.resources.sync_pools_from_providers(discovered)
        return discovered

    async def assign_role(self, request: AssignmentRequest) -> AssignmentDecision:
        """Evaluate and persist a 12-factor dynamic assignment decision."""
        async with self._assign_lock:
            existing = await self.db.list_assignment_decisions(run_id=request.run_id)
            prior = next(
                (d for d in existing if d.task_id == request.task_id and d.role == request.role),
                None,
            )
            if prior is not None and prior.selected_provider not in (request.excluded_providers or []):
                expected_profile_key = ModelCapabilityProfile.make_key(
                    prior.selected_provider,
                    prior.selected_model,
                    prior.model_version,
                    prior.execution_config,
                )
                if (
                    prior.responsibility == assignment_responsibility(request)
                    and prior.resource_pool_id != "unknown"
                    and prior.profile_key == expected_profile_key
                ):
                    return prior
            providers = await self.db.list_dynamic_providers()
            profiles = await self.db.list_capability_profiles()
            return await self.assignment.evaluate(
                request,
                providers=providers,
                profiles=profiles,
            )

    async def manual_reassign(
        self,
        *,
        task_id: str,
        role: str,
        target_provider_id: str,
        target_model_id: str,
        project_id: str = "default",
        run_id: str = "manual",
        reason: str = "Manual operator reassignment",
        operator: str = "user",
        responsibility: str = "",
    ) -> tuple[AssignmentDecision, FailoverEvent | None]:
        """Manually reassign a task/role to a specific provider & model with audit + failover record."""
        providers = await self.db.list_dynamic_providers()
        target_prov = next((p for p in providers if p.provider_id == target_provider_id), None)
        if target_prov is not None:
            cost_tier = target_prov.cost_tier
        elif target_provider_id in {"groq", "openrouter", "api"}:
            cost_tier = "metered_api"
        elif target_provider_id in {"ollama", "lmstudio", "local"}:
            cost_tier = "local_free"
        else:
            cost_tier = "flat_subscription"

        allowed, auth_reason = await self.governance.is_provider_authorized(
            project_id, target_provider_id, cost_tier
        )
        if not allowed:
            await self.governance.record_audit_event(
                action="manual_reassign",
                actor=operator,
                project_id=project_id,
                provider_id=target_provider_id,
                allowed=False,
                reason=auth_reason,
                details={"task_id": task_id, "role": role, "target_model_id": target_model_id},
            )
            raise ResourceConstraintError(auth_reason)

        prior_decisions = [
            d for d in await self.db.list_assignment_decisions(run_id=run_id) if d.task_id == task_id
        ]
        prior = max(prior_decisions, key=lambda d: d.decided_at) if prior_decisions else None

        target_model = next(
            (
                model
                for model in (target_prov.models if target_prov else [])
                if model.model_id == target_model_id
            ),
            None,
        )
        model_version = target_model.model_version if target_model else "default"
        execution_config = target_model.execution_config if target_model else "default"
        profile_key = ModelCapabilityProfile.make_key(
            target_provider_id,
            target_model_id,
            model_version,
            execution_config,
        )
        resource_pool = await self.resources.ensure_pool_for_provider(
            target_provider_id,
            target_prov.metadata.get("shared_allowance_group") if target_prov else None,
            local=cost_tier == "local_free",
        )
        decision = AssignmentDecision(
            request_id=f"manual:{task_id}",
            run_id=run_id,
            task_id=task_id,
            role=role,
            responsibility=redact_secrets(
                responsibility.strip()
                or f"Manual reassignment of {role} work for task {task_id}."
            ),
            selected_provider=target_provider_id,
            selected_model=target_model_id,
            model_developer=target_model.model_developer if target_model else "unknown",
            model_developer_confidence=(
                target_model.model_developer_confidence if target_model else "unknown"
            ),
            model_developer_source=(
                target_model.model_developer_source if target_model else "unknown"
            ),
            model_version=model_version,
            model_version_confidence=(
                target_model.model_version_confidence if target_model else "unknown"
            ),
            execution_config=execution_config,
            execution_config_confidence=(
                target_model.execution_config_confidence if target_model else "unknown"
            ),
            resource_pool_id=resource_pool.pool_id,
            resource_pool_confidence=resource_pool.confidence,
            profile_key=profile_key,
            cost_tier=cost_tier,
            total_score=1.0,
            factor_scores=[],
            fallback_candidates=[],
        )
        await self.db.record_assignment_decision(decision)

        normalized_role = LEGACY_ROLE_ALIASES.get(role, role)
        if normalized_role in CONTROL_PLANE_ROLES:
            new_holder = f"{target_provider_id}:{target_model_id}"
            cp = await self.failover.capture_checkpoint(
                run_id=run_id,
                task_id=task_id,
                role=normalized_role,
                agent_instance_id=new_holder,
                provider_id=target_provider_id,
                model_id=target_model_id,
                extra_state={"manual_reassign": True, "reason": reason},
            )
            lease_key = self.failover._lease_key(project_id, normalized_role)
            existing_lease = await self.db.get_authoritative_lease(lease_key)
            if existing_lease and existing_lease.is_active:
                await self.failover.transfer_control_lease(
                    project_id=project_id,
                    role=normalized_role,
                    from_holder_id=existing_lease.holder_id,
                    to_holder_id=new_holder,
                    reason="manual_override",
                    checkpoint_id=cp.checkpoint_id,
                )
            else:
                await self.failover.acquire_control_lease(
                    project_id=project_id,
                    role=normalized_role,
                    holder_id=new_holder,
                )

        failover_event: FailoverEvent | None = None
        if prior is not None:
            failover_event = FailoverEvent(
                run_id=run_id,
                task_id=task_id,
                from_provider=prior.selected_provider,
                from_model=prior.selected_model,
                to_provider=target_provider_id,
                to_model=target_model_id,
                reason="manual_override",
            )
            await self.db.record_failover_event(failover_event)

        await self.governance.record_audit_event(
            action="manual_reassign",
            actor=operator,
            project_id=project_id,
            provider_id=target_provider_id,
            details={
                "task_id": task_id,
                "role": role,
                "target_model_id": target_model_id,
                "reason": reason,
            },
        )
        return decision, failover_event

    async def record_validated_outcome(
        self, outcome: AssignmentOutcomeRecord
    ) -> AssignmentOutcomeRecord:
        """Record an independently validated outcome and refine capability profiles."""

        async def _validated_refiner(rec: AssignmentOutcomeRecord) -> None:
            await self.capabilities.refine_from_outcome(rec, independently_validated=True)

        return await self.analytics.record_outcome(
            outcome,
            independently_validated=True,
            capability_refiner=_validated_refiner,
        )
