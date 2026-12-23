"""Additive migrations and transactional persistence for DAGGER Project Lifecycle Management."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import aiosqlite

from .project_schema import (
    ChangeRequest,
    DeploymentProfile,
    DiscoveryAnswerInput,
    DiscoveryQuestion,
    DiscoveryTurn,
    KnowledgeItem,
    PlanVersion,
    RequirementCoverageRecord,
    ProjectAuditEvent,
    ProjectAIGenerationProvenance,
    ProjectAIMode,
    ProjectLifecycleStatus,
    ProjectOverviewSummary,
    ProjectPlanSnapshot,
    ProjectRecord,
    ReviewerAssuranceLevel,
    ReviewRevisionEvidence,
    SemanticCorrectionExecution,
    SemanticReview,
    SemanticReviewFinding,
    ProjectSetupSession,
    ReleaseRecord,
    SchedulingStrategy,
    SprintRecord,
    SprintStatus,
    UserDecisionItem,
    WorkItem,
)
from .project_security import redact_payload
from .project_review import SemanticReviewStoreMixin
from .schema import KanbanTask


class DuplicateProjectWorkspaceError(ValueError):
    """Raised when a DAGGER project already owns the selected workspace."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _project_key(name: str) -> str:
    letters = re.sub(r"[^A-Za-z0-9]+", "", name).upper()
    return (letters[:3] or "PRJ").ljust(2, "X")


