"""Phase 6: Centralized Resource Manager for DAGGER."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.governance import GovernanceGuard
from dagger.dynamic.models import (
    AllowancePool,
    ConsumptionForecast,
    ProviderDescriptor,
    ProviderHealthSnapshot,
    ResourceExhaustionWarning,
    ResourceOverview,
    ResourceReservation,
    SpendingLimitConfig,
)


class ResourceConstraintError(RuntimeError):
    """Raised when a resource reservation violates pool, budget, or governance constraints."""


class ResourceManager:
    """Centralized manager for shared allowance pools, reservations, spending limits, and health."""

    CRITICAL_ROLES: frozenset[str] = frozenset(
        {"orchestrator", "project_manager", "recovery", "technical_lead", "lead_architect", "planner"}
    )

    def __init__(
        self,
        db: DatabaseManager,
        governance: GovernanceGuard,
        *,
        critical_reserve_ratio: float = 0.15,
        dedup_window_seconds: int = 30,
        oversized_context_threshold: int = 180_000,
        circuit_cooldown_seconds: int = 60,
    ) -> None:
        self.db = db
        self.governance = governance
        self.critical_reserve_ratio = max(0.0, min(0.5, critical_reserve_ratio))
        self.dedup_window_seconds = dedup_window_seconds
        self.oversized_context_threshold = oversized_context_threshold
        self.circuit_cooldown_seconds = circuit_cooldown_seconds
        self._lock = asyncio.Lock()
        self._health: dict[str, ProviderHealthSnapshot] = {}
        self._circuit_opened_at: dict[str, datetime] = {}
        self._provider_groups: dict[str, str] = {}
        self._recent_prompt_hashes: dict[str, datetime] = {}
        self._reservation_meta: dict[str, dict[str, Any]] = {}
        self._spend_ledger: list[tuple[datetime, str | None, str, str, float]] = []

    async def sync_pools_from_providers(
        self, providers: list[ProviderDescriptor]
    ) -> list[AllowancePool]:
        """Register or update shared allowance pools from discovered providers."""
        synced: list[AllowancePool] = []
        seen_groups: set[str] = set()
        for provider in providers:
            group = provider.metadata.get("shared_allowance_group") or provider.provider_id
            self._provider_groups[provider.provider_id] = group
            if group in seen_groups:
                continue
            seen_groups.add(group)
            pool_id = f"pool:{group}"
            existing = await self.db.get_allowance_pool(pool_id)
            rem = provider.metadata.get("remaining_allowance")
            conf = provider.metadata.get("confidence", {}).get("remaining_allowance", "unknown")
            total = float(rem) if rem is not None else 0.0
            window_type = "unlimited" if provider.cost_tier == "local_free" else "daily"
            reset_at = (
                None
                if (rem is None or window_type == "unlimited")
                else datetime.now(timezone.utc) + timedelta(hours=24)
            )
            if existing is None:
                pool = AllowancePool(
                    pool_id=pool_id,
                    provider_id=provider.provider_id,
                    account_id=group,
                    window_type=window_type,
                    total_units=total,
                    used_units=0.0,
                    reserved_units=0.0,
                    unit_name="tokens",
                    confidence=conf,
                    reset_at=reset_at,
                )
            else:
                update_fields: dict[str, Any] = {
                    "confidence": conf,
                    "updated_at": datetime.now(timezone.utc),
                }
                if rem is not None:
                    update_fields["total_units"] = float(rem)
                pool = existing.model_copy(update=update_fields)
            if pool.window_type not in {"rolling_5h", "daily", "monthly", "unlimited", "custom"}:
                pool = pool.model_copy(update={"window_type": "unlimited"})
            synced.append(await self.db.upsert_allowance_pool(pool))
        return synced

    async def register_pool(self, pool: AllowancePool) -> AllowancePool:
        return await self.db.upsert_allowance_pool(pool)

    async def ensure_pool_for_provider(
        self, provider_id: str, shared_group: str | None = None, *, local: bool = False
    ) -> AllowancePool:
        """Return the provider's allowance pool, creating an explicitly unknown pool if needed."""
        group = shared_group or self._provider_groups.get(provider_id) or provider_id
        self._provider_groups[provider_id] = group
        pool = await self.get_pool_for_provider(provider_id, group)
        if pool is not None:
            return pool
        return await self.register_pool(
            AllowancePool(
                pool_id=f"pool:{group}",
                provider_id=provider_id,
                account_id=group,
                window_type="unlimited" if local else "daily",
                total_units=0.0,
                confidence="unknown",
            )
        )

    async def get_pool_for_provider(
        self, provider_id: str, shared_group: str | None = None
    ) -> AllowancePool | None:
        resolved_group = shared_group or self._provider_groups.get(provider_id)
        if resolved_group:
            pool = await self.db.get_allowance_pool(f"pool:{resolved_group}")
            if pool is not None:
                return pool
        pools = await self.db.list_allowance_pools()
        for p in pools:
            if p.provider_id == provider_id or p.account_id == (resolved_group or provider_id):
                return p
        return None

    async def check_and_reset_expired_windows(self) -> list[AllowancePool]:
        """Auto-reset pools whose reset_at timestamp has passed."""
        now = datetime.now(timezone.utc)
        reset_pools: list[AllowancePool] = []
        all_res = await self.db.list_resource_reservations()
        for pool in await self.db.list_allowance_pools():
            if pool.reset_at and pool.reset_at <= now:
                if pool.window_type == "rolling_5h":
                    delta = timedelta(hours=5)
                elif pool.window_type == "monthly":
                    delta = timedelta(days=30)
                else:
                    delta = timedelta(days=1)
                for res in all_res:
                    if res.pool_id == pool.pool_id and res.status == "active":
                        self._reservation_meta.pop(res.reservation_id, None)
                        await self.db.upsert_resource_reservation(
                            res.model_copy(update={"status": "expired"})
                        )
                updated = pool.model_copy(
                    update={
                        "used_units": 0.0,
                        "reserved_units": 0.0,
                        "reset_at": now + delta,
                        "updated_at": now,
                    }
                )
                reset_pools.append(await self.db.upsert_allowance_pool(updated))
        return reset_pools

    @staticmethod
    def seconds_until_reset(pool: AllowancePool) -> int | None:
        if pool.reset_at is None:
            return None
        delta = (pool.reset_at - datetime.now(timezone.utc)).total_seconds()
        return max(0, int(delta))

    @staticmethod
    def estimate_task_consumption(
        role: str, complexity: str = "medium", context_tokens: int = 8000
    ) -> tuple[int, float]:
        """Estimate (tokens, cost_usd) for a task."""
        mult = {"low": 0.6, "medium": 1.0, "high": 1.8, "critical": 2.5}.get(complexity, 1.0)
        base = 4000 if role in {"developer", "lead_architect", "researcher"} else 2500
        est_tokens = int((base + context_tokens * 0.25) * mult)
        est_cost = round((est_tokens / 1000.0) * 0.005, 6)
        return est_tokens, est_cost

    def record_health(
        self,
        provider_id: str,
        *,
        latency_ms: int = 0,
        success: bool = True,
        outage: bool = False,
    ) -> ProviderHealthSnapshot:
        prev = self._health.get(provider_id)
        streak = 0 if success else ((prev.consecutive_failures if prev else 0) + 1)
        circuit_open = outage or streak >= 3
        if circuit_open:
            self._circuit_opened_at[provider_id] = datetime.now(timezone.utc)
        elif success:
            self._circuit_opened_at.pop(provider_id, None)
        snap = ProviderHealthSnapshot(
            provider_id=provider_id,
            healthy=not circuit_open,
            latency_ms=latency_ms,
            consecutive_failures=streak,
        )
        self._health[provider_id] = snap
        return snap

    def get_health(self, provider_id: str) -> ProviderHealthSnapshot:
        snap = self._health.get(
            provider_id,
            ProviderHealthSnapshot(provider_id=provider_id, healthy=True),
        )
        if not snap.healthy and provider_id in self._circuit_opened_at:
            elapsed = (datetime.now(timezone.utc) - self._circuit_opened_at[provider_id]).total_seconds()
            if elapsed >= self.circuit_cooldown_seconds:
                self._circuit_opened_at.pop(provider_id, None)
                half_open = ProviderHealthSnapshot(
                    provider_id=provider_id,
                    healthy=True,
                    latency_ms=snap.latency_ms,
                    consecutive_failures=0,
                )
                self._health[provider_id] = half_open
                return half_open
        return snap

    async def _ensure_spend_table(self) -> None:
        conn = getattr(self.db, "_connection", None) or getattr(self.db, "_conn", None)
        if conn is not None:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dynamic_spend_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL,
                    project_id TEXT,
                    provider_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    cost_usd REAL NOT NULL,
                    reservation_id TEXT UNIQUE
                )
                """
            )
            cursor = await conn.execute("PRAGMA table_info(dynamic_spend_ledger)")
            cols = {row[1] for row in await cursor.fetchall()}
            if "reservation_id" not in cols:
                await conn.execute(
                    "ALTER TABLE dynamic_spend_ledger ADD COLUMN reservation_id TEXT"
                )
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS dynamic_spend_ledger_res_idx "
                "ON dynamic_spend_ledger(reservation_id) WHERE reservation_id IS NOT NULL"
            )
            await conn.commit()

    async def _record_spend(
        self,
        ts: datetime,
        project_id: str | None,
        provider_id: str,
        run_id: str,
        cost_usd: float,
        reservation_id: str | None = None,
    ) -> bool:
        conn = getattr(self.db, "_connection", None) or getattr(self.db, "_conn", None)
        if conn is not None:
            db_lock = getattr(self.db, "_lock", None)
            if db_lock is not None:
                async with db_lock:
                    await self._ensure_spend_table()
                    cur = await conn.execute(
                        "INSERT OR IGNORE INTO dynamic_spend_ledger "
                        "(recorded_at, project_id, provider_id, run_id, cost_usd, reservation_id) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (ts.isoformat(), project_id, provider_id, run_id, float(cost_usd), reservation_id),
                    )
                    await conn.commit()
                    if cur.rowcount == 0:
                        return False
            else:
                await self._ensure_spend_table()
                cur = await conn.execute(
                    "INSERT OR IGNORE INTO dynamic_spend_ledger "
                    "(recorded_at, project_id, provider_id, run_id, cost_usd, reservation_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (ts.isoformat(), project_id, provider_id, run_id, float(cost_usd), reservation_id),
                )
                await conn.commit()
                if cur.rowcount == 0:
                    return False
        self._spend_ledger.append((ts, project_id, provider_id, run_id, cost_usd))
        return True

    async def _load_spend_rows(self) -> list[tuple[datetime, str | None, str, str, float]]:
        conn = getattr(self.db, "_connection", None) or getattr(self.db, "_conn", None)
        if conn is not None:
            db_lock = getattr(self.db, "_lock", None)
            if db_lock is not None:
                async with db_lock:
                    await self._ensure_spend_table()
                    cursor = await conn.execute(
                        "SELECT recorded_at, project_id, provider_id, run_id, cost_usd FROM dynamic_spend_ledger"
                    )
                    rows = await cursor.fetchall()
            else:
                await self._ensure_spend_table()
                cursor = await conn.execute(
                    "SELECT recorded_at, project_id, provider_id, run_id, cost_usd FROM dynamic_spend_ledger"
                )
                rows = await cursor.fetchall()
            parsed: list[tuple[datetime, str | None, str, str, float]] = []
            for r in rows:
                ts = datetime.fromisoformat(r[0])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                parsed.append((ts, r[1], r[2], r[3], float(r[4])))
            return parsed
        return list(self._spend_ledger)

    async def reserve_resources(
        self,
        *,
        provider_id: str,
        model_id: str,
        role: str,
        estimated_tokens: int,
        estimated_cost_usd: float = 0.0,
        project_id: str | None = None,
        task_id: str | None = None,
        run_id: str = "default-run",
        shared_group: str | None = None,
        is_paid_api: bool = False,
        is_critical: bool | None = None,
        prompt_hash: str | None = None,
        idempotency_key: str | None = None,
        ttl_seconds: int = 600,
    ) -> ResourceReservation:
        """Atomically reserve pool capacity and enforce spending/governance/waste rules."""
        async with self._lock:
            await self.check_and_reset_expired_windows()

            if idempotency_key:
                existing_res = next(
                    (
                        r
                        for r in await self.db.list_resource_reservations()
                        if r.status == "active" and r.idempotency_key == idempotency_key
                    ),
                    None,
                )
                if existing_res is not None:
                    return existing_res

            if estimated_tokens > self.oversized_context_threshold:
                raise ResourceConstraintError(
                    f"Oversized context request ({estimated_tokens} > {self.oversized_context_threshold})"
                )

            if prompt_hash:
                now = datetime.now(timezone.utc)
                last_seen = self._recent_prompt_hashes.get(prompt_hash)
                if last_seen and (now - last_seen).total_seconds() < self.dedup_window_seconds:
                    raise ResourceConstraintError(
                        f"Duplicate prompt reservation blocked within {self.dedup_window_seconds}s window"
                    )

            if is_paid_api:
                allowed = await self.governance.is_paid_consumption_allowed(
                    project_id or "default", provider_id
                )
                if not allowed:
                    raise ResourceConstraintError(
                        f"Paid API consumption not authorized for provider={provider_id}, project={project_id}"
                    )
                await self._enforce_spending_limits(
                    project_id,
                    estimated_cost_usd,
                    provider_id=provider_id,
                    run_id=run_id,
                )

            pool = await self.get_pool_for_provider(provider_id, shared_group)
            if pool is None:
                pool = await self.register_pool(
                    AllowancePool(
                        pool_id=f"pool:{shared_group or provider_id}",
                        provider_id=provider_id,
                        account_id=shared_group or provider_id,
                        total_units=0.0,
                        confidence="unknown",
                    )
                )

            if pool.total_units > 0:
                critical = is_critical if is_critical is not None else (role in self.CRITICAL_ROLES)
                effective_total = pool.total_units * (0.25 if pool.confidence == "unknown" else 1.0)
                reserve_floor = 0.0 if critical else (effective_total * self.critical_reserve_ratio)
                available = effective_total - pool.used_units - pool.reserved_units - reserve_floor
                if estimated_tokens > available:
                    raise ResourceConstraintError(
                        f"Insufficient pool capacity in {pool.pool_id}: requested={estimated_tokens}, available={available:.1f}"
                    )

            now = datetime.now(timezone.utc)
            res = ResourceReservation(
                reservation_id=str(uuid4()),
                pool_id=pool.pool_id,
                run_id=run_id,
                task_id=task_id,
                reserved_units=float(estimated_tokens),
                provider_id=provider_id,
                model_id=model_id,
                project_id=project_id,
                estimated_cost_usd=float(estimated_cost_usd),
                idempotency_key=idempotency_key,
                status="active",
                created_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
            await self.db.upsert_resource_reservation(res)
            await self.db.upsert_allowance_pool(
                pool.model_copy(
                    update={
                        "reserved_units": pool.reserved_units + float(estimated_tokens),
                        "updated_at": now,
                    }
                )
            )
            self._reservation_meta[res.reservation_id] = {
                "provider_id": provider_id,
                "model_id": model_id,
                "project_id": project_id,
                "run_id": run_id,
                "estimated_cost_usd": estimated_cost_usd,
            }
            if prompt_hash:
                self._recent_prompt_hashes[prompt_hash] = now
            return res

    async def commit_usage(
        self,
        reservation_id: str,
        actual_tokens: int,
        actual_cost_usd: float = 0.0,
    ) -> ResourceReservation | None:
        async with self._lock:
            all_res = await self.db.list_resource_reservations()
            res = next((r for r in all_res if r.reservation_id == reservation_id), None)
            if res is None or res.status != "active":
                return res
            now = datetime.now(timezone.utc)
            pool = await self.db.get_allowance_pool(res.pool_id)
            if pool is not None:
                new_reserved = max(0.0, pool.reserved_units - res.reserved_units)
                await self.db.upsert_allowance_pool(
                    pool.model_copy(
                        update={
                            "reserved_units": new_reserved,
                            "used_units": pool.used_units + float(actual_tokens),
                            "updated_at": now,
                        }
                    )
                )
            meta = self._reservation_meta.pop(reservation_id, {})
            if actual_cost_usd > 0:
                await self._record_spend(
                    now,
                    meta.get("project_id") or res.project_id,
                    meta.get("provider_id") or res.provider_id or "unknown",
                    meta.get("run_id") or res.run_id,
                    actual_cost_usd,
                    reservation_id=reservation_id,
                )
            return await self.db.upsert_resource_reservation(
                res.model_copy(update={"status": "consumed"})
            )

    async def release_reservation(self, reservation_id: str) -> ResourceReservation | None:
        async with self._lock:
            all_res = await self.db.list_resource_reservations()
            res = next((r for r in all_res if r.reservation_id == reservation_id), None)
            if res is None or res.status != "active":
                return res
            pool = await self.db.get_allowance_pool(res.pool_id)
            if pool is not None:
                await self.db.upsert_allowance_pool(
                    pool.model_copy(
                        update={
                            "reserved_units": max(0.0, pool.reserved_units - res.reserved_units),
                            "updated_at": datetime.now(timezone.utc),
                        }
                    )
                )
            self._reservation_meta.pop(reservation_id, None)
            return await self.db.upsert_resource_reservation(
                res.model_copy(update={"status": "released"})
            )

    async def reap_idle_reservations(self, now: datetime | None = None) -> list[ResourceReservation]:
        """Expire stale/idle active reservations whose expires_at has passed."""
        async with self._lock:
            return await self._reap_idle_reservations_locked(now=now)

    async def _reap_idle_reservations_locked(
        self, now: datetime | None = None
    ) -> list[ResourceReservation]:
        cutoff = now or datetime.now(timezone.utc)
        expired: list[ResourceReservation] = []
        for res in [r for r in await self.db.list_resource_reservations() if r.status == "active"]:
            if res.expires_at and res.expires_at <= cutoff:
                pool = await self.db.get_allowance_pool(res.pool_id)
                if pool is not None:
                    await self.db.upsert_allowance_pool(
                        pool.model_copy(
                            update={
                                "reserved_units": max(0.0, pool.reserved_units - res.reserved_units),
                                "updated_at": cutoff,
                            }
                        )
                    )
                self._reservation_meta.pop(res.reservation_id, None)
                updated = await self.db.upsert_resource_reservation(
                    res.model_copy(update={"status": "expired"})
                )
                expired.append(updated)
        return expired

    async def reconcile_reservations_on_startup(self) -> dict[str, int]:
        """Reap expired reservations, recompute pool reserved_units from SQLite, and reload metadata."""
        async with self._lock:
            expired = await self._reap_idle_reservations_locked()
            all_res = await self.db.list_resource_reservations()
            active_res = [r for r in all_res if r.status == "active"]
            reserved_by_pool: dict[str, float] = {}
            self._reservation_meta.clear()
            for r in active_res:
                reserved_by_pool[r.pool_id] = reserved_by_pool.get(r.pool_id, 0.0) + r.reserved_units
                self._reservation_meta[r.reservation_id] = {
                    "provider_id": r.provider_id or "unknown",
                    "model_id": r.model_id or "",
                    "project_id": r.project_id,
                    "run_id": r.run_id,
                    "estimated_cost_usd": r.estimated_cost_usd,
                }
            pools_reconciled = 0
            now = datetime.now(timezone.utc)
            for pool in await self.db.list_allowance_pools():
                expected = reserved_by_pool.get(pool.pool_id, 0.0)
                if abs(pool.reserved_units - expected) > 1e-6:
                    await self.db.upsert_allowance_pool(
                        pool.model_copy(update={"reserved_units": expected, "updated_at": now})
                    )
                    pools_reconciled += 1
            return {
                "expired_reaped": len(expired),
                "pools_reconciled": pools_reconciled,
                "active_reloaded": len(active_res),
            }

    async def _enforce_spending_limits(
        self,
        project_id: str | None,
        additional_cost_usd: float,
        *,
        provider_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        day_ago = now - timedelta(days=1)
        month_ago = now - timedelta(days=30)
        ledger = await self._load_spend_rows()

        # Include uncommitted reserved USD
        reserved_usd_all = sum(
            float(m.get("estimated_cost_usd", 0.0)) for m in self._reservation_meta.values()
        )
        reserved_usd_proj = sum(
            float(m.get("estimated_cost_usd", 0.0))
            for m in self._reservation_meta.values()
            if project_id is None or m.get("project_id") == project_id
        )

        # Enforce project paid_max_usd if set
        if project_id:
            policy = await self.db.get_project_provider_policy(project_id)
            if policy is not None and policy.paid_max_usd > 0:
                proj_total = (
                    sum(c for _ts, pid, _prov, _rid, c in ledger if pid == project_id)
                    + reserved_usd_proj
                )
                if (proj_total + additional_cost_usd) > policy.paid_max_usd:
                    raise ResourceConstraintError(
                        f"Project paid_max_usd exceeded ({proj_total + additional_cost_usd:.4f} > {policy.paid_max_usd:.4f})"
                    )

        scopes: list[tuple[str, str]] = [("global", "global")]
        if project_id:
            scopes.append(("project", project_id))
        if provider_id:
            scopes.append(("provider", provider_id))
        if run_id:
            scopes.append(("run", run_id))

        for scope_type, scope_id in scopes:
            limits = await self.db.get_spending_limit(scope_type, scope_id)
            if limits is None:
                continue

            def _match(pid: str | None, prov: str, rid: str) -> bool:
                if scope_type == "global":
                    return True
                if scope_type == "project":
                    return pid == scope_id
                if scope_type == "provider":
                    return prov == scope_id
                if scope_type == "run":
                    return rid == scope_id
                return False

            reserved_scope = sum(
                float(m.get("estimated_cost_usd", 0.0))
                for m in self._reservation_meta.values()
                if _match(m.get("project_id"), m.get("provider_id", ""), m.get("run_id", ""))
            )
            daily_spend = (
                sum(
                    c
                    for ts, pid, prov, rid, c in ledger
                    if ts >= day_ago and _match(pid, prov, rid)
                )
                + reserved_scope
            )
            monthly_spend = (
                sum(
                    c
                    for ts, pid, prov, rid, c in ledger
                    if ts >= month_ago and _match(pid, prov, rid)
                )
                + reserved_scope
            )
            if limits.max_usd_daily > 0 and (daily_spend + additional_cost_usd) > limits.max_usd_daily:
                raise ResourceConstraintError(
                    f"Daily spending limit exceeded for {scope_type}:{scope_id} ({daily_spend + additional_cost_usd:.4f} > {limits.max_usd_daily:.4f})"
                )
            if limits.max_usd_monthly > 0 and (monthly_spend + additional_cost_usd) > limits.max_usd_monthly:
                raise ResourceConstraintError(
                    f"Monthly spending limit exceeded for {scope_type}:{scope_id} ({monthly_spend + additional_cost_usd:.4f} > {limits.max_usd_monthly:.4f})"
                )

    async def get_resource_overview(self, project_id: str | None = None) -> ResourceOverview:
        pools = await self.db.list_allowance_pools()
        active_res = [r for r in await self.db.list_resource_reservations() if r.status == "active"]
        forecasts: list[ConsumptionForecast] = []
        warnings: list[ResourceExhaustionWarning] = []

        for pool in pools:
            util = (
                (pool.used_units + pool.reserved_units) / pool.total_units * 100.0
                if pool.total_units > 0
                else 0.0
            )
            if pool.confidence == "unknown" or pool.used_units <= 0:
                burn_rate = 0.0
                hours_left = None
            else:
                burn_rate = pool.used_units / 1.0
                rem = max(0.0, pool.total_units - pool.used_units - pool.reserved_units)
                hours_left = rem / burn_rate if burn_rate > 0 else None
            rem = max(0.0, pool.total_units - pool.used_units - pool.reserved_units)
            projected_at = (
                datetime.now(timezone.utc) + timedelta(hours=hours_left)
                if hours_left is not None and hours_left < 72
                else None
            )
            forecasts.append(
                ConsumptionForecast(
                    pool_id=pool.pool_id,
                    provider_id=pool.provider_id,
                    burn_rate_per_hour=round(burn_rate, 2),
                    estimated_hours_remaining=round(hours_left, 2) if hours_left is not None else None,
                    confidence=pool.confidence,
                )
            )
            rem_ratio = max(0.0, min(1.0, rem / pool.total_units)) if pool.total_units > 0 else 0.0
            if util >= 90.0:
                warnings.append(
                    ResourceExhaustionWarning(
                        pool_id=pool.pool_id,
                        provider_id=pool.provider_id,
                        severity="critical",
                        message=f"Pool {pool.pool_id} at {util:.1f}% utilization",
                        remaining_ratio=round(rem_ratio, 4),
                    )
                )
            elif util >= 75.0:
                warnings.append(
                    ResourceExhaustionWarning(
                        pool_id=pool.pool_id,
                        provider_id=pool.provider_id,
                        severity="warning",
                        message=f"Pool {pool.pool_id} at {util:.1f}% utilization",
                        remaining_ratio=round(rem_ratio, 4),
                    )
                )

        spending_limit = None
        if project_id and hasattr(self.db, "get_spending_limit"):
            spending_limit = await self.db.get_spending_limit("project", project_id)

        return ResourceOverview(
            pools=pools,
            health_snapshots=list(self._health.values()),
            forecasts=forecasts,
            warnings=warnings,
            reservations=active_res,
            spending_limits=spending_limit,
        )
