"""Tests for dynamic orchestration DB migrations, CRUD, leases, and governance."""

from pathlib import Path

import pytest

from dagger.db import DatabaseManager
from dagger.dynamic import (
    CAPABILITY_DIMENSIONS,
    LEGACY_ROLE_ALIASES,
    STANDARD_ROLES,
    AllowancePool,
    AssignmentDecision,
    AssignmentOutcomeRecord,
    ExecutionCheckpoint,
    FailoverEvent,
    GovernanceGuard,
    ModelCapabilityProfile,
    ProjectProviderPolicy,
    ProviderDescriptor,
    ResourceReservation,
    RolePolicy,
    SpendingLimitConfig,
    redact_secrets,
)


@pytest.mark.asyncio
async def test_wal_mode_and_idempotent_migrations(tmp_path: Path) -> None:
    db_path = tmp_path / "dynamic.db"
    db = DatabaseManager(db_path, seed_path=False)
    await db.initialize()
    try:
        rows = await db._read("PRAGMA journal_mode")
        assert rows[0][0].lower() == "wal"

        fk_rows = await db._read("PRAGMA foreign_keys")
        assert fk_rows[0][0] == 1

        # Re-running dynamic migrations is idempotent
        conn = await db._get_connection()
        await db._run_dynamic_migrations(conn)
        await conn.commit()

        mig_rows = await db._read("SELECT version FROM schema_migrations")
        assert ("dynamic_v1",) in mig_rows
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_constants_and_crud_round_trips(tmp_path: Path) -> None:
    assert len(CAPABILITY_DIMENSIONS) == 19
    assert len(STANDARD_ROLES) == 12
    assert LEGACY_ROLE_ALIASES["planner"] == "project_manager"
    assert LEGACY_ROLE_ALIASES["worker"] == "developer"
    assert LEGACY_ROLE_ALIASES["auditor"] == "reviewer"

    db_path = tmp_path / "crud.db"
    async with DatabaseManager(db_path, seed_path=False) as db:
        provider = ProviderDescriptor(
            provider_id="claude-cli",
            display_name="Claude CLI",
            category="subscription_cli",
            cost_tier="flat_subscription",
            auth_status="authenticated",
        )
        await db.upsert_dynamic_provider(provider)
        got_provider = await db.get_dynamic_provider("claude-cli")
        assert got_provider is not None
        assert got_provider.display_name == "Claude CLI"
        assert len(await db.list_dynamic_providers()) == 1

        key = ModelCapabilityProfile.make_key("claude-cli", "claude-sonnet-4")
        profile = ModelCapabilityProfile(
            profile_key=key,
            provider_id="claude-cli",
            model_id="claude-sonnet-4",
            capabilities={"code_generation": 0.92, "debugging": 0.9},
            confidence="verified",
            sample_count=5,
            context_window=200000,
        )
        await db.upsert_capability_profile(profile)
        got_profile = await db.get_capability_profile(key)
        assert got_profile is not None
        assert got_profile.capabilities["code_generation"] == 0.92
        assert len(await db.list_capability_profiles("claude-cli")) == 1

        role_policy = RolePolicy(
            role="developer",
            required_capabilities={"code_generation": 0.7},
            scheduling_strategy="subscription_first",
        )
        await db.upsert_role_policy(role_policy)
        got_policy = await db.get_role_policy("developer")
        assert got_policy is not None
        assert got_policy.scheduling_strategy == "subscription_first"

        pool = AllowancePool(
            pool_id="pool-claude",
            provider_id="claude-cli",
            total_units=1000.0,
            used_units=100.0,
        )
        await db.upsert_allowance_pool(pool)
        got_pool = await db.get_allowance_pool("pool-claude")
        assert got_pool is not None
        assert got_pool.total_units == 1000.0

        res = ResourceReservation(
            reservation_id="res-1",
            pool_id="pool-claude",
            run_id="run-1",
            reserved_units=50.0,
        )
        await db.upsert_resource_reservation(res)
        assert len(await db.list_resource_reservations(pool_id="pool-claude")) == 1

        limit = SpendingLimitConfig(
            scope_type="project",
            scope_id="proj-1",
            max_usd_daily=10.0,
            max_usd_monthly=100.0,
        )
        await db.upsert_spending_limit(limit)
        got_limit = await db.get_spending_limit("project", "proj-1")
        assert got_limit is not None
        assert got_limit.max_usd_daily == 10.0

        ckpt = ExecutionCheckpoint(
            run_id="run-1",
            task_id="task-1",
            step_index=2,
            provider_id="claude-cli",
            model_id="claude-sonnet-4",
            state_payload={"cursor": "abc"},
        )
        await db.save_execution_checkpoint(ckpt)
        got_ckpt = await db.get_latest_checkpoint("run-1", "task-1")
        assert got_ckpt is not None
        assert got_ckpt.step_index == 2

        fo = FailoverEvent(
            run_id="run-1",
            task_id="task-1",
            from_provider="claude-cli",
            from_model="claude-sonnet-4",
            to_provider="codex-cli",
            to_model="gpt-5",
            reason="usage_exhaustion",
        )
        await db.record_failover_event(fo)
        assert len(await db.list_failover_events("run-1")) == 1

        dec = AssignmentDecision(
            request_id="req-1",
            run_id="run-1",
            task_id="task-1",
            role="developer",
            selected_provider="claude-cli",
            selected_model="claude-sonnet-4",
            profile_key=key,
            total_score=0.95,
        )
        await db.record_assignment_decision(dec)
        assert len(await db.list_assignment_decisions("run-1", task_id="task-1")) == 1

        out = AssignmentOutcomeRecord(
            decision_id=dec.decision_id,
            run_id="run-1",
            task_id="task-1",
            role="developer",
            provider_id="claude-cli",
            model_id="claude-sonnet-4",
            profile_key=key,
            success=True,
            latency_ms=1200,
        )
        await db.record_performance_outcome(out)
        assert len(await db.list_performance_outcomes(profile_key=key, role="developer")) == 1


