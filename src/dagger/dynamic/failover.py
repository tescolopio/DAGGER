"""Phase 7: Automatic Failover, Redacted Checkpointing & Authoritative Leasing."""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.governance import GovernanceGuard, redact_secrets
from dagger.dynamic.models import (
    LEGACY_ROLE_ALIASES,
    AuthoritativeLease,
    ExecutionCheckpoint,
    FailoverEvent,
    FailoverReason,
    GovernanceAuditEvent,
)

CONTROL_PLANE_ROLES = frozenset({"orchestrator", "project_manager", "technical_lead"})
_CHECKPOINT_KNOWN_KEYS = frozenset(
    {
        "agent_instance_id",
        "step_index",
        "current_task_state",
        "completed_work",
        "project_context",
        "outstanding_requirements",
        "technical_decisions",
        "modified_files",
        "test_results",
        "known_issues",
        "remaining_actions",
        "extra_state",
    }
)


class FailoverError(RuntimeError):
    """Base error for failover and authoritative lease operations."""


class FailoverLoopExceededError(FailoverError):
    """Raised when failover hops exceed bounds or a duplicate failure repeats."""


class LeaseConflictError(FailoverError):
    """Raised when an authoritative control lease is held by another active controller."""


class FailoverCoordinator:
    """Coordinates redacted checkpointing, single-authoritative leasing, and bounded failover."""

    def __init__(
        self,
        db: DatabaseManager,
        governance: GovernanceGuard,
        max_failover_hops: int = 3,
    ) -> None:
        self.db = db
        self.governance = governance
        self.max_failover_hops = max(1, int(max_failover_hops))
        self._failover_lock = asyncio.Lock()

    @staticmethod
    def _lease_key(project_id: str, role: str) -> str:
        return f"{project_id}:{role}"

    # ------------------------------------------------------------------
    # Checkpoint Capture & Restore
    # ------------------------------------------------------------------

    async def capture_checkpoint(
        self,
        *,
        task_id: str,
        run_id: str,
        role: str,
        agent_instance_id: str,
        provider_id: str = "unknown",
        model_id: str = "unknown",
        step_index: int = 0,
        current_task_state: str = "",
        completed_work: list[str] | None = None,
        project_context: dict[str, Any] | None = None,
        outstanding_requirements: list[str] | None = None,
        technical_decisions: list[str] | None = None,
        modified_files: list[str] | None = None,
        test_results: dict[str, Any] | None = None,
        known_issues: list[str] | None = None,
        remaining_actions: list[str] | None = None,
        extra_state: dict[str, Any] | None = None,
    ) -> ExecutionCheckpoint:
        """Persist full handoff state after scrubbing all secrets/credentials."""
        raw_payload: dict[str, Any] = {
            "role": role,
            "agent_instance_id": agent_instance_id,
            "current_task_state": current_task_state,
            "completed_work": list(completed_work or []),
            "project_context": dict(project_context or {}),
            "outstanding_requirements": list(outstanding_requirements or []),
            "technical_decisions": list(technical_decisions or []),
            "modified_files": list(modified_files or []),
            "test_results": dict(test_results or {}),
            "known_issues": list(known_issues or []),
            "remaining_actions": list(remaining_actions or []),
        }
        if extra_state:
            raw_payload["extra_state"] = dict(extra_state)

        redacted_payload = redact_secrets(raw_payload)
        checkpoint = ExecutionCheckpoint(
            run_id=run_id,
            task_id=task_id,
            step_index=step_index,
            provider_id=provider_id,
            model_id=model_id,
            state_payload=redacted_payload,
        )
        return await self.db.save_execution_checkpoint(checkpoint)

    async def get_latest_checkpoint(
        self, task_id: str, run_id: str | None = None
    ) -> ExecutionCheckpoint | None:
        """Return the latest valid checkpoint for a task (and optional run)."""
        if run_id is not None:
            return await self.db.get_latest_checkpoint(run_id, task_id)
        rows = await self.db._read(
            """SELECT data FROM execution_checkpoints
               WHERE task_id=?
               ORDER BY created_at DESC, step_index DESC
               LIMIT 1""",
            (task_id,),
        )
        if not rows:
            return None
        return ExecutionCheckpoint.model_validate_json(rows[0][0])

    def build_resume_handoff(self, checkpoint: ExecutionCheckpoint) -> dict[str, Any]:
        """Build a clean resume handoff dictionary for a replacement agent."""
        payload = checkpoint.state_payload
        completed = list(payload.get("completed_work", []))
        remaining = list(payload.get("remaining_actions", []))
        return {
            "checkpoint_id": checkpoint.checkpoint_id,
            "run_id": checkpoint.run_id,
            "task_id": checkpoint.task_id,
            "step_index": checkpoint.step_index,
            "previous_provider_id": checkpoint.provider_id,
            "previous_model_id": checkpoint.model_id,
            "created_at": checkpoint.created_at.isoformat(),
            "role": payload.get("role", ""),
            "agent_instance_id": payload.get("agent_instance_id", ""),
            "current_task_state": payload.get("current_task_state", ""),
            "completed_work": completed,
            "project_context": payload.get("project_context", {}),
            "outstanding_requirements": list(payload.get("outstanding_requirements", [])),
            "technical_decisions": list(payload.get("technical_decisions", [])),
            "modified_files": list(payload.get("modified_files", [])),
            "test_results": payload.get("test_results", {}),
            "known_issues": list(payload.get("known_issues", [])),
            "remaining_actions": remaining,
            "resume_instructions": (
                f"Resume from checkpoint {checkpoint.checkpoint_id} (step {checkpoint.step_index}). "
                f"Do NOT duplicate {len(completed)} completed work item(s); "
                f"continue with {len(remaining)} remaining action(s)."
            ),
        }

    # ------------------------------------------------------------------
    # Single-Authoritative Orchestrator & PM Leasing
    # ------------------------------------------------------------------

    async def acquire_control_lease(
        self,
        project_id: str,
        role: str,
        holder_id: str,
        ttl_seconds: int = 120,
        metadata: dict[str, Any] | None = None,
    ) -> AuthoritativeLease:
        """Acquire an authoritative control lease for a project role."""
        lease_key = self._lease_key(project_id, role)
        lease = await self.db.acquire_authoritative_lease(
            lease_key,
            holder_id,
            ttl_seconds=ttl_seconds,
            metadata=metadata,
        )
        if lease is None:
            raise LeaseConflictError(
                f"Active authoritative lease for {lease_key} is already held by another controller"
            )
        return lease

    async def validate_lease(
        self, project_id: str, role: str, holder_id: str, fence_token: int
    ) -> bool:
        """Verify that holder_id holds the active lease with the exact fence_token."""
        lease_key = self._lease_key(project_id, role)
        rows = await self.db._read(
            "SELECT owner_id, fence_token, expires_at FROM authoritative_leases WHERE lease_key=?",
            (lease_key,),
        )
        if not rows:
            return False
        owner_id, existing_fence, expires_str = rows[0]
        expires_at = datetime.fromisoformat(expires_str.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        return (
            owner_id == holder_id
            and int(existing_fence) == fence_token
            and expires_at > now
        )

    async def assert_valid_lease(
        self, project_id: str, role: str, holder_id: str, fence_token: int
    ) -> None:
        """Raise PermissionError if the holder/fence_token does not hold an active lease."""
        if not await self.validate_lease(project_id, role, holder_id, fence_token):
            raise PermissionError(
                f"Stale or invalid leadership lease for {project_id}/{role}: "
                f"holder={holder_id}, fence_token={fence_token}"
            )

    async def reclaim_stale_leases(
        self, now: datetime | None = None, owner_prefix: str | None = None
    ) -> int:
        """Reclaim expired or dead-process leases and record an audit event if any were cleared."""
        reclaimed = await self.db.reclaim_stale_leases(now=now, owner_prefix=owner_prefix)
        if reclaimed > 0:
            await self.governance.record_audit_event(
                project_id="default",
                actor="failover_coordinator",
                action="reclaim_stale_leases",
                allowed=True,
                reason=f"Reclaimed {reclaimed} stale leadership lease(s)",
            )
        return reclaimed

    async def transfer_control_lease(
        self,
        project_id: str,
        role: str,
        from_holder_id: str,
        to_holder_id: str,
        reason: str,
        checkpoint_id: str | None = None,
        ttl_seconds: int = 120,
    ) -> AuthoritativeLease:
        """Atomically transfer leadership, advancing fence_token to fence off the old holder."""
        lease_key = self._lease_key(project_id, role)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=max(1, ttl_seconds))
        conn = await self.db._get_connection()
        async with self.db._lock:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    "SELECT owner_id, fence_token, expires_at FROM authoritative_leases WHERE lease_key=?",
                    (lease_key,),
                ) as cursor:
                    row = await cursor.fetchone()

                if row is not None:
                    existing_owner, existing_fence, existing_exp_str = row
                    existing_exp = datetime.fromisoformat(existing_exp_str.replace("Z", "+00:00"))
                    if existing_exp > now and existing_owner != from_holder_id:
                        await conn.rollback()
                        raise LeaseConflictError(
                            f"Cannot transfer {lease_key}: held by {existing_owner}, not {from_holder_id}"
                        )
                    new_fence = int(existing_fence) + 1
                else:
                    new_fence = 1

                lease = AuthoritativeLease(
                    lease_key=lease_key,
                    owner_id=to_holder_id,
                    fence_token=new_fence,
                    acquired_at=now,
                    expires_at=expires_at,
                    metadata={
                        "transferred_from": from_holder_id,
                        "reason": redact_secrets(reason),
                        "checkpoint_id": checkpoint_id,
                    },
                )
                await conn.execute(
                    """INSERT INTO authoritative_leases
                       (lease_key, owner_id, fence_token, acquired_at, expires_at, data)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(lease_key) DO UPDATE SET
                         owner_id=excluded.owner_id,
                         fence_token=excluded.fence_token,
                         acquired_at=excluded.acquired_at,
                         expires_at=excluded.expires_at,
                         data=excluded.data""",
                    (
                        lease.lease_key,
                        lease.owner_id,
                        lease.fence_token,
                        lease.acquired_at.isoformat(),
                        lease.expires_at.isoformat(),
                        lease.model_dump_json(),
                    ),
                )
                await conn.commit()
                return lease
            except BaseException:
                await conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Graceful Reassignment & Bounded Failover Loops
    # ------------------------------------------------------------------

    async def execute_failover(
        self,
        *,
        run_id: str,
        task_id: str,
        project_id: str,
        role: str,
        from_provider: str,
        from_model: str,
        reason: FailoverReason,
        candidate_selector: Callable[[set[tuple[str, str]]], Any],
        checkpoint_payload: dict[str, Any] | None = None,
        max_hops: int | None = None,
        from_holder_id: str | None = None,
        error_detail: str = "",
    ) -> FailoverEvent:
        """Execute bounded failover: check loops, capture redacted checkpoint, select candidate, transfer lease."""
        async with self._failover_lock:
            return await self._execute_failover_locked(
                run_id=run_id,
                task_id=task_id,
                project_id=project_id,
                role=role,
                from_provider=from_provider,
                from_model=from_model,
                reason=reason,
                candidate_selector=candidate_selector,
                checkpoint_payload=checkpoint_payload,
                max_hops=max_hops,
                from_holder_id=from_holder_id,
                error_detail=error_detail,
            )

    async def _execute_failover_locked(
        self,
        *,
        run_id: str,
        task_id: str,
        project_id: str,
        role: str,
        from_provider: str,
        from_model: str,
        reason: FailoverReason,
        candidate_selector: Callable[[set[tuple[str, str]]], Any],
        checkpoint_payload: dict[str, Any] | None = None,
        max_hops: int | None = None,
        from_holder_id: str | None = None,
        error_detail: str = "",
    ) -> FailoverEvent:
        hop_limit = max(1, int(max_hops)) if max_hops is not None else self.max_failover_hops
        prior_events = await self.list_failover_history(run_id=run_id, task_id=task_id, limit=100)

        # Invariant #3: Bounded failover hops
        if len(prior_events) >= hop_limit:
            await self.governance.record_audit_event(
                project_id=project_id,
                actor=f"failover:{role}",
                action="failover_escalated",
                provider_id=from_provider,
                allowed=False,
                reason=f"Exceeded max failover hops ({hop_limit}) for task {task_id}",
                details={"run_id": run_id, "task_id": task_id, "reason": reason},
            )
            raise FailoverLoopExceededError(
                f"Failover hop limit ({hop_limit}) exceeded for run={run_id}, task={task_id}"
            )

        # Invariant #3: Duplicate-failure fail-fast escalation
        for ev in prior_events:
            if (ev.from_provider, ev.from_model, ev.reason) == (from_provider, from_model, reason):
                await self.governance.record_audit_event(
                    project_id=project_id,
                    actor=f"failover:{role}",
                    action="failover_duplicate_escalated",
                    provider_id=from_provider,
                    allowed=False,
                    reason=f"Duplicate failure ({from_provider}/{from_model}, {reason}) escalated fail-fast",
                    details={"run_id": run_id, "task_id": task_id},
                )
                raise FailoverLoopExceededError(
                    f"Duplicate failure ({from_provider}/{from_model}, {reason}) for task={task_id}"
                )

        # Capture redacted checkpoint BEFORE reassignment
        raw_cp = dict(checkpoint_payload or {})
        cp_kwargs: dict[str, Any] = {}
        extra_cp: dict[str, Any] = dict(raw_cp.get("extra_state") or {})
        for k, v in raw_cp.items():
            if k in _CHECKPOINT_KNOWN_KEYS:
                if k != "extra_state":
                    cp_kwargs[k] = v
            elif k not in {"task_id", "run_id", "role", "provider_id", "model_id"}:
                extra_cp[k] = v
        cp_kwargs.setdefault("agent_instance_id", from_holder_id or f"{from_provider}:{from_model}")
        if extra_cp:
            cp_kwargs["extra_state"] = extra_cp
        checkpoint = await self.capture_checkpoint(
            task_id=task_id,
            run_id=run_id,
            role=role,
            provider_id=from_provider,
            model_id=from_model,
            **cp_kwargs,
        )

        excluded_pairs: set[tuple[str, str]] = {(from_provider, from_model)}
        for ev in prior_events:
            excluded_pairs.add((ev.from_provider, ev.from_model))

        selected = candidate_selector(excluded_pairs)
        if inspect.isawaitable(selected):
            selected = await selected

        if selected is None:
            await self.governance.record_audit_event(
                project_id=project_id,
                actor=f"failover:{role}",
                action="failover_no_candidate",
                provider_id=from_provider,
                allowed=False,
                reason=f"No qualified failover candidate for {role} ({reason})",
                details={"run_id": run_id, "task_id": task_id},
            )
            raise FailoverError(f"No qualified failover candidate available for task={task_id}")

        if len(selected) == 3:
            to_provider, to_model, execution_method = selected
        else:
            to_provider, to_model = selected[0], selected[1]
            execution_method = "default"

        # Atomic leadership handoff for control-plane roles (including legacy aliases)
        normalized_role = LEGACY_ROLE_ALIASES.get(role, role)
        if normalized_role in CONTROL_PLANE_ROLES:
            old_holder = from_holder_id
            if not old_holder:
                existing_lease = await self.db.get_authoritative_lease(
                    self._lease_key(project_id, normalized_role)
                )
                old_holder = (
                    existing_lease.holder_id
                    if existing_lease and existing_lease.is_active
                    else f"{from_provider}:{from_model}"
                )
            new_holder = f"{to_provider}:{to_model}"
            await self.transfer_control_lease(
                project_id=project_id,
                role=normalized_role,
                from_holder_id=old_holder,
                to_holder_id=new_holder,
                reason=reason,
                checkpoint_id=checkpoint.checkpoint_id,
            )

        event = FailoverEvent(
            run_id=run_id,
            task_id=task_id,
            from_provider=from_provider,
            from_model=from_model,
            to_provider=to_provider,
            to_model=to_model,
            reason=reason,
            error_detail=redact_secrets(error_detail),
        )
        await self.db.record_failover_event(event)
        await self.governance.record_audit_event(
            project_id=project_id,
            actor=f"failover:{role}",
            action="failover_executed",
            provider_id=to_provider,
            allowed=True,
            reason=f"Failover {from_provider}/{from_model} -> {to_provider}/{to_model} ({reason})",
            details={
                "run_id": run_id,
                "task_id": task_id,
                "checkpoint_id": checkpoint.checkpoint_id,
                "execution_method": execution_method,
            },
        )
        return event

    async def list_failover_history(
        self,
        run_id: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
    ) -> list[FailoverEvent]:
        """List persisted failover events filtered by run_id and/or task_id."""
        bounded = max(1, min(limit, 1000))
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        if task_id is not None:
            clauses.append("task_id=?")
            params.append(task_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(bounded)
        rows = await self.db._read(
            f"SELECT data FROM failover_events {where} ORDER BY occurred_at DESC LIMIT ?",
            tuple(params),
        )
        return [FailoverEvent.model_validate_json(r[0]) for r in rows]
