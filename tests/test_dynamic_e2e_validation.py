"""Phase 11 End-to-End Validation Suite (15 Scenarios + Benchmark)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dagger.db import DatabaseManager
from dagger.dynamic.assignment_engine import NoQualifiedModelError
from dagger.dynamic.control_plane import DynamicControlPlane
from dagger.dynamic.failover import FailoverLoopExceededError
from dagger.dynamic.models import (
    AllowancePool,
    AssignmentRequest,
    DiscoveredModel,
    ProjectProviderPolicy,
    RolePolicy,
    SpendingLimitConfig,
)
from dagger.dynamic.provider_discovery import ProviderRegistry, SimulatedProviderAdapter
from dagger.dynamic.resource_manager import ResourceConstraintError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_dynamic_orchestration import run_benchmark


def _make_sim_registry(include_paid: bool = True, healthy_sub: bool = True) -> ProviderRegistry:
    reg = ProviderRegistry(register_defaults=False)
    reg.register(
        SimulatedProviderAdapter(
            "codex",
            "Codex CLI",
            category="subscription_cli",
            cost_tier="flat_subscription",
            healthy=healthy_sub,
            shared_allowance_group="openai_chatgpt_sub",
            models=[
                DiscoveredModel(
                    provider_id="codex",
                    model_id="gpt-5",
                    context_window=256000,
                    cost_tier="flat_subscription",
                )
            ],
        )
    )
    reg.register(
        SimulatedProviderAdapter(
            "ollama",
            "Ollama Local",
            category="local_inference",
            cost_tier="local_free",
            shared_allowance_group="local_ollama",
            models=[
                DiscoveredModel(
                    provider_id="ollama",
                    model_id="qwen2.5-coder:32b",
                    context_window=32768,
                    cost_tier="local_free",
                )
            ],
        )
    )
    if include_paid:
        reg.register(
            SimulatedProviderAdapter(
                "openrouter",
                "OpenRouter",
                category="aggregator",
                cost_tier="metered_api",
                requires_paid_opt_in=True,
                shared_allowance_group="openrouter_metered",
                models=[
                    DiscoveredModel(
                        provider_id="openrouter",
                        model_id="openrouter/auto",
                        context_window=128000,
                        cost_tier="metered_api",
                        estimated_cost_per_1k_tokens=0.005,
                    )
                ],
            )
        )
    return reg


@pytest.mark.asyncio
async def test_assignment_selection_modes_and_explicit_fallback(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "selection-modes.db")
    await db.initialize()
    cp = DynamicControlPlane(db, provider_registry=_make_sim_registry(include_paid=False))
    await cp.initialize()
    await cp.discover_providers()

    preferred = await cp.assign_role(
        AssignmentRequest(
            run_id="selection",
            task_id="provider-preference",
            role="developer",
            selection_mode="PROVIDER_PREFERENCE",
            preferred_provider="codex",
        )
    )
    assert preferred.selected_provider == "codex"
    assert preferred.selection_mode == "PROVIDER_PREFERENCE"
    assert "most suitable eligible model" in preferred.assignment_rationale

    manual = await cp.assign_role(
        AssignmentRequest(
            run_id="selection",
            task_id="manual-exact",
            role="developer",
            selection_mode="MANUAL",
            preferred_provider="codex",
            requested_model="gpt-5",
        )
    )
    assert (manual.selected_provider, manual.selected_model) == ("codex", "gpt-5")
    assert manual.assignment_rationale.startswith("Matched requested")

    with pytest.raises(NoQualifiedModelError):
        await cp.assign_role(
            AssignmentRequest(
                run_id="selection",
                task_id="manual-no-fallback",
                role="developer",
                selection_mode="MANUAL",
                preferred_provider="codex",
                requested_model="gpt-5",
                excluded_providers=["codex"],
            )
        )

    fallback = await cp.assign_role(
        AssignmentRequest(
            run_id="selection",
            task_id="preference-fallback",
            role="developer",
            selection_mode="PROVIDER_PREFERENCE",
            preferred_provider="codex",
            allow_fallback=True,
            excluded_providers=["codex"],
        )
    )
    assert fallback.selected_provider == "ollama"
    assert "fallback" in fallback.assignment_rationale


@pytest.mark.asyncio
async def test_phase11_scenarios_1_to_7(tmp_path: Path) -> None:
    """Scenarios 1-7: multi-provider, single-provider, outage, unknown usage, exhaustion, shared pool, critical reserve."""
    db = DatabaseManager(tmp_path / "e2e_1_7.db")
    await db.initialize()
    cp = DynamicControlPlane(db, provider_registry=_make_sim_registry())
    await cp.initialize()
    await cp.discover_providers()

    # 1. Multiple available providers (subscription + local + paid API)
    dec = await cp.assign_role(AssignmentRequest(run_id="r1", task_id="t1", role="developer"))
    assert dec.selected_provider in {"codex", "ollama"}
    assert dec.selected_provider != "openrouter"

    # 2. Single available provider
    dec_single = await cp.assign_role(
        AssignmentRequest(run_id="r1", task_id="t2", role="developer", excluded_providers=["codex"])
    )
    assert dec_single.selected_provider == "ollama"

    # 3. Complete provider outage -> NoQualifiedModelError
    with pytest.raises(NoQualifiedModelError):
        await cp.assign_role(
            AssignmentRequest(
                run_id="r1",
                task_id="t3",
                role="developer",
                excluded_providers=["codex", "ollama"],
            )
        )

    # 4. Unknown resource availability -> conservative scheduling
    unknown_reg = ProviderRegistry(register_defaults=False)
    unknown_reg.register(
        SimulatedProviderAdapter(
            "sim_unk",
            "Sim Unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
        )
    )
    unk_desc = (await unknown_reg.discover_all())[0]
    assert unk_desc.metadata["conservative_concurrency"] == 1
    assert unk_desc.metadata["conservative_remaining_ratio"] == 0.25

    # 5. Subscription exhaustion -> graceful failover to local without silent paid switch
    await cp.resources.register_pool(
        AllowancePool(
            pool_id="pool:openai_chatgpt_sub",
            provider_id="codex",
            account_id="openai_chatgpt_sub",
            total_units=1000.0,
            used_units=1000.0,
            confidence="verified",
        )
    )
    dec_exhausted = await cp.assign_role(
        AssignmentRequest(run_id="r1", task_id="t5", role="developer")
    )
    assert dec_exhausted.selected_provider == "ollama"

    # 6 & 7. Shared allowance pool + critical-role reserve protecting Orchestrator/PM
    await cp.resources.register_pool(
        AllowancePool(
            pool_id="pool:openai_chatgpt_sub",
            provider_id="codex",
            account_id="openai_chatgpt_sub",
            total_units=1000.0,
            used_units=0.0,
            confidence="verified",
        )
    )
    await cp.resources.reserve_resources(
        provider_id="codex",
        model_id="gpt-5",
        role="developer",
        estimated_tokens=850,
        shared_group="openai_chatgpt_sub",
    )
    with pytest.raises(ResourceConstraintError):
        await cp.resources.reserve_resources(
            provider_id="codex",
            model_id="gpt-5",
            role="developer",
            estimated_tokens=50,
            shared_group="openai_chatgpt_sub",
        )
    # Critical role (orchestrator) can still reserve from critical reserve
    crit_res = await cp.resources.reserve_resources(
        provider_id="codex",
        model_id="gpt-5",
        role="orchestrator",
        estimated_tokens=100,
        shared_group="openai_chatgpt_sub",
    )
    assert crit_res.status == "active"
    await db.close()


@pytest.mark.asyncio
async def test_phase11_scenarios_8_to_15_and_benchmark(tmp_path: Path) -> None:
    """Scenarios 8-15: Orchestrator/PM lease transfer, bounded failover, redacted checkpoint, budget/opt-in, policies, restart, benchmark."""
    db_path = tmp_path / "e2e_8_15.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    cp = DynamicControlPlane(db, provider_registry=_make_sim_registry(), max_failover_hops=2)
    await cp.initialize()
    await cp.discover_providers()

    # 8. Orchestrator reassignment + stale fencing
    lease1 = await cp.failover.acquire_control_lease("orchestrator", "proj-1", "orch-A")
    lease2 = await cp.failover.transfer_control_lease("orchestrator", "proj-1", "orch-A", "orch-B", "operator handoff")
    assert lease2.fence_token > lease1.fence_token
    assert await cp.failover.validate_lease("orchestrator", "proj-1", "orch-A", lease1.fence_token) is False
    assert await cp.failover.validate_lease("orchestrator", "proj-1", "orch-B", lease2.fence_token) is True

    # 9. Project Manager reassignment
    pm1 = await cp.failover.acquire_control_lease("project_manager", "proj-1", "pm-A")
    pm2 = await cp.failover.transfer_control_lease("project_manager", "proj-1", "pm-A", "pm-B", "operator handoff")
    assert pm2.fence_token > pm1.fence_token

    # 10 & 11. Context preservation across failover checkpoints (zero credential leaks) + bounded loop escalation
    ckpt = await cp.failover.capture_checkpoint(
        run_id="r2",
        task_id="t-fail",
        role="developer",
        agent_instance_id="dev-1",
        step_index=3,
        current_task_state="in_progress",
        completed_work=["parsed schema"],
        known_issues=["OPENAI_API_KEY=sk-proj-secret1234567890abcdef"],
        remaining_actions=["run final tests"],
    )
    assert "sk-proj-secret" not in ckpt.model_dump_json()

    # Bounded failover loop escalation
    with pytest.raises(FailoverLoopExceededError):
        for _ in range(3):
            await cp.failover.execute_failover(
                run_id="r2",
                task_id="t-loop",
                project_id="proj-1",
                role="developer",
                from_provider="codex",
                from_model="gpt-5",
                reason="provider_outage",
                candidate_selector=lambda _excl: ("ollama", "qwen2.5-coder:32b"),
            )

    # 12. Budget enforcement & explicit paid-consumption opt-in gate
    await db.upsert_spending_limit(
        SpendingLimitConfig(scope_type="project", scope_id="proj-1", max_usd_daily=2.0, max_usd_monthly=20.0)
    )
    with pytest.raises(ResourceConstraintError):
        await cp.resources.reserve_resources(
            provider_id="openrouter",
            model_id="openrouter/auto",
            role="developer",
            estimated_tokens=500,
            estimated_cost_usd=0.5,
            project_id="proj-1",
            is_paid_api=True,
        )
    await cp.governance.authorize_paid_consumption("proj-1", "openrouter", 5.0, "approved")
    paid_res = await cp.resources.reserve_resources(
        provider_id="openrouter",
        model_id="openrouter/auto",
        role="developer",
        estimated_tokens=500,
        estimated_cost_usd=0.5,
        project_id="proj-1",
        is_paid_api=True,
    )
    assert paid_res.status == "active"

    # 13 & 14. Manual overrides, preferences, exclusions, project restrictions & data classification
    await db.upsert_role_policy(RolePolicy(role="developer", scheduling_strategy="local_first"))
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(
            project_id="proj-restricted",
            blocked_providers=["openrouter"],
            data_classification_max="confidential",
        )
    )
    dec_pol = await cp.assign_role(
        AssignmentRequest(run_id="r2", task_id="t-pol", role="developer", project_id="proj-restricted")
    )
    assert dec_pol.selected_provider != "openrouter"

    # 15. Application restart and recovery on same WAL SQLite DB
    await db.close()
    db2 = DatabaseManager(db_path)
    await db2.initialize()
    cp2 = DynamicControlPlane(db2, provider_registry=_make_sim_registry())
    await cp2.initialize()
    assert len(await db2.list_dynamic_providers()) >= 2
    assert len(await db2.list_capability_profiles()) >= 2
    assert len(await db2.list_allowance_pools()) >= 2
    assert await cp2.failover.validate_lease("orchestrator", "proj-1", "orch-B", lease2.fence_token) is True
    assert await cp2.failover.get_latest_checkpoint("t-fail", "r2") is not None
    assert len(await cp2.governance.list_audit_events(limit=50)) >= 1
    await db2.close()

    # Benchmark invocation
    bench_res = await run_benchmark(tmp_path / "bench.db")
    assert bench_res["dynamic"]["task_completion_rate_pct"] == 100.0
    assert bench_res["dynamic"]["failover_recovery_rate_pct"] == 100.0
    assert bench_res["dynamic"]["metered_paid_api_cost_usd"] == 0.0