@pytest.mark.asyncio
async def test_atomic_authoritative_lease_fencing(tmp_path: Path) -> None:
    db_path = tmp_path / "lease.db"
    async with DatabaseManager(db_path, seed_path=False) as db:
        lease1 = await db.acquire_authoritative_lease("orch-main", "orch-a", ttl_seconds=30)
        assert lease1 is not None
        assert lease1.fence_token == 1

        # Competing orchestrator is rejected while lease is active
        competing = await db.acquire_authoritative_lease("orch-main", "orch-b", ttl_seconds=30)
        assert competing is None

        # Stale fence token cannot renew or release
        assert await db.renew_authoritative_lease("orch-main", "orch-a", 999) is None
        assert await db.release_authoritative_lease("orch-main", "orch-b", 1) is False

        # Valid owner + token can renew
        renewed = await db.renew_authoritative_lease("orch-main", "orch-a", 1, ttl_seconds=60)
        assert renewed is not None
        assert renewed.fence_token == 1

        # Valid release frees the lease
        assert await db.release_authoritative_lease("orch-main", "orch-a", 1) is True

        # New acquirer gets fence_token=1 again after delete, or >1 on takeover
        lease2 = await db.acquire_authoritative_lease("orch-main", "orch-b", ttl_seconds=30)
        assert lease2 is not None
        assert lease2.owner_id == "orch-b"


