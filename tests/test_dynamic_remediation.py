"""Phase 10 regression tests for src/dagger/dynamic/* P0 & P1 remediations."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from dagger.dynamic.assignment_engine import DynamicAssignmentEngine
from dagger.dynamic.control_plane import DynamicControlPlane
from dagger.dynamic.failover import CONTROL_PLANE_ROLES, FailoverCoordinator, FailoverLoopExceededError
from dagger.dynamic.governance import GovernanceGuard, redact_secrets
from dagger.dynamic.models import (
    AllowancePool,
    AssignmentDecision,
    AssignmentRequest,
    AuthoritativeLease,
    DiscoveredModel,
    ExecutionCheckpoint,
    FailoverEvent,
    GovernanceAuditEvent,
    ModelCapabilityProfile,
    ProjectProviderPolicy,
    ProviderDescriptor,
    ResourceReservation,
    RolePolicy,
    SpendingLimitConfig,
)
from dagger.dynamic.provider_discovery import (
    LMStudioAdapter,
    LocalInferenceAdapter,
    OllamaAdapter,
    ProviderRegistry,
    _convert_discovery_models,
)
from dagger.dynamic.resource_manager import ResourceConstraintError, ResourceManager


class InMemoryDynamicDB:
    """Minimal async in-memory DB stub implementing dynamic persistence methods."""

    def __init__(self) -> None:
        self.providers: dict[str, ProviderDescriptor] = {}
        self.profiles: dict[str, ModelCapabilityProfile] = {}
        self.pools: dict[str, AllowancePool] = {}
        self.reservations: dict[str, ResourceReservation] = {}
        self.project_policies: dict[str, ProjectProviderPolicy] = {}
        self.role_policies: dict[str, RolePolicy] = {}
        self.spending_limits: dict[tuple[str, str], SpendingLimitConfig] = {}
        self.decisions: list[AssignmentDecision] = []
        self.failovers: list[FailoverEvent] = []
        self.checkpoints: dict[str, ExecutionCheckpoint] = {}
        self.leases: dict[str, AuthoritativeLease] = {}
        self.audit_events: list[GovernanceAuditEvent] = []
        self.outcomes: list[object] = []

    async def list_dynamic_providers(self) -> list[ProviderDescriptor]:
        return list(self.providers.values())

    async def upsert_dynamic_provider(self, desc: ProviderDescriptor) -> ProviderDescriptor:
        self.providers[desc.provider_id] = desc
        return desc

    async def list_capability_profiles(self) -> list[ModelCapabilityProfile]:
        return list(self.profiles.values())

    async def upsert_capability_profile(self, prof: ModelCapabilityProfile) -> ModelCapabilityProfile:
        self.profiles[prof.profile_key] = prof
        return prof

    async def get_allowance_pool(self, pool_id: str) -> AllowancePool | None:
        return self.pools.get(pool_id)

    async def list_allowance_pools(self) -> list[AllowancePool]:
        return list(self.pools.values())

    async def upsert_allowance_pool(self, pool: AllowancePool) -> AllowancePool:
        self.pools[pool.pool_id] = pool
        return pool

    async def list_resource_reservations(self) -> list[ResourceReservation]:
        return list(self.reservations.values())

    async def upsert_resource_reservation(self, res: ResourceReservation) -> ResourceReservation:
        self.reservations[res.reservation_id] = res
        return res

    async def get_project_provider_policy(self, project_id: str) -> ProjectProviderPolicy | None:
        return self.project_policies.get(project_id)

    async def upsert_project_provider_policy(self, policy: ProjectProviderPolicy) -> ProjectProviderPolicy:
        self.project_policies[policy.project_id] = policy
        return policy

    async def get_role_policy(self, role: str) -> RolePolicy | None:
        return self.role_policies.get(role)

    async def upsert_role_policy(self, policy: RolePolicy) -> RolePolicy:
        self.role_policies[policy.role] = policy
        return policy

    async def get_spending_limit(self, scope_type: str, scope_id: str) -> SpendingLimitConfig | None:
        return self.spending_limits.get((scope_type, scope_id))

    async def upsert_spending_limit(self, cfg: SpendingLimitConfig) -> SpendingLimitConfig:
        self.spending_limits[(cfg.scope_type, cfg.scope_id)] = cfg
        return cfg

    async def record_assignment_decision(self, decision: AssignmentDecision) -> AssignmentDecision:
        self.decisions.append(decision)
        return decision

    async def list_assignment_decisions(self, run_id: str | None = None, limit: int = 200) -> list[AssignmentDecision]:
        items = [d for d in self.decisions if run_id is None or d.run_id == run_id]
        return list(reversed(items))[:limit]

    async def record_failover_event(self, event: FailoverEvent) -> FailoverEvent:
        self.failovers.append(event)
        return event

    async def list_failover_events(
        self, run_id: str | None = None, task_id: str | None = None, limit: int = 200
    ) -> list[FailoverEvent]:
        items = [
            f
            for f in self.failovers
            if (run_id is None or f.run_id == run_id) and (task_id is None or f.task_id == task_id)
        ]
        return list(reversed(items))[:limit]

    async def save_execution_checkpoint(self, cp: ExecutionCheckpoint) -> ExecutionCheckpoint:
        self.checkpoints[cp.checkpoint_id] = cp
        return cp

    async def get_authoritative_lease(self, lease_key: str) -> AuthoritativeLease | None:
        return self.leases.get(lease_key)

    async def acquire_authoritative_lease(
        self,
        lease_key: str,
        holder_id: str,
        *,
        ttl_seconds: int = 120,
        metadata: dict | None = None,
    ) -> AuthoritativeLease:
        lease = AuthoritativeLease(
            lease_key=lease_key,
            owner_id=holder_id,
            fence_token=1,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
        )
        self.leases[lease_key] = lease
        return lease

    async def transfer_authoritative_lease(
        self,
        lease_key: str,
        *,
        from_holder_id: str,
        to_holder_id: str,
        reason: str = "",
        checkpoint_id: str | None = None,
    ) -> AuthoritativeLease:
        cur = self.leases.get(lease_key)
        if cur is None or cur.holder_id != from_holder_id:
            from dagger.dynamic.failover import LeaseConflictError
            raise LeaseConflictError(f"Cannot transfer {lease_key}: held by {cur.holder_id if cur else None}, not {from_holder_id}")
        updated = cur.model_copy(
            update={
                "holder_id": to_holder_id,
                "fence_token": cur.fence_token + 1,
                "status": "active",
            }
        )
        self.leases[lease_key] = updated
        return updated

    async def append_governance_audit_event(self, event: GovernanceAuditEvent) -> GovernanceAuditEvent:
        self.audit_events.append(event)
        return event

    async def list_governance_audit_events(self, project_id: str | None = None, limit: int = 200) -> list[GovernanceAuditEvent]:
        return [e for e in self.audit_events if project_id is None or e.project_id == project_id][:limit]

    async def list_performance_outcomes(self, limit: int = 500) -> list[object]:
        return self.outcomes[:limit]


def test_provider_registry_includes_agy_and_groq() -> None:
    reg = ProviderRegistry()
    assert reg.get("agy") is not None
    assert reg.get("groq") is not None


def test_convert_discovery_models_respects_auth_status() -> None:
    fake_res = SimpleNamespace(
        discovery_status="fallback",
        models=[SimpleNamespace(model_id="claude-sonnet-4-5", label="Claude Sonnet", available=True)],
    )
    unauthed = _convert_discovery_models(
        "claude", fake_res, cost_tier="flat_subscription", auth_status="unauthenticated"
    )
    assert len(unauthed) == 1
    assert unauthed[0].available is False

    authed = _convert_discovery_models(
        "claude", fake_res, cost_tier="flat_subscription", auth_status="authenticated"
    )
    assert authed[0].available is True


@pytest.mark.asyncio
async def test_local_adapters_never_fabricate_1m_verified_when_unreachable() -> None:
    for adapter in (
        OllamaAdapter(base_url="http://127.0.0.1:19991"),
        LMStudioAdapter(base_url="http://127.0.0.1:19992"),
        LocalInferenceAdapter(base_url="http://127.0.0.1:19993"),
    ):
        desc = await adapter.discover(timeout=0.2)
        assert desc.healthy is False
        assert desc.models == []
        assert desc.metadata.get("remaining_allowance") is None
        assert desc.metadata.get("confidence", {}).get("remaining_allowance") != "verified"


@pytest.mark.asyncio
async def test_resource_manager_concurrent_reservations_and_idempotent_commit() -> None:
    db = InMemoryDynamicDB()
    gov = GovernanceGuard(db)  # type: ignore[arg-type]
    rm = ResourceManager(db, gov)  # type: ignore[arg-type]
    await rm.register_pool(
        AllowancePool(
            pool_id="pool:codex",
            provider_id="codex",
            account_id="codex",
            total_units=10_000.0,
            confidence="verified",
        )
    )

    async def _try_reserve(i: int) -> bool:
        try:
            await rm.reserve_resources(
                provider_id="codex",
                model_id="gpt-5.6-luna",
                role="developer",
                estimated_tokens=4000,
                run_id=f"run-{i}",
            )
            return True
        except ResourceConstraintError:
            return False

    results = await asyncio.gather(*[_try_reserve(i) for i in range(10)])
    # 10k pool with 15% critical reserve = 8,500 available for developer -> at most 2x 4k
    assert sum(results) == 2

    res_list = await db.list_resource_reservations()
    first_res = res_list[0]
    await asyncio.gather(
        rm.commit_usage(first_res.reservation_id, 4000, actual_cost_usd=1.0),
        rm.commit_usage(first_res.reservation_id, 4000, actual_cost_usd=1.0),
    )
    assert len(rm._spend_ledger) == 1
    pool = await db.get_allowance_pool("pool:codex")
    assert pool is not None
    assert pool.used_units == 4000.0


@pytest.mark.asyncio
async def test_resource_manager_prompt_hash_not_poisoned_on_failure() -> None:
    db = InMemoryDynamicDB()
    gov = GovernanceGuard(db)  # type: ignore[arg-type]
    rm = ResourceManager(db, gov)  # type: ignore[arg-type]
    with pytest.raises(ResourceConstraintError):
        await rm.reserve_resources(
            provider_id="groq",
            model_id="llama-3.3-70b",
            role="developer",
            estimated_tokens=1000,
            estimated_cost_usd=0.0,
            is_paid_api=True,
            prompt_hash="abc123",
        )
    assert "abc123" not in rm._recent_prompt_hashes


@pytest.mark.asyncio
async def test_monthly_reset_rollover_and_stale_reservation_expiry() -> None:
    db = InMemoryDynamicDB()
    gov = GovernanceGuard(db)  # type: ignore[arg-type]
    rm = ResourceManager(db, gov)  # type: ignore[arg-type]
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    await rm.register_pool(
        AllowancePool(
            pool_id="pool:monthly_test",
            provider_id="codex",
            account_id="codex",
            window_type="monthly",
            total_units=10_000.0,
            used_units=4000.0,
            reserved_units=4000.0,
            confidence="verified",
            reset_at=past,
        )
    )
    await db.upsert_resource_reservation(
        ResourceReservation(
            reservation_id="stale-1",
            pool_id="pool:monthly_test",
            run_id="r1",
            reserved_units=4000.0,
            status="active",
        )
    )
    reset = await rm.check_and_reset_expired_windows()
    assert len(reset) == 1
    assert reset[0].reset_at is not None
    assert (reset[0].reset_at - datetime.now(timezone.utc)).days >= 29
    stale = (await db.list_resource_reservations())[0]
    assert stale.status == "expired"


def test_circuit_breaker_cooldown_half_open_recovery() -> None:
    db = InMemoryDynamicDB()
    gov = GovernanceGuard(db)  # type: ignore[arg-type]
    rm = ResourceManager(db, gov, circuit_cooldown_seconds=10)  # type: ignore[arg-type]
    rm.record_health("codex", success=False, outage=True)
    assert rm.get_health("codex").healthy is False
    rm._circuit_opened_at["codex"] = datetime.now(timezone.utc) - timedelta(seconds=15)
    assert rm.get_health("codex").healthy is True


@pytest.mark.asyncio
async def test_governance_revoke_and_redact_secrets() -> None:
    db = InMemoryDynamicDB()
    gov = GovernanceGuard(db)  # type: ignore[arg-type]
    await gov.authorize_paid_consumption("default", "admin", 50.0, "needed")
    revoked = await gov.revoke_paid_consumption("default", "admin", "done")
    assert revoked.paid_consumption_authorized is False
    assert "metered_api" not in revoked.allowed_cost_tiers

    assert redact_secrets("DECISION_TOKEN_7742: use pure Python stdlib") == "DECISION_TOKEN_7742: use pure Python stdlib"
    assert redact_secrets("GROQ_API_KEY=gsk_12345678901234567890") == "GROQ_API_KEY=[REDACTED]"
    assert redact_secrets("Bearer my.secret.token") == "[REDACTED]"


@pytest.mark.asyncio
async def test_control_plane_manual_reassign_governance_and_technical_lead_lease() -> None:
    db = InMemoryDynamicDB()
    cp = DynamicControlPlane(db)  # type: ignore[arg-type]
    assert "technical_lead" in CONTROL_PLANE_ROLES
    assert cp.assignment.historical_reliability_fn is not None

    with pytest.raises(ResourceConstraintError):
        await cp.manual_reassign(
            task_id="t1",
            role="developer",
            target_provider_id="openrouter",
            target_model_id="openrouter/auto",
            project_id="default",
        )

    decision, _ = await cp.manual_reassign(
        task_id="t2",
        role="technical_lead",
        target_provider_id="codex",
        target_model_id="gpt-5.6-luna",
        project_id="default",
    )
    assert decision.cost_tier == "flat_subscription"
    assert decision.responsibility == "Manual reassignment of technical_lead work for task t2."
    assert decision.model_developer == "unknown"
    assert decision.model_developer_confidence == "unknown"
    assert decision.resource_pool_id.startswith("pool:")
    lease = await db.get_authoritative_lease("default:technical_lead")
    assert lease is not None
    assert lease.owner_id == "codex:gpt-5.6-luna"


# ---------------------------------------------------------------------------
# Real-SQLite DatabaseManager Regression Tests (NEW-P0-A, KAN-P0-15, KAN-P0-13)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_real_sqlite_leadership_lease_reassign_failover_and_reclaim(tmp_path):
    from datetime import datetime, timedelta, timezone
    from dagger.db import DatabaseManager
    from dagger.dynamic.control_plane import DynamicControlPlane
    from dagger.dynamic.models import AssignmentRequest

    db_path = tmp_path / "dagger_leases.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    try:
        cp = DynamicControlPlane(db=db)
        await cp.initialize()

        # Acquire control lease
        lease = await cp.failover.acquire_control_lease(
            project_id="proj-1",
            role="orchestrator",
            holder_id="codex:gpt-5.6-luna",
            ttl_seconds=60,
        )
        assert lease.owner_id == "codex:gpt-5.6-luna"
        assert lease.holder_id == "codex:gpt-5.6-luna"
        assert lease.is_active is True

        fetched = await db.get_authoritative_lease(lease.lease_key)
        assert fetched is not None
        assert fetched.fence_token == lease.fence_token

        active_leases = await db.list_authoritative_leases(active_only=True)
        assert any(l.lease_key == lease.lease_key for l in active_leases)

        # assert_valid_lease passes for current holder, fails for stale
        await cp.failover.assert_valid_lease("proj-1", "orchestrator", "codex:gpt-5.6-luna", lease.fence_token)
        with pytest.raises(PermissionError):
            await cp.failover.assert_valid_lease("proj-1", "orchestrator", "stale-holder", lease.fence_token)

        # manual_reassign against real SQLite
        decision, _ = await cp.manual_reassign(
            run_id="run-1",
            task_id="task-1",
            role="orchestrator",
            target_provider_id="copilot",
            target_model_id="gpt-4.1",
            project_id="proj-1",
            reason="operator switch",
        )
        assert decision.selected_provider == "copilot"
        updated_lease = await db.get_authoritative_lease(lease.lease_key)
        assert updated_lease is not None
        assert updated_lease.holder_id == "copilot:gpt-4.1"
        assert updated_lease.fence_token > lease.fence_token

        # reclaim_stale_leases clears expired leases
        reclaimed = await cp.failover.reclaim_stale_leases(
            now=datetime.now(timezone.utc) + timedelta(hours=1)
        )
        assert reclaimed >= 1
        assert await db.get_authoritative_lease(lease.lease_key) is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_real_sqlite_resource_reconciliation_idempotency_and_overview(tmp_path):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from dagger.db import DatabaseManager
    from dagger.dynamic.governance import GovernanceGuard
    from dagger.dynamic.models import AllowancePool
    from dagger.dynamic.resource_manager import ResourceManager

    db_path = tmp_path / "dagger_resources.db"
    db = DatabaseManager(db_path)
    await db.initialize()
    try:
        gov = GovernanceGuard(db=db)
        rm = ResourceManager(db=db, governance=gov)
        await rm.register_pool(
            AllowancePool(
                pool_id="pool:codex",
                provider_id="codex",
                account_id="codex",
                total_units=10000.0,
                confidence="unknown",
            )
        )

        # Honest overview on zero-usage / unknown pool
        overview0 = await rm.get_resource_overview(project_id="proj-1")
        assert overview0.forecasts[0].burn_rate_per_hour == 0.0
        assert overview0.forecasts[0].estimated_hours_remaining is None

        # Idempotent reserve_resources
        r1 = await rm.reserve_resources(
            provider_id="codex",
            model_id="gpt-5.6-luna",
            role="developer",
            estimated_tokens=500,
            estimated_cost_usd=0.25,
            project_id="proj-1",
            run_id="run-1",
            idempotency_key="task-1:attempt-1",
        )
        r2 = await rm.reserve_resources(
            provider_id="codex",
            model_id="gpt-5.6-luna",
            role="developer",
            estimated_tokens=500,
            estimated_cost_usd=0.25,
            project_id="proj-1",
            run_id="run-1",
            idempotency_key="task-1:attempt-1",
        )
        assert r1.reservation_id == r2.reservation_id
        assert r1.provider_id == "codex"
        assert r1.project_id == "proj-1"

        # Simulate restart: new ResourceManager instance on same SQLite DB
        rm2 = ResourceManager(db=db, governance=gov)
        stats = await rm2.reconcile_reservations_on_startup()
        assert stats["active_reloaded"] == 1

        # Concurrent + repeated commit_usage must never double-charge
        await asyncio.gather(
            rm2.commit_usage(r1.reservation_id, actual_tokens=300, actual_cost_usd=0.15),
            rm2.commit_usage(r1.reservation_id, actual_tokens=300, actual_cost_usd=0.15),
        )
        rows = await rm2._load_spend_rows()
        assert len(rows) == 1
        assert rows[0][4] == pytest.approx(0.15)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_expanded_redact_secrets_and_db_persistence(tmp_path):
    from dagger.db import DatabaseManager
    from dagger.dynamic.governance import redact_secrets
    from dagger.schema import GraphEvent, IntakeMessage, IntakeThread, KanbanTask

    aws_key = "AKIAIOSFODNN7EXAMPLE"
    jwt_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    pem_key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
    benign = "DECISION_TOKEN_7742: use"

    scrubbed = redact_secrets(f"{aws_key} {jwt_tok} {pem_key} {benign}")
    assert aws_key not in scrubbed
    assert "eyJhbGci" not in scrubbed
    assert "BEGIN RSA PRIVATE KEY" not in scrubbed
    assert benign in scrubbed

    db = DatabaseManager(tmp_path / "dagger_redact.db")
    await db.initialize()
    try:
        await db.upsert_task(KanbanTask(task_id="k-1", title="Test", description="Test"))
        await db.upsert_intake_thread(IntakeThread(thread_id="t-1", title="Test"))
        ev = await db.upsert_event(
            GraphEvent(
                event_id="ev-1",
                run_id="run-1",
                kanban_id="k-1",
                event_type="NODE_SPAWNED",
                target_node="n-1",
                provider="codex",
                metadata={"msg": f"leaked {aws_key}"},
            )
        )
        assert aws_key not in ev.metadata["msg"]

        msg = await db.append_intake_message(
            IntakeMessage(
                message_id="m-1",
                thread_id="t-1",
                role="user",
                content=f"jwt={jwt_tok}",
            )
        )
        assert "eyJhbGci" not in msg.content
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_assign_role_cache_respects_excluded_providers(tmp_path: Path) -> None:
    from dagger.db import DatabaseManager
    from dagger.dynamic.control_plane import DynamicControlPlane
    from dagger.dynamic.models import AssignmentRequest, DiscoveredModel, ProviderDescriptor

    async with DatabaseManager(tmp_path / "assign_cache.db", seed_path=False) as db:
        cp = DynamicControlPlane(db)
        await db.upsert_dynamic_provider(
            ProviderDescriptor(
                provider_id="codex",
                display_name="Codex",
                category="subscription_cli",
                auth_status="authenticated",
                cost_tier="flat_subscription",
                models=[DiscoveredModel(provider_id="codex", model_id="gpt-5.6-luna")],
            )
        )
        await db.upsert_dynamic_provider(
            ProviderDescriptor(
                provider_id="copilot",
                display_name="Copilot",
                category="subscription_cli",
                auth_status="authenticated",
                cost_tier="flat_subscription",
                models=[DiscoveredModel(provider_id="copilot", model_id="gpt-4.1")],
            )
        )
        await cp.initialize()

        d1 = await cp.assign_role(
            AssignmentRequest(task_id="t1", run_id="r1", role="developer")
        )
        d2 = await cp.assign_role(
            AssignmentRequest(
                task_id="t1",
                run_id="r1",
                role="developer",
                excluded_providers=[d1.selected_provider],
            )
        )
        assert d2.selected_provider != d1.selected_provider
        assert d2.selected_provider in {"codex", "copilot"}