async def run_project_lifecycle_migrations(connection: aiosqlite.Connection) -> None:
    """Idempotently create project lifecycle tables and record migration."""
    await connection.execute("PRAGMA journal_mode=WAL")
    await connection.execute("PRAGMA foreign_keys=ON")
    await connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY NOT NULL,
            applied_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS identity_principals (
            principal_id TEXT PRIMARY KEY NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('human', 'agent')),
            username TEXT UNIQUE,
            display_name TEXT NOT NULL,
            password_digest TEXT,
            instance_owner INTEGER NOT NULL DEFAULT 0 CHECK (instance_owner IN (0, 1)),
            created_at TEXT NOT NULL,
            disabled_at TEXT
        );
        CREATE TABLE IF NOT EXISTS identity_sessions (
            session_digest TEXT PRIMARY KEY NOT NULL,
            principal_id TEXT NOT NULL REFERENCES identity_principals(principal_id),
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS identity_sessions_principal_idx
            ON identity_sessions(principal_id, expires_at);
        CREATE TABLE IF NOT EXISTS identity_credentials (
            credential_id TEXT PRIMARY KEY NOT NULL,
            principal_id TEXT NOT NULL REFERENCES identity_principals(principal_id),
            credential_type TEXT NOT NULL CHECK (credential_type IN ('agent_api')),
            secret_digest TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT
        );
        CREATE TABLE IF NOT EXISTS project_memberships (
            project_id TEXT NOT NULL,
            principal_id TEXT NOT NULL REFERENCES identity_principals(principal_id),
            role TEXT NOT NULL,
            granted_by TEXT NOT NULL REFERENCES identity_principals(principal_id),
            created_at TEXT NOT NULL,
            PRIMARY KEY (project_id, principal_id)
        );
        CREATE INDEX IF NOT EXISTS project_memberships_principal_idx
            ON project_memberships(principal_id, project_id);
        CREATE TABLE IF NOT EXISTS identity_invitations (
            invite_digest TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL,
            username TEXT NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL,
            invited_by TEXT NOT NULL REFERENCES identity_principals(principal_id),
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            accepted_at TEXT
        );
        CREATE INDEX IF NOT EXISTS identity_invitations_project_idx
            ON identity_invitations(project_id, expires_at);
        CREATE TABLE IF NOT EXISTS identity_audit_events (
            event_id TEXT PRIMARY KEY NOT NULL,
            actor_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            project_id TEXT,
            created_at TEXT NOT NULL,
            details TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS identity_audit_subject_idx
            ON identity_audit_events(subject_id, created_at);
        CREATE TABLE IF NOT EXISTS projects (
            project_id TEXT PRIMARY KEY NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS project_setup_sessions (
            session_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            active INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS setup_sessions_project_idx
            ON project_setup_sessions(project_id, active);
        CREATE TABLE IF NOT EXISTS discovery_turns (
            turn_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            session_id TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS discovery_turns_project_idx
            ON discovery_turns(project_id, turn_index);
        CREATE TABLE IF NOT EXISTS discovery_questions (
            question_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            session_id TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS discovery_questions_project_idx
            ON discovery_questions(project_id, turn_index);
        CREATE TABLE IF NOT EXISTS project_knowledge_items (
            knowledge_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            ref_code TEXT NOT NULL,
            kind TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS knowledge_project_kind_idx
            ON project_knowledge_items(project_id, kind);
        CREATE TABLE IF NOT EXISTS project_releases (
            release_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS project_sprints (
            sprint_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            sequence_number INTEGER NOT NULL,
            status TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS sprints_project_seq_idx
            ON project_sprints(project_id, sequence_number);
        CREATE TABLE IF NOT EXISTS project_work_items (
            work_item_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            ref_code TEXT NOT NULL,
            item_type TEXT NOT NULL,
            sprint_id TEXT,
            status TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS work_items_project_idx
            ON project_work_items(project_id, item_type, status);
        CREATE TABLE IF NOT EXISTS project_plan_versions (
            plan_version_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            version_number INTEGER NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS plan_versions_project_idx
            ON project_plan_versions(project_id, version_number);
        CREATE TABLE IF NOT EXISTS user_decision_items (
            decision_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS decisions_project_status_idx
            ON user_decision_items(project_id, status);
        CREATE TABLE IF NOT EXISTS project_change_requests (
            change_request_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            status TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS project_audit_events (
            event_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            created_at TEXT NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS project_audit_idx
            ON project_audit_events(project_id, created_at);
        """
    )
    await connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        ("project_lifecycle_v1", _now_iso()),
    )
    await connection.executescript(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS plan_versions_identity_project_idx
            ON project_plan_versions(plan_version_id, project_id);
        CREATE TABLE IF NOT EXISTS semantic_reviews (
            review_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL REFERENCES projects(project_id),
            plan_version_id TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            data TEXT NOT NULL,
            UNIQUE(review_id, project_id),
            FOREIGN KEY(plan_version_id, project_id) REFERENCES project_plan_versions(plan_version_id, project_id)
        );
        CREATE INDEX IF NOT EXISTS semantic_reviews_plan_idx
            ON semantic_reviews(project_id, plan_version_id, created_at);
        CREATE TABLE IF NOT EXISTS semantic_review_evidence (
            review_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL,
            data TEXT NOT NULL,
            FOREIGN KEY(review_id, project_id) REFERENCES semantic_reviews(review_id, project_id)
        );
        CREATE TABLE IF NOT EXISTS semantic_review_findings (
            finding_id TEXT PRIMARY KEY NOT NULL,
            review_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            data TEXT NOT NULL,
            FOREIGN KEY(review_id, project_id) REFERENCES semantic_reviews(review_id, project_id)
        );
        CREATE INDEX IF NOT EXISTS semantic_review_findings_review_idx
            ON semantic_review_findings(project_id, review_id);
        CREATE TABLE IF NOT EXISTS semantic_review_coverage (
            review_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            requirement_id TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY(review_id, requirement_id),
            FOREIGN KEY(review_id, project_id) REFERENCES semantic_reviews(review_id, project_id)
        );
        """
    )
    await connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        ("semantic_review_v1", _now_iso()),
    )
    await connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS semantic_review_executions (
            review_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL,
            execution_id TEXT UNIQUE NOT NULL,
            content_digest TEXT NOT NULL,
            response_digest TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(review_id, project_id) REFERENCES semantic_reviews(review_id, project_id)
        );
        CREATE INDEX IF NOT EXISTS semantic_review_executions_project_idx
            ON semantic_review_executions(project_id, created_at);
        """
    )
    await connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        ("semantic_review_v2", _now_iso()),
    )
    await connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS semantic_review_requests (
            project_id TEXT NOT NULL,
            plan_version_id TEXT NOT NULL,
            request_key TEXT NOT NULL,
            review_id TEXT NOT NULL,
            PRIMARY KEY(project_id, plan_version_id, request_key),
            FOREIGN KEY(plan_version_id, project_id) REFERENCES project_plan_versions(plan_version_id, project_id),
            FOREIGN KEY(review_id, project_id) REFERENCES semantic_reviews(review_id, project_id)
        );
        """
    )
    await connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        ("semantic_review_v3", _now_iso()),
    )
    await connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS semantic_correction_executions (
            correction_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL,
            source_plan_version_id TEXT NOT NULL,
            source_review_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            findings_digest TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            data TEXT NOT NULL,
            UNIQUE(project_id, source_review_id),
            UNIQUE(project_id, request_id),
            FOREIGN KEY(source_review_id, project_id)
                REFERENCES semantic_reviews(review_id, project_id)
        );
        CREATE INDEX IF NOT EXISTS semantic_correction_recovery_idx
            ON semantic_correction_executions(status, updated_at);
        CREATE INDEX IF NOT EXISTS semantic_correction_findings_idx
            ON semantic_correction_executions(project_id, findings_digest);
        """
    )
    await connection.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        ("semantic_correction_v1", _now_iso()),
    )


class ProjectLifecycleStore(SemanticReviewStoreMixin):
    """Transactional persistence store for DAGGER project lifecycle entities."""

    def __init__(self, db_manager: Any) -> None:
        self.db = db_manager

    async def _conn(self) -> aiosqlite.Connection:
        return await self.db._get_connection()

    async def next_ref_code(self, project_id: str, prefix: str) -> str:
        conn = await self._conn()
        clean = prefix.strip().upper()
        pattern = re.compile(rf"^{re.escape(clean)}-(\d+)$")
        max_num = 0
        for table in ("project_knowledge_items", "project_work_items", "project_change_requests"):
            col = "ref_code" if table != "project_change_requests" else "data"
            async with conn.execute(
                f"SELECT {col} FROM {table} WHERE project_id = ?", (project_id,)
            ) as cursor:
                rows = await cursor.fetchall()
            for (val,) in rows:
                candidate = val if col == "ref_code" else json.loads(val).get("ref_code", "")
                m = pattern.match(str(candidate or ""))
                if m:
                    max_num = max(max_num, int(m.group(1)))
        return f"{clean}-{max_num + 1:03d}"

    async def _check_lease_fence(
        self, conn: aiosqlite.Connection, project_id: str, lease_fence_token: int | None
    ) -> None:
        async with conn.execute(
            "SELECT fence_token, expires_at FROM authoritative_leases WHERE lease_key = ?",
            (f"{project_id}:project_manager",),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return
        active_token = int(row[0])
        expires_at = datetime.fromisoformat(str(row[1]).replace("Z", "+00:00"))
        if expires_at <= datetime.now(timezone.utc):
            return
        if lease_fence_token != active_token:
            raise ValueError(
                "An active Project Manager lease requires its current fence token"
            )

    # ------------------------------------------------------------------
    # Projects & Setup Sessions
    # ------------------------------------------------------------------

    async def create_project(
        self,
        name: str,
        *,
        description: str = "",
        workspace_path: str = "",
        setup_mode: str = "guided_discovery",
        ai_mode: ProjectAIMode = "AI_DRIVEN",
        experience_level: str = "intermediate",
        scheduling_strategy: SchedulingStrategy = "milestone_based",
        deployment_profile: DeploymentProfile = "HIGH_ASSURANCE",
        create_setup: bool = True,
    ) -> tuple[ProjectRecord, ProjectSetupSession | None, KanbanTask | None]:
        project = ProjectRecord(
            name=name,
            description=description,
            workspace_path=workspace_path,
            setup_mode=setup_mode,  # type: ignore[arg-type]
            ai_mode=ai_mode,
            deployment_profile=deployment_profile,
            lifecycle_status="Discovery" if create_setup else "Created",
            experience_level=experience_level,  # type: ignore[arg-type]
            scheduling_strategy=scheduling_strategy,
        )
        setup_session: ProjectSetupSession | None = None
        setup_task: KanbanTask | None = None

        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                if workspace_path:
                    workspace = Path(workspace_path).expanduser().resolve()
                    async with conn.execute(
                        "SELECT data FROM projects WHERE data IS NOT NULL"
                    ) as cursor:
                        project_rows = await cursor.fetchall()
                    for row in project_rows:
                        existing = ProjectRecord.model_validate_json(row[0])
                        if (
                            existing.workspace_path
                            and Path(existing.workspace_path).expanduser().resolve()
                            == workspace
                        ):
                            raise DuplicateProjectWorkspaceError(
                                f"A DAGGER project already exists for workspace {workspace}"
                            )
                await conn.execute(
                    "INSERT INTO projects (project_id, updated_at, data) VALUES (?, ?, ?)",
                    (project.project_id, project.updated_at.isoformat(), project.model_dump_json()),
                )
                if create_setup:
                    ref_code = f"{_project_key(name)}-001"
                    setup_task = KanbanTask(
                        title=f"Project Setup — {project.name}",
                        description=f"Guided project setup & discovery for {project.name}. Non-executable setup card.",
                        status="Planning",
                        project_id=project.project_id,
                        work_item_type="project_setup",
                        ref_code=ref_code,
                        lifecycle_column="Discovery",
                        development_authorized=False,
                        auto_promote=False,
                    )
                    setup_session = ProjectSetupSession(
                        project_id=project.project_id,
                        setup_task_id=ref_code,
                        kanban_task_id=setup_task.task_id,
                        setup_mode=project.setup_mode,
                        lifecycle_status="Discovery",
                        experience_level=project.experience_level,
                        development_authorized=False,
                        active=True,
                    )
                    await conn.execute(
                        "INSERT INTO kanban_tasks (task_id, run_id, data) VALUES (?, ?, ?)",
                        (setup_task.task_id, setup_task.run_id, setup_task.model_dump_json()),
                    )
                    await conn.execute(
                        "INSERT INTO project_setup_sessions (session_id, project_id, active, updated_at, data) VALUES (?, ?, ?, ?, ?)",
                        (
                            setup_session.session_id,
                            project.project_id,
                            1,
                            setup_session.updated_at.isoformat(),
                            setup_session.model_dump_json(),
                        ),
                    )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return project, setup_session, setup_task

    async def get_project(self, project_id: str) -> ProjectRecord | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM projects WHERE project_id = ?", (project_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return ProjectRecord.model_validate_json(row[0]) if row else None

    async def _require_project_governance_actor(
        self, conn: aiosqlite.Connection, project_id: str, actor_id: str
    ) -> str:
        async with conn.execute(
            "SELECT m.role, p.kind FROM project_memberships m "
            "JOIN identity_principals p ON p.principal_id = m.principal_id "
            "WHERE m.project_id = ? AND m.principal_id = ? AND p.disabled_at IS NULL",
            (project_id, actor_id),
        ) as cursor:
            membership = await cursor.fetchone()
        if membership is None or membership[1] != "human" or membership[0] not in {
            "project_owner", "administrator"
        }:
            raise ValueError("Project Owner or Administrator authority is required")
        return membership[0]

    async def _write_audit_event(
        self,
        conn: aiosqlite.Connection,
        project_id: str,
        actor_id: str,
        event_type: str,
        summary: str,
        details: dict[str, Any],
    ) -> ProjectAuditEvent:
        redacted_details, _ = redact_payload(details)
        event = ProjectAuditEvent(
            project_id=project_id,
            actor=actor_id,
            event_type=event_type,
            summary=summary,
            details=redacted_details if isinstance(redacted_details, dict) else {},
        )
        await conn.execute(
            "INSERT INTO project_audit_events (event_id, project_id, created_at, data) VALUES (?, ?, ?, ?)",
            (event.event_id, project_id, event.created_at.isoformat(), event.model_dump_json()),
        )
        return event

    async def update_reviewer_assurance(
        self, project_id: str, required_level: ReviewerAssuranceLevel, actor_id: str
    ) -> ProjectRecord:
        levels: tuple[ReviewerAssuranceLevel, ...] = (
            "IR-0", "IR-1", "IR-2", "IR-3", "IR-4", "IR-5"
        )
        if required_level not in levels:
            raise ValueError("Invalid reviewer assurance level")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM projects WHERE project_id = ?", (project_id,)
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Project not found")
                current = ProjectRecord.model_validate_json(row[0])
                role = await self._require_project_governance_actor(
                    conn, project_id, actor_id
                )
                if (
                    levels.index(required_level)
                    < levels.index(current.required_reviewer_independence)
                    and role != "project_owner"
                ):
                    raise ValueError("Only the Project Owner can reduce the assurance requirement")
                now = datetime.now(timezone.utc)
                updated = current.model_copy(
                    update={
                        "required_reviewer_independence": required_level,
                        "assurance_policy_revision": current.assurance_policy_revision + 1,
                        "assurance_policy_updated_by": actor_id,
                        "updated_at": now,
                    }
                )
                event = ProjectAuditEvent(
                    project_id=project_id,
                    actor=actor_id,
                    event_type="REVIEW_ASSURANCE_POLICY_UPDATED",
                    summary="Reviewer independence requirement updated",
                    details={
                        "previous_level": current.required_reviewer_independence,
                        "required_level": required_level,
                        "revision": updated.assurance_policy_revision,
                    },
                    created_at=now,
                )
                await conn.execute(
                    "UPDATE projects SET updated_at = ?, data = ? WHERE project_id = ?",
                    (now.isoformat(), updated.model_dump_json(), project_id),
                )
                await conn.execute(
                    "INSERT INTO project_audit_events (event_id, project_id, created_at, data) "
                    "VALUES (?, ?, ?, ?)",
                    (event.event_id, project_id, now.isoformat(), event.model_dump_json()),
                )
                await self._invalidate_stale_reviews(
                    conn, project_id, "review_assurance_policy_updated"
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return updated

    async def list_projects(self) -> list[ProjectRecord]:
        conn = await self._conn()
        async with conn.execute("SELECT data FROM projects ORDER BY updated_at DESC") as cursor:
            rows = await cursor.fetchall()
        return [ProjectRecord.model_validate_json(r[0]) for r in rows]

    async def get_active_setup(self, project_id: str) -> ProjectSetupSession | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_setup_sessions WHERE project_id = ? AND active = 1 ORDER BY updated_at DESC LIMIT 1",
            (project_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return ProjectSetupSession.model_validate_json(row[0]) if row else None

    async def create_or_reopen_setup(
        self, project_id: str, *, reopen: bool = False
    ) -> ProjectSetupSession:
        project = await self.get_project(project_id)
        if project is None:
            raise ValueError(f"Project {project_id} not found")
        active = await self.get_active_setup(project_id)
        if active is not None:
            if not reopen:
                raise ValueError(f"Active setup session already exists for project {project_id}")
            return active

        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_setup_sessions WHERE project_id = ? ORDER BY updated_at DESC LIMIT 1",
            (project_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is not None and reopen:
            prev = ProjectSetupSession.model_validate_json(row[0])
            session = prev.model_copy(
                update={
                    "active": True,
                    "reopened_count": prev.reopened_count + 1,
                    "lifecycle_status": "Discovery",
                    "updated_at": datetime.now(timezone.utc),
                }
            )
            async with self.db._lock:
                await conn.execute(
                    "UPDATE project_setup_sessions SET active = 1, updated_at = ?, data = ? WHERE session_id = ?",
                    (session.updated_at.isoformat(), session.model_dump_json(), session.session_id),
                )
                await conn.commit()
            return session

        session = ProjectSetupSession(
            project_id=project_id,
            setup_task_id=f"{_project_key(project.name)}-001",
            setup_mode=project.setup_mode,
            lifecycle_status="Discovery",
            experience_level=project.experience_level,
            active=True,
        )
        async with self.db._lock:
            await conn.execute(
                "INSERT INTO project_setup_sessions (session_id, project_id, active, updated_at, data) VALUES (?, ?, ?, ?, ?)",
                (session.session_id, project_id, 1, session.updated_at.isoformat(), session.model_dump_json()),
            )
            await conn.commit()
        return session

    async def update_setup_status(
        self, project_id: str, status: ProjectLifecycleStatus
    ) -> ProjectSetupSession:
        project = await self.get_project(project_id)
        session = await self.get_active_setup(project_id)
        if project is None or session is None:
            raise ValueError(f"Active setup session not found for project {project_id}")
        now = datetime.now(timezone.utc)
        is_active = status not in ("Completed", "Cancelled")
        updated_session = session.model_copy(
            update={"lifecycle_status": status, "active": is_active, "updated_at": now}
        )
        updated_project = project.model_copy(
            update={"lifecycle_status": status, "updated_at": now}
        )
        task = (
            await self.db.get_task(session.kanban_task_id)
            if session.kanban_task_id
            else None
        )
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN")
            try:
                await conn.execute(
                    "UPDATE project_setup_sessions SET active = ?, updated_at = ?, data = ? WHERE session_id = ?",
                    (1 if is_active else 0, now.isoformat(), updated_session.model_dump_json(), session.session_id),
                )
                await conn.execute(
                    "UPDATE projects SET updated_at = ?, data = ? WHERE project_id = ?",
                    (now.isoformat(), updated_project.model_dump_json(), project_id),
                )
                if task is not None:
                    synced = task.model_copy(
                        update={"lifecycle_column": status, "updated_at": now}
                    )
                    await conn.execute(
                        "UPDATE kanban_tasks SET data = ? WHERE task_id = ?",
                        (synced.model_dump_json(), task.task_id),
                    )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return updated_session

    # ------------------------------------------------------------------
    # Discovery & Knowledge Model
    # ------------------------------------------------------------------

    async def save_discovery_turn(self, turn: DiscoveryTurn) -> DiscoveryTurn:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT 1 FROM discovery_turns WHERE project_id = ? AND turn_index = ? AND turn_id != ?",
                    (turn.project_id, turn.turn_index, turn.turn_id),
                ) as cursor:
                    collision = await cursor.fetchone()
                if collision:
                    async with conn.execute(
                        "SELECT MAX(turn_index) FROM ("
                        "SELECT turn_index FROM discovery_turns WHERE project_id = ? UNION ALL "
                        "SELECT turn_index FROM discovery_questions WHERE project_id = ?)",
                        (turn.project_id, turn.project_id),
                    ) as cursor:
                        row = await cursor.fetchone()
                    index = (row[0] or 0) + 1
                    turn = turn.model_copy(update={
                        "turn_index": index,
                        "questions": [q.model_copy(update={"turn_index": index}) for q in turn.questions],
                    })
                await conn.execute(
                    "INSERT OR REPLACE INTO discovery_turns (turn_id, project_id, session_id, turn_index, created_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        turn.turn_id,
                        turn.project_id,
                        turn.session_id,
                        turn.turn_index,
                        turn.created_at.isoformat(),
                        turn.model_dump_json(),
                    ),
                )
                for q in turn.questions:
                    await conn.execute(
                        "INSERT OR REPLACE INTO discovery_questions (question_id, project_id, session_id, turn_index, created_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            q.question_id,
                            q.project_id,
                            q.session_id,
                            q.turn_index,
                            q.created_at.isoformat(),
                            q.model_dump_json(),
                        ),
                    )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return turn

    async def list_discovery_turns(self, project_id: str) -> list[DiscoveryTurn]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM discovery_turns WHERE project_id = ? ORDER BY turn_index ASC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        questions = {
            question.question_id: question
            for question in await self.list_discovery_questions(project_id)
        }
        turns = [DiscoveryTurn.model_validate_json(r[0]) for r in rows]
        return [
            turn.model_copy(update={
                "questions": [questions.get(question.question_id, question) for question in turn.questions]
            })
            for turn in turns
        ]

    async def list_discovery_questions(self, project_id: str) -> list[DiscoveryQuestion]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM discovery_questions WHERE project_id = ? ORDER BY turn_index ASC, created_at ASC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [DiscoveryQuestion.model_validate_json(r[0]) for r in rows]

    async def submit_discovery_answers(
        self, project_id: str, answers: list[DiscoveryAnswerInput]
    ) -> list[DiscoveryQuestion]:
        conn = await self._conn()
        now = datetime.now(timezone.utc)
        updated: list[DiscoveryQuestion] = []
        async with self.db._lock:
            await conn.execute("BEGIN")
            try:
                for ans in answers:
                    async with conn.execute(
                        "SELECT data FROM discovery_questions WHERE question_id = ? AND project_id = ?",
                        (ans.question_id, project_id),
                    ) as cursor:
                        row = await cursor.fetchone()
                    if row is None:
                        raise ValueError(f"DiscoveryQuestion {ans.question_id} not found")
                    q = DiscoveryQuestion.model_validate_json(row[0])
                    q_upd = q.model_copy(
                        update={
                            "disposition": ans.disposition,
                            "answer_value": ans.answer_value,
                            "answer_notes": ans.answer_notes,
                            "delegated_to": ans.delegated_to,
                            "answered_at": now,
                        }
                    )
                    await conn.execute(
                        "UPDATE discovery_questions SET data = ? WHERE question_id = ?",
                        (q_upd.model_dump_json(), q_upd.question_id),
                    )
                    async with conn.execute(
                        "SELECT data FROM discovery_turns "
                        "WHERE project_id = ? AND session_id = ? AND turn_index = ?",
                        (project_id, q.session_id, q.turn_index),
                    ) as cursor:
                        turn_row = await cursor.fetchone()
                    if turn_row is not None:
                        turn = DiscoveryTurn.model_validate_json(turn_row[0])
                        updated_turn = turn.model_copy(
                            update={
                                "questions": [
                                    q_upd if turn_question.question_id == q_upd.question_id else turn_question
                                    for turn_question in turn.questions
                                ]
                            }
                        )
                        await conn.execute(
                            "UPDATE discovery_turns SET data = ? "
                            "WHERE project_id = ? AND session_id = ? AND turn_index = ?",
                            (updated_turn.model_dump_json(), project_id, q.session_id, q.turn_index),
                        )
                    updated.append(q_upd)
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return updated

    async def edit_discovery_answer(
        self,
        project_id: str,
        question_id: str,
        answer_input: DiscoveryAnswerInput,
        *,
        invalidate_question_ids: list[str] | None = None,
        invalidation_reason: str = "Upstream discovery answer edited",
    ) -> tuple[DiscoveryQuestion, list[DiscoveryQuestion]]:
        updated_list = await self.submit_discovery_answers(project_id, [answer_input])
        edited = updated_list[0]
        invalidated: list[DiscoveryQuestion] = []
        if invalidate_question_ids:
            conn = await self._conn()
            async with self.db._lock:
                for qid in invalidate_question_ids:
                    async with conn.execute(
                        "SELECT data FROM discovery_questions WHERE question_id = ? AND project_id = ?",
                        (qid, project_id),
                    ) as cursor:
                        row = await cursor.fetchone()
                    if row is not None:
                        q = DiscoveryQuestion.model_validate_json(row[0])
                        q_inv = q.model_copy(
                            update={
                                "invalidated_by": question_id,
                                "invalidation_reason": invalidation_reason,
                                "disposition": "revisited",
                            }
                        )
                        await conn.execute(
                            "UPDATE discovery_questions SET data = ? WHERE question_id = ?",
                            (q_inv.model_dump_json(), q_inv.question_id),
                        )
                        invalidated.append(q_inv)
                await conn.commit()
        return edited, invalidated

    async def upsert_knowledge_item(self, item: KnowledgeItem) -> KnowledgeItem:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT project_id, data FROM project_knowledge_items WHERE knowledge_id = ?",
                    (item.knowledge_id,),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is not None and row[0] != item.project_id:
                    raise ValueError("KnowledgeItem identity belongs to another project")
                to_save = item
                if row is not None:
                    prev = KnowledgeItem.model_validate_json(row[1])
                    history = list(prev.revision_history) + [{
                        "revision": prev.revision, "title": prev.title, "provenance": prev.provenance,
                        "validation_status": prev.validation_status, "updated_at": prev.updated_at.isoformat(),
                    }]
                    to_save = item.model_copy(update={
                        "revision": prev.revision + 1, "revision_history": history,
                        "updated_at": datetime.now(timezone.utc),
                    })
                await conn.execute(
                    "INSERT OR REPLACE INTO project_knowledge_items (knowledge_id, project_id, ref_code, kind, updated_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                    (to_save.knowledge_id, to_save.project_id, to_save.ref_code, to_save.kind,
                     to_save.updated_at.isoformat(), to_save.model_dump_json()),
                )
                await self._invalidate_stale_reviews(conn, item.project_id, "upsert_knowledge_item")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return to_save

    async def list_knowledge_items(
        self, project_id: str, *, kind: str | None = None
    ) -> list[KnowledgeItem]:
        conn = await self._conn()
        if kind:
            sql = "SELECT data FROM project_knowledge_items WHERE project_id = ? AND kind = ? ORDER BY ref_code ASC"
            params: tuple[Any, ...] = (project_id, kind)
        else:
            sql = "SELECT data FROM project_knowledge_items WHERE project_id = ? ORDER BY ref_code ASC"
            params = (project_id,)
        async with conn.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
        return [KnowledgeItem.model_validate_json(r[0]) for r in rows]

    # ------------------------------------------------------------------
    # Releases, Sprints & Work Items
    # ------------------------------------------------------------------

    async def upsert_release(self, release: ReleaseRecord) -> ReleaseRecord:
        conn = await self._conn()
        async with self.db._lock:
            async with conn.execute(
                "SELECT project_id FROM project_releases WHERE release_id = ?",
                (release.release_id,),
            ) as cursor:
                existing = await cursor.fetchone()
            if existing is not None and existing[0] != release.project_id:
                raise ValueError("Release identity belongs to another project")
            await conn.execute(
                "INSERT OR REPLACE INTO project_releases (release_id, project_id, updated_at, data) VALUES (?, ?, ?, ?)",
                (release.release_id, release.project_id, release.updated_at.isoformat(), release.model_dump_json()),
            )
            await conn.commit()
        return release

    async def list_releases(self, project_id: str) -> list[ReleaseRecord]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_releases WHERE project_id = ? ORDER BY updated_at ASC, release_id ASC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [ReleaseRecord.model_validate_json(r[0]) for r in rows]

    async def upsert_sprint(self, sprint: SprintRecord) -> SprintRecord:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT project_id FROM project_sprints WHERE sprint_id = ?", (sprint.sprint_id,)
                ) as cursor:
                    existing = await cursor.fetchone()
                if existing is not None and existing[0] != sprint.project_id:
                    raise ValueError("Sprint identity belongs to another project")
                await conn.execute(
                    "INSERT OR REPLACE INTO project_sprints (sprint_id, project_id, sequence_number, status, updated_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                    (sprint.sprint_id, sprint.project_id, sprint.sequence_number, sprint.status,
                     sprint.updated_at.isoformat(), sprint.model_dump_json()),
                )
                await self._invalidate_stale_reviews(conn, sprint.project_id, "upsert_sprint")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return sprint

    async def get_sprint(self, sprint_id: str) -> SprintRecord | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_sprints WHERE sprint_id = ?", (sprint_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return SprintRecord.model_validate_json(row[0]) if row else None

    async def list_sprints(self, project_id: str) -> list[SprintRecord]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_sprints WHERE project_id = ? ORDER BY sequence_number ASC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [SprintRecord.model_validate_json(r[0]) for r in rows]

    async def reorder_sprints(self, project_id: str, sprint_ids: list[str]) -> list[SprintRecord]:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM project_sprints WHERE project_id = ?", (project_id,)
                ) as cursor:
                    rows = await cursor.fetchall()
                sprints = {
                    sprint.sprint_id: sprint
                    for sprint in (SprintRecord.model_validate_json(row[0]) for row in rows)
                }
                if len(sprint_ids) != len(set(sprint_ids)) or set(sprint_ids) != set(sprints):
                    raise ValueError("Reorder must include every project sprint exactly once")
                if any(sprint.approved or sprint.status != "Draft" for sprint in sprints.values()):
                    raise ValueError("Approved or active sprint commitments cannot be reordered")
                now = datetime.now(timezone.utc)
                for idx, sid in enumerate(sprint_ids):
                    upd = sprints[sid].model_copy(update={"sequence_number": idx, "updated_at": now})
                    await conn.execute(
                        "UPDATE project_sprints SET sequence_number = ?, updated_at = ?, data = ? "
                        "WHERE sprint_id = ? AND project_id = ?",
                        (idx, now.isoformat(), upd.model_dump_json(), sid, project_id),
                    )
                await self._invalidate_stale_reviews(conn, project_id, "reorder_sprints")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return await self.list_sprints(project_id)

    @staticmethod
    def _require_editable_sprint(sprint: SprintRecord) -> None:
        if sprint.approved or sprint.status != "Draft":
            raise ValueError("Approved or active sprint commitments cannot be changed")

    async def move_work_item_sprint(
        self, project_id: str, work_item_id: str, target_sprint_id: str | None
    ) -> WorkItem:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM project_work_items WHERE work_item_id = ? AND project_id = ?",
                    (work_item_id, project_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Work item not found")
                item = WorkItem.model_validate_json(row[0])

                async with conn.execute(
                    "SELECT data FROM project_sprints WHERE project_id = ?", (project_id,)
                ) as cursor:
                    rows = await cursor.fetchall()
                sprints = {
                    sprint.sprint_id: sprint
                    for sprint in (SprintRecord.model_validate_json(result[0]) for result in rows)
                }
                if target_sprint_id is not None and target_sprint_id not in sprints:
                    raise ValueError("Target sprint not found")

                source_ids = {
                    sprint.sprint_id for sprint in sprints.values()
                    if work_item_id in sprint.work_item_ids
                }
                if item.sprint_id is not None:
                    if item.sprint_id not in sprints:
                        raise ValueError("Reconcile inconsistent sprint membership before moving work")
                    source_ids.add(item.sprint_id)
                affected_ids = source_ids | ({target_sprint_id} if target_sprint_id else set())
                for sprint_id in affected_ids:
                    self._require_editable_sprint(sprints[sprint_id])
                if (
                    item.sprint_id == target_sprint_id
                    and source_ids == ({target_sprint_id} if target_sprint_id else set())
                    and (
                        target_sprint_id is None
                        or work_item_id in sprints[target_sprint_id].work_item_ids
                    )
                ):
                    await conn.commit()
                    return item

                now = datetime.now(timezone.utc)
                updated_item = item.model_copy(
                    update={"sprint_id": target_sprint_id, "updated_at": now}
                )
                await conn.execute(
                    "UPDATE project_work_items SET sprint_id = ?, updated_at = ?, data = ? "
                    "WHERE work_item_id = ? AND project_id = ?",
                    (target_sprint_id, now.isoformat(), updated_item.model_dump_json(),
                     work_item_id, project_id),
                )
                for sprint_id in affected_ids:
                    sprint = sprints[sprint_id]
                    members = [member for member in sprint.work_item_ids if member != work_item_id]
                    if sprint_id == target_sprint_id:
                        members.append(work_item_id)
                    updated_sprint = sprint.model_copy(
                        update={"work_item_ids": members, "updated_at": now}
                    )
                    await conn.execute(
                        "UPDATE project_sprints SET updated_at = ?, data = ? "
                        "WHERE sprint_id = ? AND project_id = ?",
                        (now.isoformat(), updated_sprint.model_dump_json(), sprint_id, project_id),
                    )
                await self._invalidate_stale_reviews(conn, project_id, "move_work_item_sprint")
                await conn.commit()
                return updated_item
            except BaseException:
                await conn.rollback()
                raise

    async def split_sprint(
        self, project_id: str, sprint_id: str, new_name: str, work_item_ids: list[str]
    ) -> tuple[SprintRecord, SprintRecord]:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM project_sprints WHERE sprint_id = ? AND project_id = ?",
                    (sprint_id, project_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Sprint not found")
                sprint = SprintRecord.model_validate_json(row[0])
                self._require_editable_sprint(sprint)

                async with conn.execute(
                    "SELECT data FROM project_work_items WHERE project_id = ?", (project_id,)
                ) as cursor:
                    item_rows = await cursor.fetchall()
                items = {
                    item.work_item_id: item
                    for item in (WorkItem.model_validate_json(result[0]) for result in item_rows)
                }
                members = set(sprint.work_item_ids)
                members.update(
                    item.work_item_id for item in items.values() if item.sprint_id == sprint_id
                )
                requested_ids = set(work_item_ids)
                if len(work_item_ids) != len(requested_ids):
                    raise ValueError("Split cannot contain duplicate work items")
                if not requested_ids.issubset(members):
                    raise ValueError("Split items must belong to the source sprint")
                if any(item_id not in items for item_id in members):
                    raise ValueError("Reconcile missing sprint members before splitting")
                if any(
                    items[item_id].sprint_id not in (None, sprint_id)
                    for item_id in members
                ):
                    raise ValueError("Reconcile inconsistent sprint membership before splitting")

                async with conn.execute(
                    "SELECT MAX(sequence_number) FROM project_sprints WHERE project_id = ?",
                    (project_id,),
                ) as cursor:
                    max_sequence = (await cursor.fetchone())[0]
                now = datetime.now(timezone.utc)
                created = SprintRecord(
                    project_id=project_id,
                    name=new_name,
                    sequence_number=(max_sequence or 0) + 1,
                    work_item_ids=list(work_item_ids),
                )
                all_members = list(dict.fromkeys([
                    *sprint.work_item_ids,
                    *(item.work_item_id for item in items.values() if item.sprint_id == sprint_id),
                ]))
                updated_source = sprint.model_copy(
                    update={
                        "work_item_ids": [item_id for item_id in all_members
                                          if item_id not in requested_ids],
                        "updated_at": now,
                    }
                )
                await conn.execute(
                    "UPDATE project_sprints SET updated_at = ?, data = ? "
                    "WHERE sprint_id = ? AND project_id = ?",
                    (now.isoformat(), updated_source.model_dump_json(), sprint_id, project_id),
                )
                await conn.execute(
                    "INSERT INTO project_sprints "
                    "(sprint_id, project_id, sequence_number, status, updated_at, data) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (created.sprint_id, project_id, created.sequence_number, created.status,
                     created.updated_at.isoformat(), created.model_dump_json()),
                )
                for item_id in all_members:
                    updated_item = items[item_id].model_copy(
                        update={
                            "sprint_id": created.sprint_id if item_id in requested_ids else sprint_id,
                            "updated_at": now,
                        }
                    )
                    await conn.execute(
                        "UPDATE project_work_items SET sprint_id = ?, updated_at = ?, data = ? "
                        "WHERE work_item_id = ? AND project_id = ?",
                        (updated_item.sprint_id, now.isoformat(), updated_item.model_dump_json(),
                         item_id, project_id),
                    )
                await self._invalidate_stale_reviews(conn, project_id, "split_sprint")
                await conn.commit()
                return updated_source, created
            except BaseException:
                await conn.rollback()
                raise

    async def merge_draft_sprints(
        self, project_id: str, source_sprint_id: str, target_sprint_id: str
    ) -> SprintRecord:
        if source_sprint_id == target_sprint_id:
            raise ValueError("Source and target sprints must be different")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                sprints: dict[str, SprintRecord] = {}
                for sprint_id in (source_sprint_id, target_sprint_id):
                    async with conn.execute(
                        "SELECT data FROM project_sprints WHERE sprint_id = ? AND project_id = ?",
                        (sprint_id, project_id),
                    ) as cursor:
                        row = await cursor.fetchone()
                    if row is None:
                        raise ValueError("Sprint not found")
                    sprints[sprint_id] = SprintRecord.model_validate_json(row[0])
                src = sprints[source_sprint_id]
                tgt = sprints[target_sprint_id]
                self._require_editable_sprint(src)
                self._require_editable_sprint(tgt)

                async with conn.execute(
                    "SELECT data FROM project_work_items WHERE project_id = ?", (project_id,)
                ) as cursor:
                    item_rows = await cursor.fetchall()
                items = {
                    item.work_item_id: item
                    for item in (WorkItem.model_validate_json(row[0]) for row in item_rows)
                }
                source_members = set(src.work_item_ids)
                target_members = set(tgt.work_item_ids)
                source_members.update(
                    item.work_item_id for item in items.values()
                    if item.sprint_id == source_sprint_id
                )
                target_members.update(
                    item.work_item_id for item in items.values()
                    if item.sprint_id == target_sprint_id
                )
                if any(item_id not in items for item_id in source_members | target_members):
                    raise ValueError("Reconcile missing sprint members before merging")
                if any(
                    items[item_id].sprint_id not in (None, source_sprint_id, target_sprint_id)
                    for item_id in source_members | target_members
                ):
                    raise ValueError("Reconcile inconsistent sprint membership before merging")

                now = datetime.now(timezone.utc)
                merged_ids = list(dict.fromkeys([*target_members, *source_members]))
                tgt_upd = tgt.model_copy(
                    update={"work_item_ids": merged_ids, "updated_at": now}
                )
                await conn.execute(
                    "UPDATE project_sprints SET updated_at = ?, data = ? "
                    "WHERE sprint_id = ? AND project_id = ?",
                    (now.isoformat(), tgt_upd.model_dump_json(), target_sprint_id, project_id),
                )
                await conn.execute(
                    "DELETE FROM project_sprints WHERE sprint_id = ? AND project_id = ?",
                    (source_sprint_id, project_id),
                )
                for item_id in merged_ids:
                    updated_item = items[item_id].model_copy(
                        update={"sprint_id": target_sprint_id, "updated_at": now}
                    )
                    await conn.execute(
                        "UPDATE project_work_items SET sprint_id = ?, updated_at = ?, data = ? "
                        "WHERE work_item_id = ? AND project_id = ?",
                        (target_sprint_id, now.isoformat(), updated_item.model_dump_json(),
                         item_id, project_id),
                    )
                await self._invalidate_stale_reviews(conn, project_id, "merge_draft_sprints")
                await conn.commit()
                return tgt_upd
            except Exception:
                await conn.rollback()
                raise

    async def _check_sprint_work(self, sprint: SprintRecord) -> None:
        """Check both membership records and prefer live Kanban state for linked tasks."""
        items = {item.work_item_id: item for item in await self.list_work_items(sprint.project_id)}
        members = set(sprint.work_item_ids)
        members.update(key for key, item in items.items() if item.sprint_id == sprint.sprint_id)
        for key in sorted(members):
            item = items.get(key)
            if item is None or item.sprint_id not in (None, sprint.sprint_id):
                raise ValueError("Reconcile inconsistent sprint membership before completion")
            if item.item_type in {"release", "epic", "user_story", "project_setup"}:
                continue
            if item.kanban_task_id:
                # The transition already owns the DB lock. Read inside its transaction.
                conn = await self._conn()
                async with conn.execute(
                    "SELECT data FROM kanban_tasks WHERE task_id = ?", (item.kanban_task_id,)
                ) as cursor:
                    row = await cursor.fetchone()
                card = KanbanTask.model_validate_json(row[0]) if row else None
                if (card is None or card.project_id != sprint.project_id
                        or card.work_item_id != key or card.status != "Done"):
                    raise ValueError(f"Kanban work for {item.ref_code} is incomplete or missing")
            elif item.status not in ("Done", "Cancelled"):
                raise ValueError(f"Unfinished sprint item: {item.ref_code}")

    async def transition_sprint(
        self, project_id: str, sprint_id: str, target_status: SprintStatus
    ) -> SprintRecord:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                updated = await self._checked_transition(project_id, sprint_id, target_status)
                await conn.execute(
                    "UPDATE project_sprints SET status = ?, updated_at = ?, data = ? "
                    "WHERE sprint_id = ? AND project_id = ?",
                    (updated.status, updated.updated_at.isoformat(), updated.model_dump_json(),
                     sprint_id, project_id),
                )
                await conn.commit()
                return updated
            except BaseException:
                await conn.rollback()
                raise

    async def _checked_transition(
        self, project_id: str, sprint_id: str, target_status: SprintStatus
    ) -> SprintRecord:
        sprint = await self.get_sprint(sprint_id)
        if sprint is None or sprint.project_id != project_id:
            raise ValueError("Sprint not found")
        if sprint.status in ("Completed", "Cancelled"):
            raise ValueError("Cannot transition a closed sprint")
        if target_status == "Active" and not sprint.approved:
            raise ValueError("Sprint must be approved before activation")
        if target_status == "Completed" and (not sprint.approved or sprint.status not in ("Active", "Review")):
            raise ValueError("Sprint must be approved and Active or in Review before completion")
        now = datetime.now(timezone.utc)
        updates: dict[str, Any] = {"status": target_status, "updated_at": now}
        if target_status == "Active" and sprint.started_at is None:
            updates["started_at"] = now
        if target_status == "Completed":
            await self._check_sprint_work(sprint)
            updates["completed_at"] = now
            updates["progression_gate_met"] = True
        upd = sprint.model_copy(update=updates)
        return upd

    async def upsert_work_item(self, item: WorkItem) -> WorkItem:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT project_id FROM project_work_items WHERE work_item_id = ?", (item.work_item_id,)
                ) as cursor:
                    existing = await cursor.fetchone()
                if existing is not None and existing[0] != item.project_id:
                    raise ValueError("WorkItem identity belongs to another project")
                await conn.execute(
                    "INSERT OR REPLACE INTO project_work_items (work_item_id, project_id, ref_code, item_type, sprint_id, status, updated_at, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (item.work_item_id, item.project_id, item.ref_code, item.item_type, item.sprint_id,
                     item.status, item.updated_at.isoformat(), item.model_dump_json()),
                )
                await self._invalidate_stale_reviews(conn, item.project_id, "upsert_work_item")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return item

    async def get_work_item(self, work_item_id: str) -> WorkItem | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_work_items WHERE work_item_id = ?", (work_item_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return WorkItem.model_validate_json(row[0]) if row else None

    async def list_work_items(self, project_id: str) -> list[WorkItem]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_work_items WHERE project_id = ? ORDER BY ref_code ASC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [WorkItem.model_validate_json(r[0]) for r in rows]

    async def get_backlog_tree(self, project_id: str) -> list[dict[str, Any]]:
        items = await self.list_work_items(project_id)
        by_id: dict[str, dict[str, Any]] = {
            i.work_item_id: {"item": i.model_dump(mode="json"), "children": []} for i in items
        }
        roots: list[dict[str, Any]] = []
        for i in items:
            node = by_id[i.work_item_id]
            if i.parent_id and i.parent_id in by_id:
                by_id[i.parent_id]["children"].append(node)
            else:
                roots.append(node)
        return roots

    # ------------------------------------------------------------------
    # Plan Versions & 3-Gate Governance
    # ------------------------------------------------------------------

    async def _require_independent_plan_review(
        self, plan: PlanVersion, conn: aiosqlite.Connection | None = None
    ) -> None:
        project = await self.get_project(plan.project_id)
        if project is None:
            raise ValueError("Plan project not found")
        ai_driven = (
            plan.generation_provenance and plan.generation_provenance.mode == "AI_DRIVEN"
        ) or (plan.generation_provenance is None and project.ai_mode == "AI_DRIVEN")
        if not ai_driven:
            return

        conn = conn or await self._conn()
        async with conn.execute(
            "SELECT data FROM semantic_reviews WHERE project_id = ? AND plan_version_id = ? "
            "ORDER BY created_at DESC, review_id DESC LIMIT 1",
            (plan.project_id, plan.plan_version_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise ValueError("A current independent semantic review is required")
        review = SemanticReview.model_validate_json(row[0])
        if (
            review.status != "COMPLETED"
            or not review.authoritative
            or review.outcome not in {"PASSED", "PASSED_WITH_OBSERVATIONS"}
        ):
            raise ValueError("The latest semantic review must be complete and passing")
        try:
            await self._require_fresh_review(conn, review)
        except ValueError as exc:
            raise ValueError("The latest semantic review is stale or invalid") from exc

        assurance_levels = ("IR-0", "IR-1", "IR-2", "IR-3", "IR-4", "IR-5")
        if assurance_levels.index(review.achieved_assurance) < assurance_levels.index(
            project.required_reviewer_independence
        ):
            raise ValueError(
                f"Achieved reviewer assurance {review.achieved_assurance} is below required "
                f"{project.required_reviewer_independence}"
            )
        if (
            assurance_levels.index(project.required_reviewer_independence) >= 3
            and review.reviewer_model_identity_confidence != "verified"
        ):
            raise ValueError("Verified canonical reviewer model identity is required")
        if (
            project.deployment_profile != "PERSONAL_LOCAL"
            and assurance_levels.index(project.required_reviewer_independence) >= 1
            and review.provider_isolation_status != "verified"
        ):
            raise ValueError("Verified provider execution isolation is required")

        async with conn.execute(
            "SELECT data FROM semantic_review_evidence WHERE project_id = ? AND review_id = ?",
            (project.project_id, review.review_id),
        ) as cursor:
            evidence_row = await cursor.fetchone()
        if evidence_row is None:
            raise ValueError("Semantic review evidence is unavailable")
        evidence = ReviewRevisionEvidence.model_validate_json(evidence_row[0])
        mvp_requirement_ids = {
            item["knowledge_id"]
            for item in evidence.content["requirements"]
            if item.get("mvp")
        }
        async with conn.execute(
            "SELECT data FROM semantic_review_coverage WHERE project_id = ? AND review_id = ?",
            (project.project_id, review.review_id),
        ) as cursor:
            coverage_rows = await cursor.fetchall()
        coverage = [
            RequirementCoverageRecord.model_validate_json(item[0])
            for item in coverage_rows
        ]
        if (
            not mvp_requirement_ids
            or {item.requirement_id for item in coverage} != mvp_requirement_ids
            or any(
                item.semantic_coverage != "COVERED"
                or item.reference_coverage != "REFERENCED"
                or item.requires_user_decision
                for item in coverage
            )
        ):
            raise ValueError("Every MVP requirement must have passing coverage without an open decision")

        async with conn.execute(
            "SELECT data FROM semantic_review_findings WHERE project_id = ? AND review_id = ?",
            (project.project_id, review.review_id),
        ) as cursor:
            finding_rows = await cursor.fetchall()
        findings = [
            SemanticReviewFinding.model_validate_json(item[0])
            for item in finding_rows
        ]
        if any(
            item.resolution_status == "OPEN"
            and (item.blocking or item.requires_user_decision)
            for item in findings
        ):
            raise ValueError("Blocking semantic review findings must be resolved")

    async def _plan_lifecycle_blocking_reasons(
        self,
        project_id: str,
        plan_version_id: str,
        *,
        allowed_statuses: tuple[str, ...],
        status_error: str,
        conn: aiosqlite.Connection,
        review_id: str | None = None,
        expenditure_approved: bool = False,
        review_before_status: bool = False,
    ) -> tuple[PlanVersion | None, list[str]]:
        async with conn.execute(
            "SELECT data FROM project_plan_versions WHERE project_id = ? AND plan_version_id = ?",
            (project_id, plan_version_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None, ["PlanVersion not found"]
        plan = PlanVersion.model_validate_json(row[0])

        async def review_blocking_reason() -> str | None:
            if review_id is not None:
                async with conn.execute(
                    "SELECT review_id FROM semantic_reviews "
                    "WHERE project_id = ? AND plan_version_id = ? "
                    "ORDER BY created_at DESC, review_id DESC LIMIT 1",
                    (project_id, plan_version_id),
                ) as cursor:
                    latest_review = await cursor.fetchone()
                if latest_review is None or latest_review[0] != review_id:
                    return "A newer semantic review supersedes this review"
            try:
                await self._require_independent_plan_review(plan, conn)
            except ValueError as exc:
                return str(exc)
            return None

        if review_before_status:
            reason = await review_blocking_reason()
            if reason:
                return plan, [reason]
        if plan.status not in allowed_statuses:
            return plan, [status_error]
        if not review_before_status:
            reason = await review_blocking_reason()
            if reason:
                return plan, [reason]
        if plan.snapshot.expenditure_items and not (
            expenditure_approved or plan.expenditure_approved
        ):
            return plan, [
                "Plan has expenditure items requiring explicit expenditure_approved=True"
            ]
        return plan, []

    async def _require_plan_lifecycle_eligibility(
        self,
        project_id: str,
        plan_version_id: str,
        *,
        allowed_statuses: tuple[str, ...],
        status_error: str,
        conn: aiosqlite.Connection,
        expenditure_approved: bool = False,
        review_before_status: bool = False,
    ) -> PlanVersion:
        plan, reasons = await self._plan_lifecycle_blocking_reasons(
            project_id,
            plan_version_id,
            allowed_statuses=allowed_statuses,
            status_error=status_error,
            conn=conn,
            expenditure_approved=expenditure_approved,
            review_before_status=review_before_status,
        )
        if reasons:
            raise ValueError(reasons[0])
        if plan is None:
            raise ValueError("PlanVersion not found")
        return plan

    async def plan_approval_blocking_reasons(
        self, project_id: str, plan_version_id: str, review_id: str | None = None
    ) -> list[str]:
        _, reasons = await self._plan_lifecycle_blocking_reasons(
            project_id,
            plan_version_id,
            allowed_statuses=("draft",),
            status_error="Only a draft plan can be approved",
            conn=await self._conn(),
            review_id=review_id,
        )
        return reasons

    async def create_plan_version(
        self,
        project_id: str,
        snapshot: ProjectPlanSnapshot,
        *,
        generation_provenance: ProjectAIGenerationProvenance | None = None,
    ) -> PlanVersion:
        existing = await self.list_plan_versions(project_id)
        next_ver = max((p.version_number for p in existing), default=0) + 1
        plan = PlanVersion(
            project_id=project_id,
            version_number=next_ver,
            status="draft",
            immutable=False,
            snapshot=snapshot,
            generation_provenance=generation_provenance,
        )
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await conn.execute(
                    "INSERT INTO project_plan_versions (plan_version_id, project_id, version_number, status, created_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                    (plan.plan_version_id, project_id, plan.version_number, plan.status,
                     plan.created_at.isoformat(), plan.model_dump_json()),
                )
                await self._invalidate_stale_reviews(conn, project_id, "create_plan_version")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return plan

    async def create_plan_bundle(
        self,
        project_id: str,
        snapshot: ProjectPlanSnapshot,
        *,
        releases: list[ReleaseRecord],
        sprints: list[SprintRecord],
        work_items: list[WorkItem],
        generation_provenance: ProjectAIGenerationProvenance | None = None,
    ) -> PlanVersion:
        """Persist a plan and its generated lifecycle records in one SQLite transaction."""
        if any(record.project_id != project_id for record in [*releases, *sprints, *work_items]):
            raise ValueError("Plan bundle contains records from another project")

        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT COALESCE(MAX(version_number), 0) FROM project_plan_versions "
                    "WHERE project_id = ?",
                    (project_id,),
                ) as cursor:
                    row = await cursor.fetchone()
                plan = PlanVersion(
                    project_id=project_id,
                    version_number=int(row[0]) + 1,
                    status="draft",
                    immutable=False,
                    snapshot=snapshot,
                    work_item_ids=[item.work_item_id for item in work_items],
                    sprint_ids=[sprint.sprint_id for sprint in sprints],
                    generation_provenance=generation_provenance,
                )
                await conn.execute(
                    "INSERT INTO project_plan_versions "
                    "(plan_version_id, project_id, version_number, status, created_at, data) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        plan.plan_version_id,
                        project_id,
                        plan.version_number,
                        plan.status,
                        plan.created_at.isoformat(),
                        plan.model_dump_json(),
                    ),
                )
                for release in releases:
                    await conn.execute(
                        "INSERT INTO project_releases (release_id, project_id, updated_at, data) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            release.release_id,
                            project_id,
                            release.updated_at.isoformat(),
                            release.model_dump_json(),
                        ),
                    )
                for sprint in sprints:
                    await conn.execute(
                        "INSERT INTO project_sprints "
                        "(sprint_id, project_id, sequence_number, status, updated_at, data) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            sprint.sprint_id,
                            project_id,
                            sprint.sequence_number,
                            sprint.status,
                            sprint.updated_at.isoformat(),
                            sprint.model_dump_json(),
                        ),
                    )
                for item in work_items:
                    await conn.execute(
                        "INSERT INTO project_work_items "
                        "(work_item_id, project_id, ref_code, item_type, sprint_id, status, updated_at, data) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            item.work_item_id,
                            project_id,
                            item.ref_code,
                            item.item_type,
                            item.sprint_id,
                            item.status,
                            item.updated_at.isoformat(),
                            item.model_dump_json(),
                        ),
                    )
                await self._invalidate_stale_reviews(conn, project_id, "create_plan_bundle")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return plan

    async def get_plan_version(self, plan_version_id: str) -> PlanVersion | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_plan_versions WHERE plan_version_id = ?",
            (plan_version_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return PlanVersion.model_validate_json(row[0]) if row else None

    async def list_plan_versions(self, project_id: str) -> list[PlanVersion]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_plan_versions WHERE project_id = ? ORDER BY version_number DESC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [PlanVersion.model_validate_json(r[0]) for r in rows]

    async def create_or_get_semantic_correction_execution(
        self, execution: SemanticCorrectionExecution
    ) -> tuple[SemanticCorrectionExecution, bool]:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND source_review_id = ?",
                    (execution.project_id, execution.source_review_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is not None:
                    await conn.commit()
                    return SemanticCorrectionExecution.model_validate_json(row[0]), False

                async with conn.execute(
                    "SELECT 1 FROM semantic_correction_executions "
                    "WHERE project_id = ? AND request_id = ?",
                    (execution.project_id, execution.request_id),
                ) as cursor:
                    if await cursor.fetchone() is not None:
                        raise ValueError("Correction request ID is already in use")

                async with conn.execute(
                    "SELECT COUNT(*) FROM semantic_correction_executions "
                    "WHERE project_id = ? AND findings_digest = ?",
                    (execution.project_id, execution.findings_digest),
                ) as cursor:
                    prior_count = int((await cursor.fetchone())[0])
                if prior_count >= 2:
                    now = datetime.now(timezone.utc)
                    execution = execution.model_copy(
                        update={
                            "status": "ESCALATED",
                            "failure_reason": (
                                "Identical corrective findings reached the bounded correction "
                                "budget; Project Owner review is required"
                            ),
                            "updated_at": now,
                            "last_checkpoint": "identical_findings_budget_exhausted",
                            "last_checkpoint_at": now,
                        }
                    )

                await conn.execute(
                    "INSERT INTO semantic_correction_executions "
                    "(correction_id, project_id, source_plan_version_id, source_review_id, "
                    "request_id, findings_digest, status, created_at, updated_at, data) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        execution.correction_id,
                        execution.project_id,
                        execution.source_plan_version_id,
                        execution.source_review_id,
                        execution.request_id,
                        execution.findings_digest,
                        execution.status,
                        execution.created_at.isoformat(),
                        execution.updated_at.isoformat(),
                        execution.model_dump_json(),
                    ),
                )
                await conn.commit()
                return execution, True
            except BaseException:
                await conn.rollback()
                raise

    async def get_semantic_correction_execution(
        self, project_id: str, source_review_id: str
    ) -> SemanticCorrectionExecution | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM semantic_correction_executions "
            "WHERE project_id = ? AND source_review_id = ?",
            (project_id, source_review_id),
        ) as cursor:
            row = await cursor.fetchone()
        return SemanticCorrectionExecution.model_validate_json(row[0]) if row else None

    async def get_semantic_correction_execution_by_id(
        self, project_id: str, correction_id: str
    ) -> SemanticCorrectionExecution | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM semantic_correction_executions "
            "WHERE project_id = ? AND correction_id = ?",
            (project_id, correction_id),
        ) as cursor:
            row = await cursor.fetchone()
        return SemanticCorrectionExecution.model_validate_json(row[0]) if row else None

    async def list_recoverable_semantic_corrections(
        self,
    ) -> list[SemanticCorrectionExecution]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM semantic_correction_executions "
            "WHERE status IN ('PENDING', 'RECOVERABLE') ORDER BY created_at"
        ) as cursor:
            rows = await cursor.fetchall()
        return [SemanticCorrectionExecution.model_validate_json(row[0]) for row in rows]

    async def claim_semantic_correction_execution(
        self, project_id: str, correction_id: str
    ) -> tuple[SemanticCorrectionExecution | None, bool]:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await conn.commit()
                    return None, False
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                if current.status != "PENDING":
                    await conn.commit()
                    return current, False
                updated = current.model_copy(
                    update={"status": "IN_PROGRESS", "updated_at": datetime.now(timezone.utc)}
                )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ? AND status = 'PENDING'",
                    (
                        updated.status,
                        updated.updated_at.isoformat(),
                        updated.model_dump_json(),
                        project_id,
                        correction_id,
                    ),
                )
                await conn.commit()
                return updated, True
            except BaseException:
                await conn.rollback()
                raise

    async def record_semantic_correction_attempt(
        self, project_id: str, correction_id: str, provider_id: str, model_id: str
    ) -> SemanticCorrectionExecution:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Correction execution not found")
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                if current.status != "IN_PROGRESS":
                    raise ValueError("Correction execution is not active")
                if current.attempt_count >= current.attempt_budget:
                    raise ValueError("Correction execution attempt budget is exhausted")
                now = datetime.now(timezone.utc)
                attempts = [
                    *current.attempts,
                    {
                        "attempt": current.attempt_count + 1,
                        "provider_id": provider_id,
                        "model_id": model_id,
                        "status": "IN_PROGRESS",
                        "started_at": now.isoformat(),
                    },
                ]
                updated = current.model_copy(
                    update={
                        "provider_id": provider_id,
                        "model_id": model_id,
                        "attempts": attempts,
                        "attempt_count": current.attempt_count + 1,
                        "updated_at": now,
                        "last_checkpoint": "provider_invocation_started",
                        "last_checkpoint_at": now,
                    }
                )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ? AND status = 'IN_PROGRESS'",
                    (
                        updated.status,
                        now.isoformat(),
                        updated.model_dump_json(),
                        project_id,
                        correction_id,
                    ),
                )
                await conn.commit()
                return updated
            except BaseException:
                await conn.rollback()
                raise

    async def finish_semantic_correction_attempt(
        self, project_id: str, correction_id: str, *, succeeded: bool, failure_reason: str = ""
    ) -> SemanticCorrectionExecution:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Correction execution not found")
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                if current.status != "IN_PROGRESS" or not current.attempts:
                    raise ValueError("Correction execution has no active attempt")
                now = datetime.now(timezone.utc)
                attempts = list(current.attempts)
                attempts[-1] = {
                    **attempts[-1],
                    "status": "RETURNED" if succeeded else "FAILED",
                    "completed_at": now.isoformat(),
                    **({"failure_reason": failure_reason} if failure_reason else {}),
                }
                updated = current.model_copy(
                    update={"attempts": attempts, "updated_at": now}
                )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ? AND status = 'IN_PROGRESS'",
                    (now.isoformat(), updated.model_dump_json(), project_id, correction_id),
                )
                await conn.commit()
                return updated
            except BaseException:
                await conn.rollback()
                raise

    async def save_semantic_correction_checkpoint(
        self,
        project_id: str,
        correction_id: str,
        recovery_payload: dict[str, Any],
    ) -> SemanticCorrectionExecution:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Correction execution not found")
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                if current.status != "IN_PROGRESS":
                    raise ValueError("Correction execution is not active")
                now = datetime.now(timezone.utc)
                updated = current.model_copy(
                    update={
                        "status": "RECOVERABLE",
                        "recovery_payload": recovery_payload,
                        "last_checkpoint": "validated_proposal_and_provenance",
                        "last_checkpoint_at": now,
                        "updated_at": now,
                    }
                )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ? AND status = 'IN_PROGRESS'",
                    (
                        updated.status,
                        now.isoformat(),
                        updated.model_dump_json(),
                        project_id,
                        correction_id,
                    ),
                )
                await conn.commit()
                return updated
            except BaseException:
                await conn.rollback()
                raise

    async def set_semantic_correction_status(
        self,
        project_id: str,
        correction_id: str,
        *,
        status: Literal["PENDING", "INTERRUPTED", "FAILED", "ESCALATED"],
        failure_reason: str | None,
    ) -> SemanticCorrectionExecution:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Correction execution not found")
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                now = datetime.now(timezone.utc)
                updated = current.model_copy(
                    update={
                        "status": status,
                        "failure_reason": failure_reason,
                        "updated_at": now,
                    }
                )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ?",
                    (
                        updated.status,
                        now.isoformat(),
                        updated.model_dump_json(),
                        project_id,
                        correction_id,
                    ),
                )
                await conn.commit()
                return updated
            except BaseException:
                await conn.rollback()
                raise

    async def resume_interrupted_semantic_correction(
        self, project_id: str, correction_id: str, *, owner_confirmed: bool
    ) -> SemanticCorrectionExecution:
        if not owner_confirmed:
            raise ValueError("Explicit Project Owner confirmation is required")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Correction execution not found")
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                if current.status != "INTERRUPTED":
                    raise ValueError("Only interrupted corrections require explicit resumption")
                if current.attempt_count >= current.attempt_budget:
                    now = datetime.now(timezone.utc)
                    escalated = current.model_copy(
                        update={
                            "status": "ESCALATED",
                            "failure_reason": "Correction attempt budget exhausted",
                            "updated_at": now,
                        }
                    )
                    await conn.execute(
                        "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                        "WHERE project_id = ? AND correction_id = ?",
                        (
                            escalated.status,
                            now.isoformat(),
                            escalated.model_dump_json(),
                            project_id,
                            correction_id,
                        ),
                    )
                    await conn.commit()
                    return escalated
                now = datetime.now(timezone.utc)
                resumed = current.model_copy(
                    update={
                        "status": "PENDING",
                        "failure_reason": None,
                        "updated_at": now,
                        "last_checkpoint": "owner_confirmed_uncertain_retry",
                        "last_checkpoint_at": now,
                    }
                )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ?",
                    (
                        resumed.status,
                        now.isoformat(),
                        resumed.model_dump_json(),
                        project_id,
                        correction_id,
                    ),
                )
                await conn.commit()
                return resumed
            except BaseException:
                await conn.rollback()
                raise

    async def retry_failed_semantic_correction(
        self, project_id: str, correction_id: str, *, owner_confirmed: bool
    ) -> SemanticCorrectionExecution:
        if not owner_confirmed:
            raise ValueError("Explicit Project Owner confirmation is required")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions "
                    "WHERE project_id = ? AND correction_id = ?",
                    (project_id, correction_id),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise ValueError("Correction execution not found")
                current = SemanticCorrectionExecution.model_validate_json(row[0])
                if current.status != "FAILED":
                    raise ValueError("Only failed corrections may be explicitly retried")
                now = datetime.now(timezone.utc)
                if current.attempt_count >= current.attempt_budget:
                    updated = current.model_copy(
                        update={
                            "status": "ESCALATED",
                            "failure_reason": "Correction attempt budget exhausted",
                            "updated_at": now,
                        }
                    )
                else:
                    updated = current.model_copy(
                        update={
                            "status": "PENDING",
                            "failure_reason": None,
                            "updated_at": now,
                            "last_checkpoint": "owner_confirmed_retry_after_failure",
                            "last_checkpoint_at": now,
                        }
                    )
                await conn.execute(
                    "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                    "WHERE project_id = ? AND correction_id = ?",
                    (
                        updated.status,
                        now.isoformat(),
                        updated.model_dump_json(),
                        project_id,
                        correction_id,
                    ),
                )
                await conn.commit()
                return updated
            except BaseException:
                await conn.rollback()
                raise

    async def recover_interrupted_semantic_corrections(self) -> int:
        conn = await self._conn()
        recovered = 0
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    "SELECT data FROM semantic_correction_executions WHERE status = 'IN_PROGRESS'"
                ) as cursor:
                    rows = await cursor.fetchall()
                for (data,) in rows:
                    current = SemanticCorrectionExecution.model_validate_json(data)
                    now = datetime.now(timezone.utc)
                    updated = current.model_copy(
                        update={
                            "status": "INTERRUPTED",
                            "failure_reason": (
                                "Provider completion is uncertain after interruption. "
                                "A Project Owner decision is required before retry."
                            ),
                            "updated_at": now,
                            "last_checkpoint": "interrupted_provider_execution",
                            "last_checkpoint_at": now,
                        }
                    )
                    await conn.execute(
                        "UPDATE semantic_correction_executions SET status = ?, updated_at = ?, data = ? "
                        "WHERE correction_id = ? AND status = 'IN_PROGRESS'",
                        (updated.status, now.isoformat(), updated.model_dump_json(), current.correction_id),
                    )
                    recovered += 1
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return recovered

    async def update_plan_draft(
        self, project_id: str, plan_version_id: str, snapshot: ProjectPlanSnapshot
    ) -> PlanVersion:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                plan = await self.get_plan_version(plan_version_id)
                if plan is None or plan.project_id != project_id:
                    raise ValueError("PlanVersion not found")
                if plan.immutable or plan.status != "draft":
                    raise ValueError("Cannot modify an immutable or non-draft PlanVersion")
                changed = plan.snapshot != snapshot
                upd = plan.model_copy(update={"snapshot": snapshot, "revision": plan.revision + int(changed)})
                await conn.execute(
                    "UPDATE project_plan_versions SET data = ? WHERE plan_version_id = ?",
                    (upd.model_dump_json(), plan_version_id),
                )
                await self._invalidate_stale_reviews(conn, project_id, "update_plan_draft")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return upd

    async def approve_plan_version(
        self,
        project_id: str,
        plan_version_id: str,
        actor: str,
        *,
        expenditure_approved: bool = False,
        lease_fence_token: int | None = None,
    ) -> PlanVersion:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await self._require_project_governance_actor(conn, project_id, actor)
                await self._check_lease_fence(conn, project_id, lease_fence_token)
                plan = await self._require_plan_lifecycle_eligibility(
                    project_id,
                    plan_version_id,
                    allowed_statuses=("draft",),
                    status_error="Only a draft plan can be approved",
                    conn=conn,
                    expenditure_approved=expenditure_approved,
                )
                now = datetime.now(timezone.utc)
                upd = plan.model_copy(
                    update={
                        "status": "approved" if plan.status == "draft" else plan.status,
                        "immutable": True,
                        "approved_at": plan.approved_at or now,
                        "expenditure_approved": expenditure_approved or plan.expenditure_approved,
                        "lease_fence_token": lease_fence_token,
                    }
                )
                await conn.execute(
                    "UPDATE project_plan_versions SET status = ?, data = ? WHERE plan_version_id = ?",
                    (upd.status, upd.model_dump_json(), plan_version_id),
                )
                await self._write_audit_event(
                    conn,
                    project_id,
                    actor,
                    "PLAN_APPROVED",
                    f"Approved plan v{upd.version_number}",
                    {"plan_version_id": plan_version_id},
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return upd

    async def publish_plan_version(
        self,
        project_id: str,
        plan_version_id: str,
        actor: str,
        *,
        idempotency_key: str | None = None,
        lease_fence_token: int | None = None,
        work_items: list[WorkItem] | None = None,
        sprints: list[SprintRecord] | None = None,
        releases: list[ReleaseRecord] | None = None,
    ) -> dict[str, Any]:
        conn = await self._conn()
        if not work_items:
            work_items = await self.list_work_items(project_id)

        now = datetime.now(timezone.utc)
        created_tasks = 0
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await self._require_project_governance_actor(conn, project_id, actor)
                await self._check_lease_fence(conn, project_id, lease_fence_token)
                plan = await self.get_plan_version(plan_version_id)
                if plan is None or plan.project_id != project_id:
                    raise ValueError("PlanVersion not found")
                if plan.status == "published" or (
                    idempotency_key and plan.published_idempotency_key == idempotency_key
                ):
                    await self._require_independent_plan_review(plan, conn)
                    await conn.commit()
                    return {
                        "plan_version": plan,
                        "idempotent_replay": True,
                        "work_items_created": 0,
                        "sprints_created": 0,
                        "releases_created": 0,
                    }
                plan = await self._require_plan_lifecycle_eligibility(
                    project_id,
                    plan_version_id,
                    allowed_statuses=("approved",),
                    status_error="PlanVersion must be approved before publishing",
                    conn=conn,
                    review_before_status=True,
                )
                upd_plan = plan.model_copy(
                    update={
                        "status": "published",
                        "immutable": True,
                        "published_at": now,
                        "published_idempotency_key": idempotency_key or str(uuid4()),
                    }
                )
                for rel in releases or []:
                    if rel.project_id != project_id:
                        raise ValueError("Release belongs to another project")
                    async with conn.execute(
                        "SELECT project_id FROM project_releases WHERE release_id = ?",
                        (rel.release_id,),
                    ) as cursor:
                        existing = await cursor.fetchone()
                    if existing is not None and existing[0] != project_id:
                        raise ValueError("Release identity belongs to another project")
                for sp in sprints or []:
                    if sp.project_id != project_id:
                        raise ValueError("Sprint belongs to another project")
                    async with conn.execute(
                        "SELECT project_id FROM project_sprints WHERE sprint_id = ?",
                        (sp.sprint_id,),
                    ) as cursor:
                        existing = await cursor.fetchone()
                    if existing is not None and existing[0] != project_id:
                        raise ValueError("Sprint identity belongs to another project")
                for wi in work_items or []:
                    if wi.project_id != project_id:
                        raise ValueError("WorkItem belongs to another project")
                    async with conn.execute(
                        "SELECT project_id FROM project_work_items WHERE work_item_id = ?",
                        (wi.work_item_id,),
                    ) as cursor:
                        existing = await cursor.fetchone()
                    if existing is not None and existing[0] != project_id:
                        raise ValueError("WorkItem identity belongs to another project")
                    if wi.kanban_task_id:
                        async with conn.execute(
                            "SELECT data FROM kanban_tasks WHERE task_id = ?",
                            (wi.kanban_task_id,),
                        ) as cursor:
                            linked = await cursor.fetchone()
                        linked_task = KanbanTask.model_validate_json(linked[0]) if linked else None
                        if (
                            linked_task is None
                            or linked_task.project_id != project_id
                            or linked_task.work_item_id != wi.work_item_id
                        ):
                            raise ValueError("WorkItem links to a missing or foreign Kanban task")
                for rel in releases or []:
                    await conn.execute(
                        "INSERT OR REPLACE INTO project_releases (release_id, project_id, updated_at, data) VALUES (?, ?, ?, ?)",
                        (rel.release_id, project_id, now.isoformat(), rel.model_dump_json()),
                    )
                for sp in sprints or []:
                    await conn.execute(
                        "INSERT OR REPLACE INTO project_sprints (sprint_id, project_id, sequence_number, status, updated_at, data) VALUES (?, ?, ?, ?, ?, ?)",
                        (sp.sprint_id, project_id, sp.sequence_number, sp.status, now.isoformat(), sp.model_dump_json()),
                    )
                for wi in work_items or []:
                    kt_id = wi.kanban_task_id
                    if wi.item_type in ("task", "subtask", "technical_task", "bug", "security_review", "quality_assurance", "documentation", "deployment") and not kt_id:
                        kt = KanbanTask(
                            title=wi.title,
                            description=wi.description,
                            status="Backlog",
                            project_id=project_id,
                            work_item_id=wi.work_item_id,
                            work_item_type=wi.item_type,
                            ref_code=wi.ref_code,
                            parent_id=wi.parent_id,
                            sprint_id=wi.sprint_id,
                            requirement_refs=wi.related_requirements,
                            dependency_refs=wi.dependencies,
                            lifecycle_column="Backlog",
                            development_authorized=upd_plan.development_authorized,
                            auto_promote=False,
                        )
                        kt_id = kt.task_id
                        wi = wi.model_copy(update={"kanban_task_id": kt_id})
                        await conn.execute(
                            "INSERT INTO kanban_tasks (task_id, run_id, data) VALUES (?, ?, ?)",
                            (kt.task_id, kt.run_id, kt.model_dump_json()),
                        )
                        created_tasks += 1
                    await conn.execute(
                        "INSERT OR REPLACE INTO project_work_items (work_item_id, project_id, ref_code, item_type, sprint_id, status, updated_at, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (wi.work_item_id, project_id, wi.ref_code, wi.item_type, wi.sprint_id, wi.status, now.isoformat(), wi.model_dump_json()),
                    )
                await conn.execute(
                    "UPDATE project_plan_versions SET status = ?, data = ? WHERE plan_version_id = ?",
                    (upd_plan.status, upd_plan.model_dump_json(), plan_version_id),
                )
                project = await self.get_project(project_id)
                if project is not None:
                    proj_upd = project.model_copy(
                        update={
                            "active_plan_version_id": plan_version_id,
                            "published_plan_version_id": plan_version_id,
                            "updated_at": now,
                        }
                    )
                    await conn.execute(
                        "UPDATE projects SET updated_at = ?, data = ? WHERE project_id = ?",
                        (now.isoformat(), proj_upd.model_dump_json(), project_id),
                    )
                await self._invalidate_stale_reviews(conn, project_id, "publish_plan_version")
                await self._write_audit_event(
                    conn,
                    project_id,
                    actor,
                    "BACKLOG_PUBLISHED",
                    f"Published plan v{upd_plan.version_number}",
                    {"plan_version_id": plan_version_id, "kanban_tasks_created": created_tasks},
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

        return {
            "plan_version": upd_plan,
            "idempotent_replay": False,
            "work_items_created": len(work_items or []),
            "sprints_created": len(sprints or []),
            "releases_created": len(releases or []),
            "kanban_tasks_created": created_tasks,
        }

    async def authorize_development(
        self,
        project_id: str,
        plan_version_id: str,
        actor: str,
        *,
        lease_fence_token: int | None = None,
    ) -> PlanVersion:
        conn = await self._conn()
        now = datetime.now(timezone.utc)
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await self._require_project_governance_actor(conn, project_id, actor)
                await self._check_lease_fence(conn, project_id, lease_fence_token)
                plan = await self.get_plan_version(plan_version_id)
                if plan is None or plan.project_id != project_id:
                    raise ValueError("PlanVersion not found")
                plan = await self._require_plan_lifecycle_eligibility(
                    project_id,
                    plan_version_id,
                    allowed_statuses=("approved", "published"),
                    status_error="PlanVersion must be approved or published before authorizing development",
                    conn=conn,
                    review_before_status=True,
                )
                upd_plan = plan.model_copy(update={"development_authorized": True, "authorized_at": now})
                await conn.execute(
                    "UPDATE project_plan_versions SET data = ? WHERE plan_version_id = ?",
                    (upd_plan.model_dump_json(), plan_version_id),
                )
                project = await self.get_project(project_id)
                if project is not None:
                    proj_upd = project.model_copy(
                        update={
                            "development_authorized": True,
                            "authorized_at": now,
                            "lifecycle_status": "Approved",
                            "updated_at": now,
                        }
                    )
                    await conn.execute(
                        "UPDATE projects SET updated_at = ?, data = ? WHERE project_id = ?",
                        (now.isoformat(), proj_upd.model_dump_json(), project_id),
                    )
                session = await self.get_active_setup(project_id)
                if session is not None:
                    sess_upd = session.model_copy(
                        update={"development_authorized": True, "lifecycle_status": "Approved", "updated_at": now}
                    )
                    await conn.execute(
                        "UPDATE project_setup_sessions SET updated_at = ?, data = ? WHERE session_id = ?",
                        (now.isoformat(), sess_upd.model_dump_json(), session.session_id),
                    )
                async with conn.execute("SELECT task_id, data FROM kanban_tasks") as cursor:
                    rows = await cursor.fetchall()
                for tid, raw in rows:
                    kt = KanbanTask.model_validate_json(raw)
                    if kt.project_id == project_id and kt.work_item_type != "project_setup":
                        kt_upd = kt.model_copy(update={"development_authorized": True, "updated_at": now})
                        await conn.execute(
                            "UPDATE kanban_tasks SET data = ? WHERE task_id = ?",
                            (kt_upd.model_dump_json(), tid),
                        )
                await self._write_audit_event(
                    conn,
                    project_id,
                    actor,
                    "DEVELOPMENT_AUTHORIZED",
                    f"Authorized development for plan v{upd_plan.version_number}",
                    {"plan_version_id": plan_version_id},
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return upd_plan

    async def is_task_development_authorized(self, task_id: str) -> tuple[bool, str | None]:
        task = await self.db.get_task(task_id)
        if task is None:
            return False, f"Task {task_id} not found"
        if task.work_item_type == "project_setup":
            return False, "Project Setup cards are non-executable by the Orchestrator"
        if task.project_id:
            project = await self.get_project(task.project_id)
            if project is None:
                return False, f"Project {task.project_id} not found"
            if not project.development_authorized or not task.development_authorized:
                return False, f"Task {task_id} is not authorized for development"
            if project.active_plan_version_id:
                plan = await self.get_plan_version(project.active_plan_version_id)
                if plan is None or plan.project_id != project.project_id:
                    return False, "The active plan is missing or belongs to another project"
                try:
                    await self._require_independent_plan_review(plan)
                except ValueError as exc:
                    return False, str(exc)
            if task.pending_decision_count > 0:
                return False, f"Task {task_id} has unresolved user decisions"
            items = await self.list_work_items(task.project_id)
            items_by_id = {item.work_item_id: item for item in items}
            if task.work_item_id:
                item = items_by_id.get(task.work_item_id)
                if item is None or item.kanban_task_id != task.task_id:
                    return False, f"Task {task_id} is not linked to its project WorkItem"
                for dependency_id in item.dependencies:
                    dependency = items_by_id.get(dependency_id)
                    if dependency is None or dependency.status != "Done":
                        return False, f"Task {task_id} has an incomplete WorkItem dependency"
                    if dependency.kanban_task_id:
                        dependency_task = await self.db.get_task(dependency.kanban_task_id)
                        if (
                            dependency_task is None
                            or dependency_task.project_id != task.project_id
                            or dependency_task.status != "Done"
                        ):
                            return False, f"Task {task_id} has an incomplete Kanban dependency"
            for dependency_id in task.dependency_refs:
                dependency_item = items_by_id.get(dependency_id)
                if dependency_item is not None:
                    if dependency_item.status != "Done":
                        return False, f"Task {task_id} has an incomplete dependency"
                    if dependency_item.kanban_task_id:
                        dependency_task = await self.db.get_task(dependency_item.kanban_task_id)
                        if (
                            dependency_task is None
                            or dependency_task.project_id != task.project_id
                            or dependency_task.status != "Done"
                        ):
                            return False, f"Task {task_id} has an incomplete Kanban dependency"
                    continue
                dependency_task = await self.db.get_task(dependency_id)
                if (
                    dependency_task is None
                    or dependency_task.project_id != task.project_id
                    or dependency_task.status != "Done"
                ):
                    return False, f"Task {task_id} has an incomplete or foreign dependency"
            if task.sprint_id:
                sprint = await self.get_sprint(task.sprint_id)
                if (
                    sprint is None
                    or sprint.project_id != task.project_id
                    or sprint.status != "Active"
                    or not sprint.approved
                ):
                    return False, f"Task {task_id} is not assigned to an approved active sprint"
        return True, None

    # ------------------------------------------------------------------
    # User Decisions Inbox & Change Requests
    # ------------------------------------------------------------------

    async def create_decision(self, decision: UserDecisionItem) -> UserDecisionItem:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await conn.execute(
                    "INSERT INTO user_decision_items (decision_id, project_id, status, created_at, data) VALUES (?, ?, ?, ?, ?)",
                    (decision.decision_id, decision.project_id, decision.status,
                     decision.created_at.isoformat(), decision.model_dump_json()),
                )
                await self._invalidate_stale_reviews(conn, decision.project_id, "create_decision")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return decision

    async def list_decisions(
        self, project_id: str | None = None, status: str | None = None
    ) -> list[UserDecisionItem]:
        conn = await self._conn()
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with conn.execute(
            f"SELECT data FROM user_decision_items {where} ORDER BY created_at DESC",
            tuple(params),
        ) as cursor:
            rows = await cursor.fetchall()
        return [UserDecisionItem.model_validate_json(r[0]) for r in rows]

    async def resolve_decision(
        self,
        decision_id: str,
        *,
        status: str = "resolved",
        selected_option_id: str | None = None,
        resolution_notes: str = "",
    ) -> UserDecisionItem:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM user_decision_items WHERE decision_id = ?", (decision_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise ValueError(f"Decision {decision_id} not found")
        dec = UserDecisionItem.model_validate_json(row[0])
        now = datetime.now(timezone.utc)
        upd = dec.model_copy(
            update={
                "status": status,  # type: ignore[arg-type]
                "selected_option_id": selected_option_id,
                "resolution_notes": resolution_notes,
                "resolved_at": now if status == "resolved" else dec.resolved_at,
            }
        )
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await conn.execute(
                    "UPDATE user_decision_items SET status = ?, data = ? WHERE decision_id = ?",
                    (upd.status, upd.model_dump_json(), decision_id),
                )
                await self._invalidate_stale_reviews(conn, upd.project_id, "resolve_decision")
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return upd

    async def create_change_request(self, cr: ChangeRequest) -> ChangeRequest:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute(
                "INSERT INTO project_change_requests (change_request_id, project_id, status, updated_at, data) VALUES (?, ?, ?, ?, ?)",
                (cr.change_request_id, cr.project_id, cr.status, cr.updated_at.isoformat(), cr.model_dump_json()),
            )
            await conn.commit()
        return cr

    async def get_change_request(self, cr_id: str) -> ChangeRequest | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_change_requests WHERE change_request_id = ?", (cr_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return ChangeRequest.model_validate_json(row[0]) if row else None

    async def list_change_requests(self, project_id: str) -> list[ChangeRequest]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_change_requests WHERE project_id = ? ORDER BY updated_at DESC",
            (project_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [ChangeRequest.model_validate_json(r[0]) for r in rows]

    async def update_change_request(self, cr: ChangeRequest) -> ChangeRequest:
        conn = await self._conn()
        now = datetime.now(timezone.utc)
        upd = cr.model_copy(update={"updated_at": now})
        async with self.db._lock:
            await conn.execute(
                "UPDATE project_change_requests SET status = ?, updated_at = ?, data = ? WHERE change_request_id = ?",
                (upd.status, now.isoformat(), upd.model_dump_json(), upd.change_request_id),
            )
            await conn.commit()
        return upd

    async def apply_change_request(
        self, project_id: str, cr_id: str, actor: str
    ) -> dict[str, Any]:
        cr = await self.get_change_request(cr_id)
        if cr is None or cr.project_id != project_id:
            raise ValueError("ChangeRequest not found")
        if cr.status != "approved":
            raise ValueError("ChangeRequest must be approved before applying")

        work_items = await self.list_work_items(project_id)
        preserved = [w.work_item_id for w in work_items if w.status == "Done"]
        plans = await self.list_plan_versions(project_id)
        base_snapshot = plans[0].snapshot if plans else ProjectPlanSnapshot()
        new_plan = await self.create_plan_version(project_id, base_snapshot)
        now = datetime.now(timezone.utc)
        applied_cr = cr.model_copy(
            update={
                "status": "applied",
                "applied_at": now,
                "updated_at": now,
                "impact": cr.impact.model_copy(update={"completed_work_preserved": preserved}),
            }
        )
        await self.update_change_request(applied_cr)
        await self.record_audit_event(
            project_id,
            actor,
            "CHANGE_REQUEST_APPLIED",
            f"Applied change request {cr.title}",
            {"change_request_id": cr_id, "new_plan_version_id": new_plan.plan_version_id, "preserved_done_count": len(preserved)},
        )
        return {
            "change_request": applied_cr,
            "new_plan_version": new_plan,
            "preserved_completed_work_ids": preserved,
        }

    # ------------------------------------------------------------------
    # Audit Trail & Crash Recovery
    # ------------------------------------------------------------------

    async def record_audit_event(
        self,
        project_id: str,
        actor: str,
        event_type: str,
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> ProjectAuditEvent:
        redacted_details, _ = redact_payload(details or {})
        event = ProjectAuditEvent(
            project_id=project_id,
            actor=actor,
            event_type=event_type,
            summary=summary,
            details=redacted_details if isinstance(redacted_details, dict) else {},
        )
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute(
                "INSERT INTO project_audit_events (event_id, project_id, created_at, data) VALUES (?, ?, ?, ?)",
                (event.event_id, project_id, event.created_at.isoformat(), event.model_dump_json()),
            )
            await conn.commit()
        return event

    async def list_audit_events(
        self, project_id: str, *, limit: int = 100
    ) -> list[ProjectAuditEvent]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM project_audit_events WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
            (project_id, max(1, limit)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [ProjectAuditEvent.model_validate_json(r[0]) for r in rows]

    async def get_overview(self, project_id: str) -> ProjectOverviewSummary | None:
        project = await self.get_project(project_id)
        if project is None:
            return None
        setup = await self.get_active_setup(project_id)
        work_items = await self.list_work_items(project_id)
        sprints = await self.list_sprints(project_id)
        decisions = await self.list_decisions(project_id, status="pending")
        crs = await self.list_change_requests(project_id)
        plans = await self.list_plan_versions(project_id)
        wi_counts: dict[str, int] = {}
        for w in work_items:
            wi_counts[w.status] = wi_counts.get(w.status, 0) + 1
        sp_counts: dict[str, int] = {}
        for s in sprints:
            sp_counts[s.status] = sp_counts.get(s.status, 0) + 1
        return ProjectOverviewSummary(
            project=project,
            active_setup=setup,
            work_item_counts=wi_counts,
            sprint_counts=sp_counts,
            pending_decisions=len(decisions),
            open_change_requests=sum(1 for c in crs if c.status in ("proposed", "assessed", "approved")),
            latest_plan_version=plans[0] if plans else None,
        )

    async def recover_interrupted_workflows(self) -> int:
        """Reconcile any interrupted transient states on startup."""
        recovered = 0
        for project in await self.list_projects():
            if project.lifecycle_status in ("Backlog Generation", "Sprint Planning"):
                await self.record_audit_event(
                    project.project_id,
                    "system",
                    "WORKFLOW_RECOVERY",
                    f"Recovered project from transient state {project.lifecycle_status}",
                )
                recovered += 1
        return recovered