def test_redact_secrets_nested_payloads() -> None:
    payload = {
        "prompt": "Use key sk-1234567890abcdef123456 and sk-ant-api03-abcdef123456",
        "headers": {"Authorization": "Bearer supersecrettoken123"},
        "env": [
            "OPENAI_API_KEY=sk-proj-abcdef1234567890",
            "GH=ghp_1234567890abcdefghij123456",
            "GHO=gho_1234567890abcdefghij123456",
            "GOOGLE=AIzaSyA1234567890abcdefghijklmno",
        ],
        "api_key": "raw-secret-value",
    }
    scrubbed = redact_secrets(payload)
    assert "sk-1234567890abcdef123456" not in scrubbed["prompt"]
    assert "sk-ant-api03-abcdef123456" not in scrubbed["prompt"]
    assert "supersecrettoken123" not in scrubbed["headers"]["Authorization"]
    assert scrubbed["api_key"] == "[REDACTED]"
    for item in scrubbed["env"]:
        assert "[REDACTED]" in item

    # Inline gsk_, github_pat_, tvly- tokens
    inline_scrubbed = redact_secrets(
        "groq=gsk_1234567890abcdef123456 pat=github_pat_1234567890abcdef123456 tavily=tvly-1234567890abcdef"
    )
    assert "gsk_1234567890abcdef123456" not in inline_scrubbed
    assert "github_pat_1234567890abcdef123456" not in inline_scrubbed
    assert "tvly-1234567890abcdef" not in inline_scrubbed


@pytest.mark.asyncio
async def test_governance_guard_and_restart_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "gov.db"

    async with DatabaseManager(db_path, seed_path=False) as db:
        guard = GovernanceGuard(db)

        # Paid consumption defaults to False
        assert await guard.is_paid_consumption_allowed("proj-1", "openai-api") is False
        ok, _ = await guard.is_provider_authorized("proj-1", "openai-api", "metered_api")
        assert ok is False

        # Non-metered default is allowed
        ok_sub, _ = await guard.is_provider_authorized("proj-1", "claude-cli", "flat_subscription")
        assert ok_sub is True

        # Project policy with blocked provider and data classification
        await db.upsert_project_provider_policy(
            ProjectProviderPolicy(
                project_id="proj-1",
                allowed_providers=["claude-cli", "openai-api"],
                blocked_providers=["bad-provider"],
                data_classification_max="internal",
            )
        )
        ok_blocked, _ = await guard.is_provider_authorized("proj-1", "bad-provider", "flat_subscription")
        assert ok_blocked is False
        ok_class, _ = await guard.is_provider_authorized(
            "proj-1", "claude-cli", "flat_subscription", data_classification="restricted"
        )
        assert ok_class is False
        ok_unknown_class, _ = await guard.is_provider_authorized(
            "proj-1", "claude-cli", "flat_subscription", data_classification="top_secret_unknown"
        )
        assert ok_unknown_class is False

        # Role-only filtering on list_performance_outcomes
        from dagger.dynamic.models import AssignmentOutcomeRecord

        await db.record_performance_outcome(
            AssignmentOutcomeRecord(
                decision_id="d1",
                run_id="r1",
                task_id="t1",
                role="developer",
                provider_id="p1",
                model_id="m1",
                profile_key="p1/m1",
                success=True,
            )
        )
        await db.record_performance_outcome(
            AssignmentOutcomeRecord(
                decision_id="d2",
                run_id="r1",
                task_id="t2",
                role="auditor",
                provider_id="p1",
                model_id="m1",
                profile_key="p1/m1",
                success=True,
            )
        )
        dev_outcomes = await db.list_performance_outcomes(role="developer")
        assert len(dev_outcomes) == 1
        assert dev_outcomes[0].role == "developer"

        # Explicit paid authorization
        await guard.authorize_paid_consumption(
            "proj-1",
            authorized_by="admin",
            max_usd=25.0,
            reason="Approved with key sk-1234567890abcdef123456",
        )
        assert await guard.is_paid_consumption_allowed("proj-1", "openai-api") is True

    # Reopen DB to verify audit log persistence across restart
    async with DatabaseManager(db_path, seed_path=False) as db2:
        guard2 = GovernanceGuard(db2)
        assert await guard2.is_paid_consumption_allowed("proj-1", "openai-api") is True
        events = await guard2.list_audit_events("proj-1")
        assert len(events) >= 1
        assert "sk-1234567890abcdef123456" not in events[-1].reason
        assert "[REDACTED]" in events[-1].reason
