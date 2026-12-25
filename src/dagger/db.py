"""Async SQLite storage for the control plane."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite
import yaml

from .dynamic.models import (
    AllowancePool,
    AssignmentDecision,
    AssignmentOutcomeRecord,
    AuthoritativeLease,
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
from .project_db import ProjectLifecycleStore, run_project_lifecycle_migrations
from .schema import (
    RETIRED_PROVIDERS,
    AgentContainer,
    AvailableModel,
    EndpointCapability,
    GraphEvent,
    IntakeMessage,
    IntakeThread,
    KanbanTask,
    UsageEvent,
)

ROLES = ("planner", "worker", "auditor", "intake", "backlog")
_DEFAULT_SEED = Path(__file__).resolve().parents[2] / "containers" / "seed_containers.yaml"


class DatabaseManager:
    def __init__(
        self, path: str | Path = "dagger.db", *, seed_path: str | Path | bool | None = None
    ) -> None:
        self.path = str(path)
        self.seed_path = seed_path
        self._connection: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self.projects = ProjectLifecycleStore(self)

    async def __aenter__(self) -> "DatabaseManager":
        await self.initialize()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def initialize(self) -> None:
        async with self._lock:
            if self._connection is not None:
                return
            if self.path != ":memory:" and not self.path.startswith("file:"):
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            connection = await aiosqlite.connect(self.path, uri=self.path.startswith("file:"))
            try:
                await connection.execute("PRAGMA journal_mode=WAL")
                await connection.execute("PRAGMA foreign_keys=ON")
                await connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS agent_containers (
                        container_id TEXT PRIMARY KEY NOT NULL,
                        data TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS endpoint_capabilities (
                        provider TEXT NOT NULL,
                        model_name TEXT NOT NULL,
                        data TEXT NOT NULL,
                        PRIMARY KEY(provider, model_name)
                    );
                    CREATE TABLE IF NOT EXISTS role_assignments (
                        role TEXT PRIMARY KEY NOT NULL,
                        provider_id TEXT NOT NULL,
                        model_id TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS provider_models (
                        provider_id TEXT NOT NULL,
                        model_id TEXT NOT NULL,
                        data TEXT NOT NULL,
                        PRIMARY KEY(provider_id, model_id)
                    );
                    CREATE TABLE IF NOT EXISTS kanban_tasks (
                        task_id TEXT PRIMARY KEY NOT NULL,
                        run_id TEXT,
                        data TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS graph_events (
                        event_id TEXT PRIMARY KEY NOT NULL,
                        run_id TEXT NOT NULL,
                        kanban_id TEXT NOT NULL REFERENCES kanban_tasks(task_id),
                        timestamp TEXT NOT NULL,
                        data TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS graph_events_run_idx
                        ON graph_events(run_id, timestamp);
                    CREATE INDEX IF NOT EXISTS graph_events_kanban_idx
                        ON graph_events(kanban_id, timestamp);
                    CREATE TABLE IF NOT EXISTS usage_events (
                        event_id TEXT PRIMARY KEY NOT NULL,
                        timestamp TEXT NOT NULL,
                        run_id TEXT,
                        kanban_id TEXT,
                        container_id TEXT,
                        provider TEXT NOT NULL,
                        model TEXT,
                        cost_tier TEXT NOT NULL,
                        duration_ms INTEGER NOT NULL,
                        input_tokens_est INTEGER NOT NULL,
                        output_tokens_est INTEGER NOT NULL,
                        estimated_cost_usd REAL NOT NULL,
                        success INTEGER NOT NULL,
                        data TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS usage_events_ts_idx
                        ON usage_events(timestamp);
                    CREATE INDEX IF NOT EXISTS usage_events_provider_idx
                        ON usage_events(provider, timestamp);
                    CREATE TABLE IF NOT EXISTS card_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        log_id TEXT UNIQUE NOT NULL,
                        kanban_id TEXT NOT NULL,
                        run_id TEXT NOT NULL,
                        milestone_id TEXT,
                        node_id TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        channel TEXT NOT NULL,
                        text TEXT NOT NULL,
                        ts TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS card_logs_kanban_idx
                        ON card_logs(kanban_id, id);
                    CREATE INDEX IF NOT EXISTS card_logs_run_idx
                        ON card_logs(run_id, id);
                    CREATE TABLE IF NOT EXISTS intake_threads (
                        thread_id TEXT PRIMARY KEY NOT NULL,
                        updated_at TEXT NOT NULL,
                        data TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS intake_messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        message_id TEXT UNIQUE NOT NULL,
                        thread_id TEXT NOT NULL REFERENCES intake_threads(thread_id) ON DELETE CASCADE,
                        created_at TEXT NOT NULL,
                        data TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS intake_messages_thread_idx
                        ON intake_messages(thread_id, id);
                    """
                )
                from dagger.agents.generator import DEFAULT_CODEX_MODEL

                await connection.executemany(
                    "INSERT OR IGNORE INTO role_assignments VALUES (?, 'codex', ?)",
                    [(role, DEFAULT_CODEX_MODEL) for role in ROLES],
                )
                if self.seed_path is not False:
                    seed_path = Path(self.seed_path) if self.seed_path is not None else _DEFAULT_SEED
                    if seed_path.exists():
                        await self._load_seed(connection, seed_path)
                    elif self.seed_path is not None:
                        raise FileNotFoundError(seed_path)
                await self._run_dynamic_migrations(connection)
                await run_project_lifecycle_migrations(connection)
                await connection.commit()
            except BaseException:
                await connection.close()
                raise
            self._connection = connection

    @staticmethod
    async def _load_seed(connection: aiosqlite.Connection, path: Path) -> None:
        with path.open(encoding="utf-8") as file:
            raw: Any = yaml.safe_load(file)
        if isinstance(raw, dict):
            raw = raw.get("containers")
        if not isinstance(raw, list):
            raise ValueError("Seed file must contain a list of containers")
        if any(not isinstance(item, dict) or not item.get("container_id") for item in raw):
            raise ValueError("Each seed container must have a stable container_id")
        containers = [AgentContainer.model_validate(item) for item in raw]
        for container in containers:
            if path == _DEFAULT_SEED and container.provider == "codex":
                from dagger.agents.generator import DEFAULT_CODEX_MODEL

                container.model = DEFAULT_CODEX_MODEL
            await connection.execute(
                "INSERT OR IGNORE INTO agent_containers (container_id, data) VALUES (?, ?)",
                (container.container_id, container.model_dump_json()),
            )

    async def close(self) -> None:
        async with self._lock:
            if self._connection is not None:
                await self._connection.close()
                self._connection = None

    async def _get_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            await self.initialize()
        assert self._connection is not None
        return self._connection

    async def _write(self, sql: str, values: tuple[Any, ...]) -> int:
        connection = await self._get_connection()
        async with self._lock:
            try:
                async with connection.execute(sql, values) as cursor:
                    count = cursor.rowcount
                await connection.commit()
                return count
            except BaseException:
                await connection.rollback()
                raise

    async def _read(self, sql: str, values: tuple[Any, ...] = ()) -> list[tuple]:
        connection = await self._get_connection()
        async with self._lock:
            async with connection.execute(sql, values) as cursor:
                return await cursor.fetchall()

    async def upsert_container(self, container: AgentContainer) -> AgentContainer:
        container = AgentContainer.model_validate(
            container.model_dump() if isinstance(container, AgentContainer) else container
        )
        await self._write(
            """INSERT INTO agent_containers (container_id, data) VALUES (?, ?)
               ON CONFLICT(container_id) DO UPDATE SET data=excluded.data""",
            (container.container_id, container.model_dump_json()),
        )
        return container

    async def get_container(self, container_id: str) -> AgentContainer | None:
        rows = await self._read("SELECT data FROM agent_containers WHERE container_id=?", (container_id,))
        return AgentContainer.model_validate_json(rows[0][0]) if rows else None

    async def list_containers(self) -> list[AgentContainer]:
        rows = await self._read("SELECT data FROM agent_containers ORDER BY container_id")
        return [AgentContainer.model_validate_json(row[0]) for row in rows]

    async def delete_container(self, container_id: str) -> bool:
        return bool(await self._write("DELETE FROM agent_containers WHERE container_id=?", (container_id,)))

    async def update_container(
        self,
        container_id: str,
        *,
        active: bool | None = None,
        model: str | None = None,
    ) -> AgentContainer | None:
        container = await self.get_container(container_id)
        if container is None:
            return None
        updates: dict[str, Any] = {}
        if active is not None:
            updates["active"] = active
        if model is not None:
            updates["model"] = model
        updated = container.model_copy(update=updates)
        return await self.upsert_container(updated)

    async def bulk_toggle_containers(
        self,
        *,
        active: bool,
        provider: str | None = None,
        read_only: bool | None = None,
    ) -> list[AgentContainer]:
        containers = await self.list_containers()
        normalized_provider = provider.strip().lower() if provider is not None else None
        updated_containers: list[AgentContainer] = []
        for container in containers:
            if normalized_provider is not None and container.provider.lower() != normalized_provider:
                continue
            if read_only is not None:
                is_ro = {
                    t.strip().lower() for t in container.allowed_tools if t.strip()
                }.issubset({"read", "search"})
                if is_ro != read_only:
                    continue
            updated = container.model_copy(update={"active": active})
            updated_containers.append(await self.upsert_container(updated))
        return updated_containers

    async def upsert_capability(self, capability: EndpointCapability) -> EndpointCapability:
        capability = EndpointCapability.model_validate(
            capability.model_dump() if isinstance(capability, EndpointCapability) else capability
        )
        await self._write(
            """INSERT INTO endpoint_capabilities (provider, model_name, data) VALUES (?, ?, ?)
               ON CONFLICT(provider, model_name) DO UPDATE SET data=excluded.data""",
            (capability.provider, capability.model_name, capability.model_dump_json()),
        )
        return capability

    async def get_capability(self, provider: str, model_name: str) -> EndpointCapability | None:
        rows = await self._read(
            "SELECT data FROM endpoint_capabilities WHERE provider=? AND model_name=?",
            (provider, model_name),
        )
        return EndpointCapability.model_validate_json(rows[0][0]) if rows else None

    async def list_capabilities(self) -> list[EndpointCapability]:
        rows = await self._read("SELECT data FROM endpoint_capabilities ORDER BY provider, model_name")
        return [EndpointCapability.model_validate_json(row[0]) for row in rows]

    async def delete_capability(self, provider: str, model_name: str) -> bool:
        return bool(await self._write(
            "DELETE FROM endpoint_capabilities WHERE provider=? AND model_name=?", (provider, model_name)
        ))

    async def list_role_assignments(self) -> list[dict[str, str]]:
        rows = await self._read(
            "SELECT role, provider_id, model_id FROM role_assignments ORDER BY role"
        )
        return [dict(role=r, provider_id=p, model_id=m) for r, p, m in rows]

    async def set_role_assignment(
        self, role: str, provider_id: str, model_id: str
    ) -> dict[str, str]:
        from dagger.providers.discovery import SERVICE_PROVIDER_BY_ID

        role, pid, model = role.strip().lower(), provider_id.strip().lower(), model_id.strip()
        if role not in ROLES:
            raise ValueError(f"Unknown role: {role}")
        if pid not in SERVICE_PROVIDER_BY_ID or pid == "tavily":
            raise ValueError(f"Unsupported LLM provider: {pid}")
        changed = await self._write(
            """UPDATE role_assignments SET provider_id=?, model_id=? WHERE role=?
               AND EXISTS (SELECT 1 FROM provider_models WHERE provider_id=? AND model_id=?
                   AND json_extract(data, '$.available') AND json_extract(data, '$.is_llm'))""",
            (pid, model, role, pid, model),
        )
        if not changed:
            raise ValueError(f"No available LLM named {model} for {pid}. Discover models first.")
        return dict(role=role, provider_id=pid, model_id=model)

    async def resolve_role(self, role: str) -> tuple[str, str] | None:
        """Ignore stale preferences without erasing them during an outage."""
        rows = await self._read(
            """SELECT provider_id, model_id FROM role_assignments
               JOIN provider_models USING (provider_id, model_id)
               WHERE role=? AND json_extract(data, '$.available') AND json_extract(data, '$.is_llm')""",
            (role,),
        )
        return rows[0] if rows else None

    async def replace_provider_models(
        self, provider_id: str, models: list[AvailableModel]
    ) -> None:
        normalized_provider = provider_id.strip().lower()
        if not normalized_provider:
            raise ValueError("provider_id must not be empty")
        validated: list[AvailableModel] = []
        for item in models:
            model = AvailableModel.model_validate(
                item.model_dump() if isinstance(item, AvailableModel) else item
            )
            if model.provider_id != normalized_provider:
                model = model.model_copy(update={"provider_id": normalized_provider})
            validated.append(model)
        connection = await self._get_connection()
        async with self._lock:
            try:
                await connection.execute(
                    "DELETE FROM provider_models WHERE provider_id=?",
                    (normalized_provider,),
                )
                for model in validated:
                    await connection.execute(
                        """INSERT INTO provider_models (provider_id, model_id, data) VALUES (?, ?, ?)
                           ON CONFLICT(provider_id, model_id) DO UPDATE SET data=excluded.data""",
                        (normalized_provider, model.model_id, model.model_dump_json()),
                    )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def list_provider_models(
        self,
        provider_id: str | None = None,
        *,
        available_only: bool = False,
        llm_only: bool = False,
    ) -> list[AvailableModel]:
        if provider_id is not None:
            rows = await self._read(
                "SELECT data FROM provider_models WHERE provider_id=? ORDER BY provider_id, model_id",
                (provider_id.strip().lower(),),
            )
        else:
            rows = await self._read(
                "SELECT data FROM provider_models ORDER BY provider_id, model_id"
            )
        results = [AvailableModel.model_validate_json(row[0]) for row in rows]
        if available_only:
            results = [item for item in results if item.available]
        if llm_only:
            results = [item for item in results if item.is_llm]
        return results

    async def upsert_task(self, task: KanbanTask) -> KanbanTask:
        task = KanbanTask.model_validate(
            task.model_dump() if isinstance(task, KanbanTask) else task
        )
        await self._write(
            """INSERT INTO kanban_tasks (task_id, run_id, data) VALUES (?, ?, ?)
               ON CONFLICT(task_id) DO UPDATE SET run_id=excluded.run_id, data=excluded.data""",
            (task.task_id, task.run_id, task.model_dump_json()),
        )
        return task

    async def get_task(self, task_id: str) -> KanbanTask | None:
        rows = await self._read("SELECT data FROM kanban_tasks WHERE task_id=?", (task_id,))
        return KanbanTask.model_validate_json(rows[0][0]) if rows else None

    async def list_tasks(self) -> list[KanbanTask]:
        rows = await self._read("SELECT data FROM kanban_tasks ORDER BY task_id")
        return [KanbanTask.model_validate_json(row[0]) for row in rows]

    async def delete_task(self, task_id: str) -> bool:
        return bool(await self._write("DELETE FROM kanban_tasks WHERE task_id=?", (task_id,)))

    async def upsert_intake_thread(self, thread: "IntakeThread") -> "IntakeThread":
        thread = IntakeThread.model_validate(
            thread.model_dump() if isinstance(thread, IntakeThread) else thread
        )
        await self._write(
            """INSERT INTO intake_threads (thread_id, updated_at, data) VALUES (?, ?, ?)
               ON CONFLICT(thread_id) DO UPDATE SET updated_at=excluded.updated_at, data=excluded.data""",
            (thread.thread_id, thread.updated_at.isoformat(), thread.model_dump_json()),
        )
        return thread

    async def get_intake_thread(self, thread_id: str) -> "IntakeThread | None":
        rows = await self._read("SELECT data FROM intake_threads WHERE thread_id=?", (thread_id,))
        return IntakeThread.model_validate_json(rows[0][0]) if rows else None

    async def list_intake_threads(self) -> list["IntakeThread"]:
        rows = await self._read("SELECT data FROM intake_threads ORDER BY updated_at DESC")
        return [IntakeThread.model_validate_json(row[0]) for row in rows]

    async def append_intake_message(self, message: "IntakeMessage") -> "IntakeMessage":
        from dagger.dynamic.governance import redact_secrets

        raw = message.model_dump() if isinstance(message, IntakeMessage) else message
        message = IntakeMessage.model_validate(redact_secrets(raw))
        await self._write(
            """INSERT INTO intake_messages (message_id, thread_id, created_at, data)
               VALUES (?, ?, ?, ?)""",
            (message.message_id, message.thread_id, message.created_at.isoformat(), message.model_dump_json()),
        )
        return message

    async def update_intake_message(self, message: "IntakeMessage") -> "IntakeMessage":
        message = IntakeMessage.model_validate(
            message.model_dump() if isinstance(message, IntakeMessage) else message
        )
        await self._write(
            """UPDATE intake_messages SET data=? WHERE message_id=?""",
            (message.model_dump_json(), message.message_id),
        )
        return message

    async def list_intake_messages(self, thread_id: str, limit: int = 200) -> list["IntakeMessage"]:
        rows = await self._read(
            """SELECT data FROM (
                   SELECT id, data FROM intake_messages WHERE thread_id=? ORDER BY id DESC LIMIT ?
               ) sub ORDER BY id ASC""",
            (thread_id, limit),
        )
        return [IntakeMessage.model_validate_json(row[0]) for row in rows]

    async def upsert_event(self, event: GraphEvent) -> GraphEvent:
        from dagger.dynamic.governance import redact_secrets

        raw = event.model_dump() if isinstance(event, GraphEvent) else event
        event = GraphEvent.model_validate(redact_secrets(raw))
        await self._write(
            """INSERT INTO graph_events (event_id, run_id, kanban_id, timestamp, data)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(event_id) DO UPDATE SET
               run_id=excluded.run_id, kanban_id=excluded.kanban_id,
               timestamp=excluded.timestamp, data=excluded.data""",
            (event.event_id, event.run_id, event.kanban_id, event.timestamp.isoformat(), event.model_dump_json()),
        )
        return event

    async def get_event(self, event_id: str) -> GraphEvent | None:
        rows = await self._read("SELECT data FROM graph_events WHERE event_id=?", (event_id,))
        return GraphEvent.model_validate_json(rows[0][0]) if rows else None

    async def list_events(
        self, run_id: str | None = None, kanban_id: str | None = None
    ) -> list[GraphEvent]:
        clauses, values = [], []
        if run_id is not None:
            clauses.append("run_id=?")
            values.append(run_id)
        if kanban_id is not None:
            clauses.append("kanban_id=?")
            values.append(kanban_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = await self._read(
            "SELECT data FROM graph_events" + where + " ORDER BY timestamp, event_id", tuple(values)
        )
        return [GraphEvent.model_validate_json(row[0]) for row in rows]

    async def delete_event(self, event_id: str) -> bool:
        return bool(await self._write("DELETE FROM graph_events WHERE event_id=?", (event_id,)))

    async def record_usage_event(self, event: UsageEvent) -> UsageEvent:
        event = UsageEvent.model_validate(
            event.model_dump() if isinstance(event, UsageEvent) else event
        )
        await self._write(
            """INSERT OR IGNORE INTO usage_events (
                   event_id, timestamp, run_id, kanban_id, container_id,
                   provider, model, cost_tier, duration_ms,
                   input_tokens_est, output_tokens_est, estimated_cost_usd,
                   success, data
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.event_id,
                event.timestamp.isoformat(),
                event.run_id,
                event.kanban_id,
                event.container_id,
                event.provider,
                event.model,
                event.cost_tier,
                event.duration_ms,
                event.input_tokens_est,
                event.output_tokens_est,
                event.estimated_cost_usd,
                1 if event.success else 0,
                event.model_dump_json(),
            ),
        )
        return event

    async def list_usage_events(
        self, since_iso: str | None = None, limit: int = 500
    ) -> list[UsageEvent]:
        clauses, values = [], []
        if since_iso is not None:
            clauses.append("timestamp >= ?")
            values.append(since_iso)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        values.append(max(1, limit))
        rows = await self._read(
            "SELECT data FROM usage_events" + where + " ORDER BY timestamp DESC, event_id DESC LIMIT ?",
            tuple(values),
        )
        return [UsageEvent.model_validate_json(row[0]) for row in rows]

    async def get_usage_summary(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        cutoff_3h = (now - timedelta(hours=3)).isoformat()
        cutoff_24h = (now - timedelta(hours=24)).isoformat()
        cutoff_7d = (now - timedelta(days=7)).isoformat()

        total_rows = await self._read("SELECT COUNT(*) FROM usage_events")
        total_events = int(total_rows[0][0]) if total_rows else 0

        sub_limits = {
            "claude": (45, 200),
            "codex": (45, 200),
            "copilot": (50, 250),
            "agy": (60, 300),
        }
        subscriptions: list[dict[str, Any]] = []
        for provider, (limit_3h, limit_24h) in sub_limits.items():
            rows_3h = await self._read(
                "SELECT COUNT(*) FROM usage_events WHERE provider=? AND timestamp >= ?",
                (provider, cutoff_3h),
            )
            rows_24h = await self._read(
                "SELECT COUNT(*) FROM usage_events WHERE provider=? AND timestamp >= ?",
                (provider, cutoff_24h),
            )
            calls_3h = int(rows_3h[0][0]) if rows_3h else 0
            calls_24h = int(rows_24h[0][0]) if rows_24h else 0
            subscriptions.append(
                {
                    "provider": provider,
                    "calls_3h": calls_3h,
                    "calls_24h": calls_24h,
                    "soft_limit_3h": limit_3h,
                    "soft_limit_24h": limit_24h,
                    "utilization_3h": round(min(1.0, calls_3h / limit_3h), 4) if limit_3h > 0 else 0.0,
                }
            )

        metered_totals = await self._read(
            "SELECT COALESCE(SUM(estimated_cost_usd), 0.0), COUNT(*) FROM usage_events WHERE cost_tier='metered_api'"
        )
        total_cost_usd = round(float(metered_totals[0][0]), 6) if metered_totals else 0.0
        total_metered_calls = int(metered_totals[0][1]) if metered_totals else 0

        metered_7d = await self._read(
            "SELECT COALESCE(SUM(estimated_cost_usd), 0.0) FROM usage_events WHERE cost_tier='metered_api' AND timestamp >= ?",
            (cutoff_7d,),
        )
        cost_7d_usd = round(float(metered_7d[0][0]), 6) if metered_7d else 0.0

        trend_rows = await self._read(
            """SELECT substr(timestamp, 1, 10) AS day,
                      COALESCE(SUM(estimated_cost_usd), 0.0),
                      COUNT(*)
               FROM usage_events
               WHERE cost_tier='metered_api' AND timestamp >= ?
               GROUP BY day
               ORDER BY day ASC""",
            (cutoff_7d,),
        )
        daily_trend = [
            {"date": row[0], "cost_usd": round(float(row[1]), 6), "calls": int(row[2])}
            for row in trend_rows
        ]

        containers = await self.list_containers()
        active_containers = [c for c in containers if c.active]
        cheaper_tiers = {"local_free": 0, "flat_subscription": 1, "metered_api": 2}
        downshift_suggestions: list[dict[str, Any]] = []
        for current in active_containers:
            if current.cost_tier not in ("metered_api", "flat_subscription"):
                continue
            current_strengths = set(current.strengths)
            for candidate in active_containers:
                if candidate.container_id == current.container_id:
                    continue
                if cheaper_tiers.get(candidate.cost_tier, 2) >= cheaper_tiers.get(current.cost_tier, 2):
                    continue
                if candidate.role == current.role or (
                    current_strengths and current_strengths.intersection(candidate.strengths)
                ):
                    downshift_suggestions.append(
                        {
                            "container_id": current.container_id,
                            "current_model": current.model or current.provider,
                            "suggested_container_id": candidate.container_id,
                            "suggested_model": candidate.model or candidate.provider,
                            "reason": f"Active {candidate.cost_tier} container matches role/strengths",
                            "estimated_savings_pct": 100 if candidate.cost_tier == "local_free" else 80,
                        }
                    )
                    break

        return {
            "subscriptions": subscriptions,
            "metered": {
                "total_cost_usd": total_cost_usd,
                "cost_7d_usd": cost_7d_usd,
                "total_calls": total_metered_calls,
                "daily_trend": daily_trend,
            },
            "downshift_suggestions": downshift_suggestions,
            "total_events": total_events,
        }

    async def append_card_log(
        self, entry: dict[str, Any], *, max_per_run: int = 2000
    ) -> dict[str, Any]:
        max_text = 4000
        raw_text = str(entry.get("text", ""))
        try:
            from dagger.dynamic.governance import redact_secrets

            raw_text = str(redact_secrets(raw_text))
        except Exception:
            pass
        if len(raw_text) > max_text:
            raw_text = raw_text[: max_text - 3] + "..."
        row = {
            "event_type": "CARD_LOG",
            "log_id": str(entry.get("log_id") or ""),
            "kanban_id": str(entry.get("kanban_id") or ""),
            "run_id": str(entry.get("run_id") or ""),
            "milestone_id": entry.get("milestone_id"),
            "node_id": str(entry.get("node_id") or ""),
            "provider": str(entry.get("provider") or "system"),
            "channel": str(entry.get("channel") or "system"),
            "text": raw_text,
            "ts": str(entry.get("ts") or ""),
        }
        conn = await self._get_connection()
        async with self._lock:
            await conn.execute(
                """
                INSERT OR IGNORE INTO card_logs
                    (log_id, kanban_id, run_id, milestone_id, node_id, provider, channel, text, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["log_id"],
                    row["kanban_id"],
                    row["run_id"],
                    row["milestone_id"],
                    row["node_id"],
                    row["provider"],
                    row["channel"],
                    row["text"],
                    row["ts"],
                ),
            )
            if max_per_run > 0:
                if row["run_id"]:
                    await conn.execute(
                        """
                        DELETE FROM card_logs
                        WHERE run_id = ? AND id NOT IN (
                            SELECT id FROM card_logs WHERE run_id = ? ORDER BY id DESC LIMIT ?
                        )
                        """,
                        (row["run_id"], row["run_id"], max_per_run),
                    )
                else:
                    await conn.execute(
                        """
                        DELETE FROM card_logs
                        WHERE kanban_id = ? AND run_id = '' AND id NOT IN (
                            SELECT id FROM card_logs WHERE kanban_id = ? AND run_id = '' ORDER BY id DESC LIMIT ?
                        )
                        """,
                        (row["kanban_id"], row["kanban_id"], max_per_run),
                    )
            await conn.commit()
        return row

    async def list_card_logs(
        self, kanban_id: str, *, run_id: str | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 2000))
        conn = await self._get_connection()
        async with self._lock:
            if run_id is not None:
                cursor = await conn.execute(
                    """
                    SELECT log_id, kanban_id, run_id, milestone_id, node_id, provider, channel, text, ts
                    FROM card_logs
                    WHERE kanban_id = ? AND run_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (kanban_id, run_id, bounded_limit),
                )
            else:
                cursor = await conn.execute(
                    """
                    SELECT log_id, kanban_id, run_id, milestone_id, node_id, provider, channel, text, ts
                    FROM card_logs
                    WHERE kanban_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (kanban_id, bounded_limit),
                )
            rows = await cursor.fetchall()
        rows.reverse()
        return [
            {
                "event_type": "CARD_LOG",
                "log_id": r[0],
                "kanban_id": r[1],
                "run_id": r[2],
                "milestone_id": r[3],
                "node_id": r[4],
                "provider": r[5],
                "channel": r[6],
                "text": r[7],
                "ts": r[8],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Dynamic Agent Orchestration & Resource Management migrations/CRUD
    # ------------------------------------------------------------------

    @staticmethod
    async def _run_dynamic_migrations(connection: aiosqlite.Connection) -> None:
        """Idempotently create dynamic orchestration tables and record migration."""
        await connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY NOT NULL,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dynamic_providers (
                provider_id TEXT PRIMARY KEY NOT NULL,
                updated_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS model_capability_profiles (
                profile_key TEXT PRIMARY KEY NOT NULL,
                provider_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS model_cap_profiles_provider_idx
                ON model_capability_profiles(provider_id, model_id);
            CREATE TABLE IF NOT EXISTS dynamic_role_policies (
                role TEXT PRIMARY KEY NOT NULL,
                updated_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS allowance_pools (
                pool_id TEXT PRIMARY KEY NOT NULL,
                provider_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS allowance_pools_provider_idx
                ON allowance_pools(provider_id);
            CREATE TABLE IF NOT EXISTS resource_reservations (
                reservation_id TEXT PRIMARY KEY NOT NULL,
                pool_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS resource_reservations_pool_idx
                ON resource_reservations(pool_id, status);
            CREATE TABLE IF NOT EXISTS spending_limits (
                config_id TEXT PRIMARY KEY NOT NULL,
                scope_type TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS spending_limits_scope_idx
                ON spending_limits(scope_type, scope_id);
            CREATE TABLE IF NOT EXISTS execution_checkpoints (
                checkpoint_id TEXT PRIMARY KEY NOT NULL,
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                step_index INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS execution_checkpoints_run_idx
                ON execution_checkpoints(run_id, task_id, step_index);
            CREATE TABLE IF NOT EXISTS authoritative_leases (
                lease_key TEXT PRIMARY KEY NOT NULL,
                owner_id TEXT NOT NULL,
                fence_token INTEGER NOT NULL,
                acquired_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS failover_events (
                event_id TEXT PRIMARY KEY NOT NULL,
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS failover_events_run_idx
                ON failover_events(run_id, occurred_at);
            CREATE TABLE IF NOT EXISTS assignment_decisions (
                decision_id TEXT PRIMARY KEY NOT NULL,
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                decided_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS assignment_decisions_run_idx
                ON assignment_decisions(run_id, task_id, decided_at);
            CREATE TABLE IF NOT EXISTS performance_outcomes (
                outcome_id TEXT PRIMARY KEY NOT NULL,
                profile_key TEXT NOT NULL,
                role TEXT NOT NULL,
                run_id TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS performance_outcomes_profile_idx
                ON performance_outcomes(profile_key, role, recorded_at);
            CREATE TABLE IF NOT EXISTS project_provider_policies (
                project_id TEXT PRIMARY KEY NOT NULL,
                updated_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS governance_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE NOT NULL,
                project_id TEXT NOT NULL,
                action TEXT NOT NULL,
                created_at TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS governance_audit_project_idx
                ON governance_audit_log(project_id, id);
            """
        )
        await connection.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            ("dynamic_v1", datetime.now(timezone.utc).isoformat()),
        )

    # --- dynamic_providers ---

    async def upsert_dynamic_provider(self, provider: ProviderDescriptor) -> ProviderDescriptor:
        provider = ProviderDescriptor.model_validate(
            provider.model_dump() if isinstance(provider, ProviderDescriptor) else provider
        )
        await self._write(
            """INSERT INTO dynamic_providers (provider_id, updated_at, data) VALUES (?, ?, ?)
               ON CONFLICT(provider_id) DO UPDATE SET updated_at=excluded.updated_at, data=excluded.data""",
            (provider.provider_id, provider.updated_at.isoformat(), provider.model_dump_json()),
        )
        return provider

    async def get_dynamic_provider(self, provider_id: str) -> ProviderDescriptor | None:
        rows = await self._read("SELECT data FROM dynamic_providers WHERE provider_id=?", (provider_id,))
        return ProviderDescriptor.model_validate_json(rows[0][0]) if rows else None

    async def list_dynamic_providers(self) -> list[ProviderDescriptor]:
        rows = await self._read("SELECT data FROM dynamic_providers ORDER BY provider_id")
        providers = [ProviderDescriptor.model_validate_json(row[0]) for row in rows]
        # Rows saved before a CLI was retired must never be routed to again.
        return [item for item in providers if item.provider_id not in RETIRED_PROVIDERS]

    # --- model_capability_profiles ---

    async def upsert_capability_profile(self, profile: ModelCapabilityProfile) -> ModelCapabilityProfile:
        profile = ModelCapabilityProfile.model_validate(
            profile.model_dump() if isinstance(profile, ModelCapabilityProfile) else profile
        )
        await self._write(
            """INSERT INTO model_capability_profiles (profile_key, provider_id, model_id, updated_at, data)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(profile_key) DO UPDATE SET
                 provider_id=excluded.provider_id,
                 model_id=excluded.model_id,
                 updated_at=excluded.updated_at,
                 data=excluded.data""",
            (
                profile.profile_key,
                profile.provider_id,
                profile.model_id,
                profile.updated_at.isoformat(),
                profile.model_dump_json(),
            ),
        )
        return profile

    async def get_capability_profile(self, profile_key: str) -> ModelCapabilityProfile | None:
        rows = await self._read(
            "SELECT data FROM model_capability_profiles WHERE profile_key=?", (profile_key,)
        )
        return ModelCapabilityProfile.model_validate_json(rows[0][0]) if rows else None

    async def list_capability_profiles(
        self, provider_id: str | None = None
    ) -> list[ModelCapabilityProfile]:
        if provider_id is not None:
            rows = await self._read(
                "SELECT data FROM model_capability_profiles WHERE provider_id=? ORDER BY profile_key",
                (provider_id,),
            )
        else:
            rows = await self._read("SELECT data FROM model_capability_profiles ORDER BY profile_key")
        return [ModelCapabilityProfile.model_validate_json(row[0]) for row in rows]

    # --- dynamic_role_policies ---

    async def upsert_role_policy(self, policy: RolePolicy) -> RolePolicy:
        policy = RolePolicy.model_validate(
            policy.model_dump() if isinstance(policy, RolePolicy) else policy
        )
        await self._write(
            """INSERT INTO dynamic_role_policies (role, updated_at, data) VALUES (?, ?, ?)
               ON CONFLICT(role) DO UPDATE SET updated_at=excluded.updated_at, data=excluded.data""",
            (policy.role, policy.updated_at.isoformat(), policy.model_dump_json()),
        )
        return policy

    async def get_role_policy(self, role: str) -> RolePolicy | None:
        rows = await self._read("SELECT data FROM dynamic_role_policies WHERE role=?", (role,))
        return RolePolicy.model_validate_json(rows[0][0]) if rows else None

    async def list_role_policies(self) -> list[RolePolicy]:
        rows = await self._read("SELECT data FROM dynamic_role_policies ORDER BY role")
        return [RolePolicy.model_validate_json(row[0]) for row in rows]

    # --- allowance_pools ---

    async def upsert_allowance_pool(self, pool: AllowancePool) -> AllowancePool:
        pool = AllowancePool.model_validate(
            pool.model_dump() if isinstance(pool, AllowancePool) else pool
        )
        await self._write(
            """INSERT INTO allowance_pools (pool_id, provider_id, updated_at, data) VALUES (?, ?, ?, ?)
               ON CONFLICT(pool_id) DO UPDATE SET
                 provider_id=excluded.provider_id,
                 updated_at=excluded.updated_at,
                 data=excluded.data""",
            (pool.pool_id, pool.provider_id, pool.updated_at.isoformat(), pool.model_dump_json()),
        )
        return pool

    async def get_allowance_pool(self, pool_id: str) -> AllowancePool | None:
        rows = await self._read("SELECT data FROM allowance_pools WHERE pool_id=?", (pool_id,))
        return AllowancePool.model_validate_json(rows[0][0]) if rows else None

    async def list_allowance_pools(self, provider_id: str | None = None) -> list[AllowancePool]:
        if provider_id is not None:
            rows = await self._read(
                "SELECT data FROM allowance_pools WHERE provider_id=? ORDER BY pool_id", (provider_id,)
            )
        else:
            rows = await self._read("SELECT data FROM allowance_pools ORDER BY pool_id")
        return [AllowancePool.model_validate_json(row[0]) for row in rows]

    # --- resource_reservations ---

    async def upsert_resource_reservation(self, reservation: ResourceReservation) -> ResourceReservation:
        reservation = ResourceReservation.model_validate(
            reservation.model_dump() if isinstance(reservation, ResourceReservation) else reservation
        )
        await self._write(
            """INSERT INTO resource_reservations (reservation_id, pool_id, run_id, status, created_at, data)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(reservation_id) DO UPDATE SET
                 status=excluded.status,
                 data=excluded.data""",
            (
                reservation.reservation_id,
                reservation.pool_id,
                reservation.run_id,
                reservation.status,
                reservation.created_at.isoformat(),
                reservation.model_dump_json(),
            ),
        )
        return reservation

    async def list_resource_reservations(
        self, *, pool_id: str | None = None, run_id: str | None = None
    ) -> list[ResourceReservation]:
        if pool_id is not None:
            rows = await self._read(
                "SELECT data FROM resource_reservations WHERE pool_id=? ORDER BY created_at", (pool_id,)
            )
        elif run_id is not None:
            rows = await self._read(
                "SELECT data FROM resource_reservations WHERE run_id=? ORDER BY created_at", (run_id,)
            )
        else:
            rows = await self._read("SELECT data FROM resource_reservations ORDER BY created_at")
        return [ResourceReservation.model_validate_json(row[0]) for row in rows]

    # --- spending_limits ---

    async def upsert_spending_limit(self, limit: SpendingLimitConfig) -> SpendingLimitConfig:
        limit = SpendingLimitConfig.model_validate(
            limit.model_dump() if isinstance(limit, SpendingLimitConfig) else limit
        )
        await self._write(
            """INSERT INTO spending_limits (config_id, scope_type, scope_id, updated_at, data)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(scope_type, scope_id) DO UPDATE SET
                 updated_at=excluded.updated_at,
                 data=excluded.data""",
            (
                limit.config_id,
                limit.scope_type,
                limit.scope_id,
                limit.updated_at.isoformat(),
                limit.model_dump_json(),
            ),
        )
        return limit

    async def get_spending_limit(self, scope_type: str, scope_id: str) -> SpendingLimitConfig | None:
        rows = await self._read(
            "SELECT data FROM spending_limits WHERE scope_type=? AND scope_id=?",
            (scope_type, scope_id),
        )
        return SpendingLimitConfig.model_validate_json(rows[0][0]) if rows else None

    # --- execution_checkpoints ---

    async def save_execution_checkpoint(self, checkpoint: ExecutionCheckpoint) -> ExecutionCheckpoint:
        checkpoint = ExecutionCheckpoint.model_validate(
            checkpoint.model_dump() if isinstance(checkpoint, ExecutionCheckpoint) else checkpoint
        )
        await self._write(
            """INSERT INTO execution_checkpoints (checkpoint_id, run_id, task_id, step_index, created_at, data)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(checkpoint_id) DO UPDATE SET data=excluded.data""",
            (
                checkpoint.checkpoint_id,
                checkpoint.run_id,
                checkpoint.task_id,
                checkpoint.step_index,
                checkpoint.created_at.isoformat(),
                checkpoint.model_dump_json(),
            ),
        )
        return checkpoint

    async def get_latest_checkpoint(self, run_id: str, task_id: str) -> ExecutionCheckpoint | None:
        rows = await self._read(
            """SELECT data FROM execution_checkpoints
               WHERE run_id=? AND task_id=?
               ORDER BY step_index DESC, created_at DESC LIMIT 1""",
            (run_id, task_id),
        )
        return ExecutionCheckpoint.model_validate_json(rows[0][0]) if rows else None

    # --- authoritative_leases (atomic fencing token) ---

    async def acquire_authoritative_lease(
        self,
        lease_key: str,
        owner_id: str,
        *,
        ttl_seconds: int = 60,
        metadata: dict[str, Any] | None = None,
    ) -> AuthoritativeLease | None:
        """Atomically acquire or re-acquire an expired lease, incrementing fence_token."""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=max(1, ttl_seconds))
        conn = await self._get_connection()
        async with self._lock:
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
                    if existing_exp > now and existing_owner != owner_id:
                        await conn.rollback()
                        return None
                    new_fence = int(existing_fence) + 1
                else:
                    new_fence = 1

                lease = AuthoritativeLease(
                    lease_key=lease_key,
                    owner_id=owner_id,
                    fence_token=new_fence,
                    acquired_at=now,
                    expires_at=expires_at,
                    metadata=metadata or {},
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

    async def renew_authoritative_lease(
        self,
        lease_key: str,
        owner_id: str,
        fence_token: int,
        *,
        ttl_seconds: int = 60,
    ) -> AuthoritativeLease | None:
        """Renew an active lease only if owner_id and fence_token match and not expired."""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=max(1, ttl_seconds))
        conn = await self._get_connection()
        async with self._lock:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    "SELECT owner_id, fence_token, expires_at, data FROM authoritative_leases WHERE lease_key=?",
                    (lease_key,),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await conn.rollback()
                    return None
                existing_owner, existing_fence, existing_exp_str, raw_data = row
                existing_exp = datetime.fromisoformat(existing_exp_str.replace("Z", "+00:00"))
                if existing_owner != owner_id or int(existing_fence) != fence_token or existing_exp <= now:
                    await conn.rollback()
                    return None
                lease = AuthoritativeLease.model_validate_json(raw_data)
                lease = lease.model_copy(update={"expires_at": expires_at})
                await conn.execute(
                    "UPDATE authoritative_leases SET expires_at=?, data=? WHERE lease_key=?",
                    (lease.expires_at.isoformat(), lease.model_dump_json(), lease_key),
                )
                await conn.commit()
                return lease
            except BaseException:
                await conn.rollback()
                raise

    async def release_authoritative_lease(
        self, lease_key: str, owner_id: str, fence_token: int
    ) -> bool:
        """Release a lease only if owner_id and fence_token match."""
        count = await self._write(
            "DELETE FROM authoritative_leases WHERE lease_key=? AND owner_id=? AND fence_token=?",
            (lease_key, owner_id, fence_token),
        )
        return count > 0

    async def get_authoritative_lease(self, lease_key: str) -> AuthoritativeLease | None:
        """Return the current authoritative lease for ``lease_key``, or None."""
        rows = await self._read(
            "SELECT data FROM authoritative_leases WHERE lease_key=?",
            (lease_key,),
        )
        return AuthoritativeLease.model_validate_json(rows[0][0]) if rows else None

    async def list_authoritative_leases(
        self, active_only: bool = True
    ) -> list[AuthoritativeLease]:
        """List authoritative leases, optionally filtering to currently active ones."""
        rows = await self._read(
            "SELECT data FROM authoritative_leases ORDER BY lease_key"
        )
        leases = [AuthoritativeLease.model_validate_json(row[0]) for row in rows]
        if active_only:
            return [lease for lease in leases if lease.is_active]
        return leases

    async def reclaim_stale_leases(
        self,
        now: datetime | None = None,
        owner_prefix: str | None = None,
    ) -> int:
        """Delete expired leases (and optionally leases matching ``owner_prefix``)."""
        cutoff = now or datetime.now(timezone.utc)
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=timezone.utc)
        conn = await self._get_connection()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT lease_key, owner_id, expires_at FROM authoritative_leases"
            )
            rows = await cursor.fetchall()
            stale_keys: list[str] = []
            for lease_key, owner_id, expires_raw in rows:
                expires_at = datetime.fromisoformat(expires_raw)
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=timezone.utc)
                if expires_at <= cutoff or (
                    owner_prefix is not None and str(owner_id).startswith(owner_prefix)
                ):
                    stale_keys.append(lease_key)
            if not stale_keys:
                return 0
            placeholders = ",".join("?" for _ in stale_keys)
            cur = await conn.execute(
                f"DELETE FROM authoritative_leases WHERE lease_key IN ({placeholders})",
                tuple(stale_keys),
            )
            await conn.commit()
            return cur.rowcount or 0

    # --- failover_events ---

    async def record_failover_event(self, event: FailoverEvent) -> FailoverEvent:
        event = FailoverEvent.model_validate(
            event.model_dump() if isinstance(event, FailoverEvent) else event
        )
        await self._write(
            "INSERT INTO failover_events (event_id, run_id, task_id, occurred_at, data) VALUES (?, ?, ?, ?, ?)",
            (
                event.event_id,
                event.run_id,
                event.task_id,
                event.occurred_at.isoformat(),
                event.model_dump_json(),
            ),
        )
        return event

    async def list_failover_events(self, run_id: str) -> list[FailoverEvent]:
        rows = await self._read(
            "SELECT data FROM failover_events WHERE run_id=? ORDER BY occurred_at", (run_id,)
        )
        return [FailoverEvent.model_validate_json(row[0]) for row in rows]

    # --- assignment_decisions ---

    async def record_assignment_decision(self, decision: AssignmentDecision) -> AssignmentDecision:
        decision = AssignmentDecision.model_validate(
            decision.model_dump() if isinstance(decision, AssignmentDecision) else decision
        )
        await self._write(
            "INSERT INTO assignment_decisions (decision_id, run_id, task_id, decided_at, data) VALUES (?, ?, ?, ?, ?)",
            (
                decision.decision_id,
                decision.run_id,
                decision.task_id,
                decision.decided_at.isoformat(),
                decision.model_dump_json(),
            ),
        )
        return decision

    async def list_assignment_decisions(
        self, run_id: str, *, task_id: str | None = None
    ) -> list[AssignmentDecision]:
        if task_id is not None:
            rows = await self._read(
                "SELECT data FROM assignment_decisions WHERE run_id=? AND task_id=? ORDER BY decided_at",
                (run_id, task_id),
            )
        else:
            rows = await self._read(
                "SELECT data FROM assignment_decisions WHERE run_id=? ORDER BY decided_at", (run_id,)
            )
        return [AssignmentDecision.model_validate_json(row[0]) for row in rows]

    # --- performance_outcomes ---

    async def record_performance_outcome(
        self, outcome: AssignmentOutcomeRecord
    ) -> AssignmentOutcomeRecord:
        outcome = AssignmentOutcomeRecord.model_validate(
            outcome.model_dump() if isinstance(outcome, AssignmentOutcomeRecord) else outcome
        )
        await self._write(
            """INSERT INTO performance_outcomes
               (outcome_id, profile_key, role, run_id, recorded_at, data)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                outcome.outcome_id,
                outcome.profile_key,
                outcome.role,
                outcome.run_id,
                outcome.recorded_at.isoformat(),
                outcome.model_dump_json(),
            ),
        )
        return outcome

    async def list_performance_outcomes(
        self, *, profile_key: str | None = None, role: str | None = None
    ) -> list[AssignmentOutcomeRecord]:
        if profile_key is not None and role is not None:
            rows = await self._read(
                "SELECT data FROM performance_outcomes WHERE profile_key=? AND role=? ORDER BY recorded_at",
                (profile_key, role),
            )
        elif profile_key is not None:
            rows = await self._read(
                "SELECT data FROM performance_outcomes WHERE profile_key=? ORDER BY recorded_at",
                (profile_key,),
            )
        elif role is not None:
            rows = await self._read(
                "SELECT data FROM performance_outcomes WHERE role=? ORDER BY recorded_at",
                (role,),
            )
        else:
            rows = await self._read("SELECT data FROM performance_outcomes ORDER BY recorded_at")
        return [AssignmentOutcomeRecord.model_validate_json(row[0]) for row in rows]

    # --- project_provider_policies ---

    async def upsert_project_provider_policy(
        self, policy: ProjectProviderPolicy
    ) -> ProjectProviderPolicy:
        policy = ProjectProviderPolicy.model_validate(
            policy.model_dump() if isinstance(policy, ProjectProviderPolicy) else policy
        )
        await self._write(
            """INSERT INTO project_provider_policies (project_id, updated_at, data) VALUES (?, ?, ?)
               ON CONFLICT(project_id) DO UPDATE SET updated_at=excluded.updated_at, data=excluded.data""",
            (policy.project_id, policy.updated_at.isoformat(), policy.model_dump_json()),
        )
        return policy

    async def get_project_provider_policy(self, project_id: str) -> ProjectProviderPolicy | None:
        rows = await self._read(
            "SELECT data FROM project_provider_policies WHERE project_id=?", (project_id,)
        )
        return ProjectProviderPolicy.model_validate_json(rows[0][0]) if rows else None

    # --- governance_audit_log ---

    async def append_governance_audit_event(self, event: GovernanceAuditEvent) -> GovernanceAuditEvent:
        event = GovernanceAuditEvent.model_validate(
            event.model_dump() if isinstance(event, GovernanceAuditEvent) else event
        )
        await self._write(
            """INSERT INTO governance_audit_log (event_id, project_id, action, created_at, data)
               VALUES (?, ?, ?, ?, ?)""",
            (
                event.event_id,
                event.project_id,
                event.action,
                event.created_at.isoformat(),
                event.model_dump_json(),
            ),
        )
        return event

    async def list_governance_audit_events(
        self, project_id: str | None = None, *, limit: int = 200
    ) -> list[GovernanceAuditEvent]:
        bounded_limit = max(1, min(int(limit), 2000))
        if project_id is not None:
            rows = await self._read(
                """SELECT data FROM governance_audit_log
                   WHERE project_id=? ORDER BY id DESC LIMIT ?""",
                (project_id, bounded_limit),
            )
        else:
            rows = await self._read(
                "SELECT data FROM governance_audit_log ORDER BY id DESC LIMIT ?", (bounded_limit,)
            )
        rows.reverse()
        return [GovernanceAuditEvent.model_validate_json(row[0]) for row in rows]
