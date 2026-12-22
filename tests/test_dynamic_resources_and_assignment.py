"""Tests for Phase 6 (ResourceManager) and Phase 5 (DynamicAssignmentEngine)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from dagger.db import DatabaseManager
from dagger.dynamic.assignment_engine import DynamicAssignmentEngine, NoQualifiedModelError
from dagger.dynamic.capability_registry import ModelCapabilityRegistry
from dagger.dynamic.governance import GovernanceGuard
from dagger.dynamic.models import (
    AllowancePool,
    AssignmentRequest,
    DiscoveredModel,
    ModelCapabilityProfile,
    ProjectProviderPolicy,
    ProviderDescriptor,
    RolePolicy,
    SpendingLimitConfig,
)
from dagger.dynamic.provider_discovery import SimulatedProviderAdapter
from dagger.dynamic.resource_manager import ResourceConstraintError, ResourceManager


@pytest.mark.asyncio
async def test_shared_pool_critical_reserve_and_idle_reaping(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "res.db")
    await db.initialize()
    gov = GovernanceGuard(db)
    rm = ResourceManager(db, gov, critical_reserve_ratio=0.20)

    pool = AllowancePool(
        pool_id="pool:openai_chatgpt_sub",
        provider_id="codex",
        account_id="openai_chatgpt_sub",
        total_units=1000.0,
        confidence="verified",
    )
    await rm.register_pool(pool)

    # Worker reserves 800 tokens (leaves 200 = 20% critical reserve)
    r1 = await rm.reserve_resources(
        provider_id="codex",
        model_id="gpt-5",
        role="developer",
        estimated_tokens=800,
        shared_group="openai_chatgpt_sub",
    )
    # Another worker trying to take 100 from the critical reserve is blocked
    with pytest.raises(ResourceConstraintError):
        await rm.reserve_resources(
            provider_id="codex",
            model_id="o3",
            role="developer",
            estimated_tokens=100,
            shared_group="openai_chatgpt_sub",
        )

    # Critical role (orchestrator) CAN draw from the critical reserve
    r_crit = await rm.reserve_resources(
        provider_id="codex",
        model_id="gpt-5",
        role="orchestrator",
        estimated_tokens=150,
        shared_group="openai_chatgpt_sub",
        ttl_seconds=-1,  # already expired for reaping test
    )
    reaped = await rm.reap_idle_reservations(now=datetime.now(timezone.utc) + timedelta(seconds=5))
    assert any(r.reservation_id == r_crit.reservation_id for r in reaped)

    await rm.commit_usage(r1.reservation_id, actual_tokens=750)
    updated_pool = await db.get_allowance_pool("pool:openai_chatgpt_sub")
    assert updated_pool is not None
    assert updated_pool.used_units == 750.0
    assert updated_pool.reserved_units == 0.0
    await db.close()


@pytest.mark.asyncio
async def test_spending_limits_and_paid_opt_in_guard(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "spend.db")
    await db.initialize()
    gov = GovernanceGuard(db)
    rm = ResourceManager(db, gov)

    await db.upsert_spending_limit(
        SpendingLimitConfig(
            scope_type="project",
            scope_id="proj-1",
            max_usd_daily=1.0,
            max_usd_monthly=10.0,
        )
    )

    # Paid API rejected without explicit opt-in
    with pytest.raises(ResourceConstraintError, match="not authorized"):
        await rm.reserve_resources(
            provider_id="openrouter",
            model_id="openrouter/auto",
            role="developer",
            estimated_tokens=1000,
            estimated_cost_usd=0.5,
            project_id="proj-1",
            is_paid_api=True,
        )

    # Authorize paid consumption
    await gov.authorize_paid_consumption("proj-1", "openrouter", 5.0, "user opt-in")
    r1 = await rm.reserve_resources(
        provider_id="openrouter",
        model_id="openrouter/auto",
        role="developer",
        estimated_tokens=1000,
        estimated_cost_usd=0.6,
        project_id="proj-1",
        is_paid_api=True,
    )
    await rm.commit_usage(r1.reservation_id, actual_tokens=1000, actual_cost_usd=0.6)

    # Exceeding daily limit ($0.6 + $0.6 > $1.0) is blocked
    with pytest.raises(ResourceConstraintError, match="Daily spending limit exceeded"):
        await rm.reserve_resources(
            provider_id="openrouter",
            model_id="openrouter/auto",
            role="developer",
            estimated_tokens=1000,
            estimated_cost_usd=0.6,
            project_id="proj-1",
            is_paid_api=True,
        )

    overview = await rm.get_resource_overview(project_id="proj-1")
    assert len(overview.pools) >= 1

    # Health tracking & circuit breaker
    snap1 = rm.record_health("openrouter", latency_ms=120, success=False)
    assert snap1.consecutive_failures == 1
    assert snap1.healthy is True
    rm.record_health("openrouter", latency_ms=120, success=False)
    snap3 = rm.record_health("openrouter", latency_ms=120, success=False)
    assert snap3.consecutive_failures == 3
    assert snap3.healthy is False
    await db.close()


@pytest.mark.asyncio
async def test_assignment_engine_strategies_policies_and_no_silent_paid_switch(
    tmp_path: Path,
) -> None:
    db = DatabaseManager(tmp_path / "assign.db")
    await db.initialize()
    gov = GovernanceGuard(db)
    rm = ResourceManager(db, gov)
    cap_reg = ModelCapabilityRegistry(db)
    await cap_reg.seed_defaults()

    sub_prov = await SimulatedProviderAdapter(
        provider_id="codex",
        display_name="Codex",
        category="subscription_cli",
        cost_tier="flat_subscription",
        models=[
            DiscoveredModel(
                provider_id="codex",
                model_id="gpt-5",
                context_window=256000,
                cost_tier="flat_subscription",
            )
        ],
    ).discover()
    local_prov = await SimulatedProviderAdapter(
        provider_id="ollama",
        display_name="Ollama",
        category="local_inference",
        cost_tier="local_free",
        models=[
            DiscoveredModel(
                provider_id="ollama",
                model_id="qwen2.5-coder:32b",
                context_window=32768,
                cost_tier="local_free",
            )
        ],
    ).discover()
    paid_prov = await SimulatedProviderAdapter(
        provider_id="openrouter",
        display_name="OpenRouter",
        category="aggregator",
        cost_tier="metered_api",
        requires_paid_opt_in=True,
        models=[
            DiscoveredModel(
                provider_id="openrouter",
                model_id="openrouter/auto",
                context_window=128000,
                cost_tier="metered_api",
                estimated_cost_per_1k_tokens=0.005,
            )
        ],
    ).discover()
    providers = [sub_prov, local_prov, paid_prov]
    profiles = await cap_reg.list_profiles()

    engine = DynamicAssignmentEngine(db, rm, gov)

    # 1. All 6 strategies work & never silently pick paid_prov
    for strat in (
        "subscription_first",
        "local_first",
        "quality_first",
        "balanced",
        "cost_minimization",
        "latency_first",
    ):
        dec = await engine.evaluate(
            AssignmentRequest(run_id="r1", task_id=f"t-{strat}", role="developer", scheduling_strategy=strat),
            providers=providers,
            profiles=profiles,
        )
        assert dec.selected_provider != "openrouter"
        assert len(dec.factor_scores) == 13
        assert dec.responsibility
        assert dec.resource_pool_id.startswith("pool:")

    # 2. local_first picks ollama
    dec_local = await engine.evaluate(
        AssignmentRequest(run_id="r1", task_id="t-loc", role="developer", scheduling_strategy="local_first"),
        providers=providers,
        profiles=profiles,
    )
    assert dec_local.selected_provider == "ollama"

    # 3. Different models for two instances of developer via excluded_providers
    dec_dev2 = await engine.evaluate(
        AssignmentRequest(
            run_id="r1",
            task_id="t-dev2",
            role="developer",
            excluded_providers=["codex"],
        ),
        providers=providers,
        profiles=profiles,
    )
    assert dec_dev2.selected_provider == "ollama"
    assert dec_dev2.selected_model == "qwen2.5-coder:32b"

    # 4. Project restriction + RolePolicy exclusion -> NoQualifiedModelError
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(project_id="p-restricted", blocked_providers=["codex", "ollama"])
    )
    with pytest.raises(NoQualifiedModelError) as exc_info:
        await engine.evaluate(
            AssignmentRequest(run_id="r1", task_id="t-fail", role="developer", project_id="p-restricted"),
            providers=providers,
            profiles=profiles,
        )
    assert "codex" in exc_info.value.rejections
    assert "openrouter" in exc_info.value.rejections

    # 5. Unauthorized data_classification is rejected by governance
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(project_id="p-classified", data_classification_max="internal")
    )
    with pytest.raises(NoQualifiedModelError):
        await engine.evaluate(
            AssignmentRequest(
                run_id="r1",
                task_id="t-class",
                role="developer",
                project_id="p-classified",
                data_classification="restricted",
            ),
            providers=providers,
            profiles=profiles,
        )

    await db.close()


@pytest.mark.asyncio
async def test_assignment_records_provenance_and_uses_task_preferences(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "assignment-provenance.db")
    await db.initialize()
    gov = GovernanceGuard(db)
    rm = ResourceManager(db, gov)
    engine = DynamicAssignmentEngine(db, rm, gov)

    preferred_provider = ProviderDescriptor(
        provider_id="access-a",
        display_name="Access A",
        category="subscription_cli",
        auth_status="authenticated",
        models=[
            DiscoveredModel(
                provider_id="access-a",
                model_id="model-a",
                model_developer="ModelLab",
                model_developer_confidence="verified",
                model_developer_source="provider_catalog",
                model_version="v2",
                model_version_confidence="verified",
                execution_config="reasoning-high",
                execution_config_confidence="verified",
                context_window=64000,
            )
        ],
    )
    other_provider = ProviderDescriptor(
        provider_id="access-b",
        display_name="Access B",
        category="subscription_cli",
        auth_status="authenticated",
        models=[
            DiscoveredModel(
                provider_id="access-b",
                model_id="model-b",
                model_developer="OtherLab",
                model_developer_confidence="verified",
                model_developer_source="provider_catalog",
                context_window=64000,
            )
        ],
    )
    providers = [preferred_provider, other_provider]
    profiles = []
    for model in (preferred_provider.models[0], other_provider.models[0]):
        profiles.append(
            ModelCapabilityProfile(
                profile_key=ModelCapabilityProfile.make_key(
                    model.provider_id, model.model_id, model.model_version, model.execution_config
                ),
                provider_id=model.provider_id,
                model_id=model.model_id,
                model_version=model.model_version,
                execution_config=model.execution_config,
                capabilities={"code_generation": 0.9, "debugging": 0.8, "reliability": 0.9},
                confidence="verified",
                context_window=model.context_window,
            )
        )
    await db.upsert_role_policy(
        RolePolicy(
            role="developer",
            required_capabilities={"code_generation": 0.7},
            preferred_capabilities={"debugging": 1.0},
            preferred_model_developers=["modellab"],
            scheduling_strategy="balanced",
        )
    )

    decision = await engine.evaluate(
        AssignmentRequest(
            run_id="run-provenance",
            task_id="task-provenance",
            role="developer",
            responsibility="Implement and verify parser input validation.",
            required_capabilities={"code_generation": 0.75},
        ),
        providers=providers,
        profiles=profiles,
    )

    assert decision.selected_provider == "access-a"
    assert decision.role == "developer"
    assert decision.responsibility == "Implement and verify parser input validation."
    assert decision.model_developer == "ModelLab"
    assert decision.model_developer_confidence == "verified"
    assert decision.model_developer_source == "provider_catalog"
    assert decision.model_version == "v2"
    assert decision.model_version_confidence == "verified"
    assert decision.execution_config == "reasoning-high"
    assert decision.execution_config_confidence == "verified"
    assert decision.profile_key == "access-a:model-a:v2:reasoning-high"
    assert decision.resource_pool_id == "pool:access-a"
    assert decision.resource_pool_confidence == "unknown"
    assert any(score.factor == "user_preferences" for score in decision.factor_scores)
    persisted = await db.list_assignment_decisions(run_id="run-provenance")
    assert len(persisted) == 1
    assert persisted[0].model_developer == "ModelLab"
    assert persisted[0].resource_pool_id == "pool:access-a"
    await db.close()
