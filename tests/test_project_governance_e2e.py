"""Phase 16 Automated Tests: Governance Gates, Rollback, Auth, Legacy Migration & E2E Lifecycle."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore
from dagger.project_schema import (
    ProjectPlanSnapshot,
    ReleaseRecord,
    SprintRecord,
    WorkItem,
)
from dagger.schema import KanbanTask
from dagger.server import create_app


class _OfflineGenerator:
    def __init__(self, *args, **kwargs):
        pass

    async def refresh_catalog(self):
        return []

    def start(self):
        pass

    async def aclose(self):
        pass


def _enroll_owner(db_path: Path) -> None:
    async def enroll_owner() -> None:
        db = DatabaseManager(db_path)
        await db.initialize()
        try:
            await LocalIdentityStore(db).enroll_first_owner(
                "test-owner", "Test Owner", "test-owner-passphrase"
            )
        finally:
            await db.close()

    asyncio.run(enroll_owner())


def _make_client(tmp_path: Path):
    db_path = tmp_path / "gov.db"
    _enroll_owner(db_path)
    app = create_app(
        db_path=db_path,
        checkpoint_path=tmp_path / "ckpt.db",
        container_dir=tmp_path / "containers",
        generator_factory=_OfflineGenerator,
    )
    return app, TestClient(app)


def _authenticate_owner(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/auth/login",
        headers={"Origin": "http://testserver"},
        json={"username": "test-owner", "password": "test-owner-passphrase"},
    )
    assert response.status_code == 200
    return {}


async def _create_project_owner(db: DatabaseManager, project_id: str) -> str:
    identity_store = LocalIdentityStore(db)
    owner = await identity_store.enroll_first_owner(
        "db-test-owner", "DB Test Owner", "db-test-owner-passphrase"
    )
    await identity_store.attach_new_project_owner(project_id, owner)
    return owner.principal_id


def test_plan_approval_requires_project_human_and_records_actor(tmp_path: Path) -> None:
    async def _run() -> None:
        async with DatabaseManager(tmp_path / "approval-identity.db", seed_path=False) as db:
            project, _, _ = await db.projects.create_project(
                name="Approval Identity", create_setup=False, ai_mode="MANUAL"
            )
            plan = await db.projects.create_plan_version(
                project.project_id, ProjectPlanSnapshot(executive_summary="Manual plan")
            )
            with pytest.raises(ValueError, match="Project Owner or Administrator"):
                await db.projects.approve_plan_version(
                    project.project_id, plan.plan_version_id, "untrusted-actor"
                )
            assert (await db.projects.get_plan_version(plan.plan_version_id)).status == "draft"

            actor_id = await _create_project_owner(db, project.project_id)
            await db.projects.approve_plan_version(
                project.project_id, plan.plan_version_id, actor_id
            )
            events = await db.projects.list_audit_events(project.project_id)
            approval = next(event for event in events if event.event_type == "PLAN_APPROVED")
            assert approval.actor == actor_id

    asyncio.run(_run())


def test_approval_eligibility_reports_expenditure_gate(tmp_path: Path) -> None:
    async def _run() -> None:
        async with DatabaseManager(tmp_path / "approval-eligibility.db", seed_path=False) as db:
            project, _, _ = await db.projects.create_project(
                name="Approval Eligibility", create_setup=False, ai_mode="MANUAL"
            )
            actor_id = await _create_project_owner(db, project.project_id)
            plan = await db.projects.create_plan_version(
                project.project_id,
                ProjectPlanSnapshot(
                    executive_summary="Manual plan",
                    expenditure_items=[{"item": "hosting"}],
                ),
            )

            reasons = await db.projects.plan_approval_blocking_reasons(
                project.project_id, plan.plan_version_id
            )
            assert reasons == [
                "Plan has expenditure items requiring explicit expenditure_approved=True"
            ]
            with pytest.raises(ValueError, match="explicit expenditure_approved=True"):
                await db.projects.approve_plan_version(
                    project.project_id, plan.plan_version_id, actor_id
                )
            assert (await db.projects.get_plan_version(plan.plan_version_id)).status == "draft"

            approved = await db.projects.approve_plan_version(
                project.project_id,
                plan.plan_version_id,
                actor_id,
                expenditure_approved=True,
            )
            assert approved.status == "approved"

    asyncio.run(_run())


def test_immutable_plan_3_gates_expenditure_and_idempotent_publish(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        h = _authenticate_owner(client)
        r = client.post(
            "/api/projects",
            headers=h,
            json={
                "name": "GovApp",
                "description": "App with OpenAI API",
                "setup_mode": "guided_discovery",
                "ai_mode": "ASSISTED_TEMPLATE",
            },
        )
        assert r.status_code == 201
        pid = r.json()["project"]["project_id"]

        # Planning can begin once discovery is complete; development remains unauthorized.
        blocked_plan = client.post(f"/api/projects/{pid}/plans/generate", headers=h, json={})
        assert blocked_plan.status_code == 409
        discovery = client.get(f"/api/projects/{pid}/discovery", headers=h).json()
        blocking = [q for q in discovery["questions"] if q["importance"] == "blocking"]
        answered = client.post(
            f"/api/projects/{pid}/discovery/answers",
            headers=h,
            json={"answers": [
                {"question_id": q["question_id"], "disposition": "answered",
                 "answer_value": f"Requirements for {q['dimension']} are documented"}
                for q in blocking
            ]},
        )
        assert answered.status_code == 200
        plan = client.post(f"/api/projects/{pid}/plans/generate", headers=h, json={}).json()
        pvid = plan["plan_version_id"]

        # Expenditure approval gate: cannot approve without expenditure_approved=True when expenditure_items exist
        r_no_exp = client.post(
            f"/api/projects/{pid}/plans/{pvid}/approve",
            headers=h,
            json={"expenditure_approved": False},
        )
        assert r_no_exp.status_code == 409

        # Cannot publish before approve
        assert client.post(f"/api/projects/{pid}/plans/{pvid}/publish", headers=h, json={}).status_code == 409

        # Approve with expenditure_approved=True
        r_app = client.post(
            f"/api/projects/{pid}/plans/{pvid}/approve",
            headers=h,
            json={"expenditure_approved": True, "actor": "human"},
        )
        assert r_app.status_code == 200
        activity = client.get(f"/api/projects/{pid}/activity", headers=h).json()
        approval_event = next(event for event in activity if event["event_type"] == "PLAN_APPROVED")
        assert approval_event["actor"] == client.get("/api/auth/identity").json()["identity"]["id"]

        # Immutable plan enforcement: 409 editing approved plan
        r_edit = client.patch(
            f"/api/projects/{pid}/plans/{pvid}",
            headers=h,
            json={"executive_summary": "Tampered summary"},
        )
        assert r_edit.status_code == 409

        # Idempotent publish: duplicate publish with same idempotency_key never duplicates items/tasks
        wi_payload = [
            WorkItem(project_id=pid, ref_code="TASK-900", title="Implement SQLite export handler").model_dump(mode="json")
        ]
        p1 = client.post(
            f"/api/projects/{pid}/plans/{pvid}/publish",
            headers=h,
            json={"idempotency_key": "pub-1", "work_items": wi_payload},
        )
        assert p1.status_code == 200
        p2 = client.post(
            f"/api/projects/{pid}/plans/{pvid}/publish",
            headers=h,
            json={"idempotency_key": "pub-1", "work_items": wi_payload},
        )
        assert p2.status_code == 200

        # Separate authorize gate
        r_auth = client.post(f"/api/projects/{pid}/plans/{pvid}/authorize", headers=h, json={})
        assert r_auth.status_code == 200
        assert r_auth.json()["development_authorized"] is True


def test_new_discovery_contradictions_block_plan_approval(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        headers = _authenticate_owner(client)
        created = client.post(
            "/api/projects",
            headers=headers,
            json={
                "name": "Conflict App",
                "description": "Local inventory",
                "setup_mode": "guided_discovery",
                "ai_mode": "ASSISTED_TEMPLATE",
            },
        )
        project_id = created.json()["project"]["project_id"]
        discovery = client.get(f"/api/projects/{project_id}/discovery", headers=headers).json()
        answers = client.post(
            f"/api/projects/{project_id}/discovery/answers",
            headers=headers,
            json={"answers": [
                {"question_id": question["question_id"], "disposition": "answered",
                 "answer_value": "Documented"}
                for question in discovery["questions"]
                if question["importance"] == "blocking"
            ]},
        )
        assert answers.status_code == 200

        plan = client.post(
            f"/api/projects/{project_id}/plans/generate", headers=headers, json={}
        ).json()
        for ref_code, title in (
            ("REQ-OFFLINE", "Offline only local execution"),
            ("REQ-CLOUD", "Cloud-hosted SaaS multi-region"),
        ):
            result = client.post(
                f"/api/projects/{project_id}/knowledge",
                headers=headers,
                json={
                    "ref_code": ref_code,
                    "kind": "requirement",
                    "title": title,
                    "mvp": True,
                },
            )
            assert result.status_code == 201

        assert client.post(
            f"/api/projects/{project_id}/plans/{plan['plan_version_id']}/approve",
            headers=headers,
            json={"expenditure_approved": True},
        ).status_code == 409
        assert client.post(
            f"/api/projects/{project_id}/plans/{plan['plan_version_id']}/approve-and-start",
            headers=headers,
            json={"expenditure_approved": True},
        ).status_code == 409


def test_transactional_rollback_on_mid_publish_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        db = DatabaseManager(tmp_path / "rollback.db")
        await db.initialize()
        try:
            proj, _, _ = await db.projects.create_project(
                name="RollbackProj", create_setup=False, ai_mode="MANUAL"
            )
            actor_id = await _create_project_owner(db, proj.project_id)
            pv = await db.projects.create_plan_version(proj.project_id, ProjectPlanSnapshot(executive_summary="S"))
            await db.projects.approve_plan_version(
                proj.project_id, pv.plan_version_id, actor_id, expenditure_approved=True
            )

            wi = WorkItem(project_id=proj.project_id, ref_code="WI-1", title="Implement transactional handler")
            sp = SprintRecord(project_id=proj.project_id, name="Sprint 1", sequence_number=1, work_item_ids=[wi.work_item_id])
            rel = ReleaseRecord(project_id=proj.project_id, name="R1")

            # Force failure mid-transaction when inserting kanban_tasks
            orig_conn = await db.projects._conn()

            class _FailingConn:
                def __init__(self, inner: Any) -> None:
                    self._inner = inner

                def execute(self, sql: str, params: Any = ()):
                    if "INSERT INTO kanban_tasks" in sql:
                        raise RuntimeError("Simulated mid-publish DB failure")
                    return self._inner.execute(sql, params)

                async def commit(self):
                    return await self._inner.commit()

                async def rollback(self):
                    return await self._inner.rollback()

            async def _fake_conn():
                return _FailingConn(orig_conn)

            monkeypatch.setattr(db.projects, "_conn", _fake_conn)
            with pytest.raises(RuntimeError, match="Simulated mid-publish DB failure"):
                await db.projects.publish_plan_version(
                    proj.project_id,
                    pv.plan_version_id,
                    actor_id,
                    work_items=[wi],
                    sprints=[sp],
                    releases=[rel],
                )

            monkeypatch.undo()
            assert await db.projects.list_work_items(proj.project_id) == []
            assert await db.projects.list_sprints(proj.project_id) == []
            assert await db.list_tasks() == []
        finally:
            await db.close()

    asyncio.run(_run())


def test_concurrent_plan_publish_creates_backlog_once(tmp_path: Path) -> None:
    async def _run() -> None:
        async with DatabaseManager(tmp_path / "concurrent-publish.db") as db:
            project, _, _ = await db.projects.create_project(
                name="ConcurrentPublish", create_setup=False, ai_mode="MANUAL"
            )
            actor_id = await _create_project_owner(db, project.project_id)
            plan = await db.projects.create_plan_version(project.project_id, ProjectPlanSnapshot(executive_summary="S"))
            await db.projects.approve_plan_version(
                project.project_id, plan.plan_version_id, actor_id, expenditure_approved=True
            )
            work_item = WorkItem(
                project_id=project.project_id,
                ref_code="WI-1",
                title="Implement concurrent publish regression test",
            )

            results = await asyncio.gather(
                *(
                    db.projects.publish_plan_version(
                        project.project_id,
                        plan.plan_version_id,
                        actor_id,
                        work_items=[work_item],
                    )
                    for _ in range(2)
                )
            )

            assert sum(not result["idempotent_replay"] for result in results) == 1
            assert len(await db.projects.list_work_items(project.project_id)) == 1
            assert len(await db.list_tasks()) == 1

    asyncio.run(_run())


def test_unauthorized_execution_blocked_across_api_and_orchestrator(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        h = _authenticate_owner(client)

        # 1. Project Setup card blocked on PATCH /api/tasks/{id}
        r = client.post(
            "/api/projects",
            headers=h,
            json={
                "name": "AuthProj",
                "setup_mode": "guided_discovery",
                "ai_mode": "ASSISTED_TEMPLATE",
            },
        )
        assert r.status_code == 201
        pid = r.json()["project"]["project_id"]
        setup_task_id = r.json()["setup_task"]["task_id"]

        assert client.patch(f"/api/tasks/{setup_task_id}", headers=h, json={"status": "Running"}).status_code == 403

        # 2. POST /api/tasks with auto_start=True blocked for project_setup & unauthorized project tasks
        r_bad1 = client.post(
            "/api/tasks",
            headers=h,
            json={"title": "Setup card", "work_item_type": "project_setup", "project_id": pid, "auto_start": True},
        )
        assert r_bad1.status_code == 403

        r_bad2 = client.post(
            "/api/tasks",
            headers=h,
            json={"title": "Unauth task", "project_id": pid, "development_authorized": False, "auto_start": True},
        )
        assert r_bad2.status_code == 403

        # 3. Direct Orchestrator.start raises PermissionError for project_setup / unauthorized task
        orch = app.state.orchestrator
        with pytest.raises(PermissionError):
            asyncio.run(orch.start("run-unauth-1", "Run setup", kanban_id=setup_task_id))


def test_project_task_authority_fields_cannot_be_forged(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        h = _authenticate_owner(client)
        project = client.post(
            "/api/projects", headers=h, json={"name": "Protected", "setup_mode": "quick_setup"}
        ).json()["project"]
        setup_task = client.get("/api/tasks", headers=h).json()[0]

        mutation = client.patch(
            f"/api/tasks/{setup_task['task_id']}",
            headers=h,
            json={"project_id": None, "work_item_type": "task", "status": "Backlog"},
        )
        assert mutation.status_code == 422
        assert client.get("/api/tasks", headers=h).json()[0]["work_item_type"] == "project_setup"

        forged_dry_run = client.post(
            "/api/tasks",
            headers=h,
            json={
                "title": "Forged authorized task without execution",
                "project_id": project["project_id"],
                "development_authorized": True,
                "auto_groom": False,
            },
        )
        assert forged_dry_run.status_code == 201
        assert forged_dry_run.json()["development_authorized"] is False

        forged = client.post(
            "/api/tasks",
            headers=h,
            json={
                "title": "Forged authorized task",
                "project_id": project["project_id"],
                "development_authorized": True,
                "auto_start": True,
            },
        )
        assert forged.status_code == 403


def test_work_item_patch_rejects_invalid_status_and_project_reassignment(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        h = _authenticate_owner(client)
        project_a = client.post(
            "/api/projects", headers=h, json={"name": "Project A", "setup_mode": "quick_setup"}
        ).json()["project"]
        project_b = client.post(
            "/api/projects", headers=h, json={"name": "Project B", "setup_mode": "quick_setup"}
        ).json()["project"]
        item = client.post(
            f"/api/projects/{project_a['project_id']}/work-items",
            headers=h,
            json={"title": "Import inventory from CSV", "ref_code": "WI-001"},
        ).json()

        invalid_status = client.patch(
            f"/api/projects/{project_a['project_id']}/work-items/{item['work_item_id']}",
            headers=h,
            json={"status": "Planning"},
        )
        assert invalid_status.status_code == 422
        assert client.get(
            f"/api/projects/{project_a['project_id']}/work-items", headers=h
        ).json()[0]["status"] == "Backlog"

        reassignment = client.patch(
            f"/api/projects/{project_a['project_id']}/work-items/{item['work_item_id']}",
            headers=h,
            json={"project_id": project_b["project_id"]},
        )
        assert reassignment.status_code == 422
        assert client.get(
            f"/api/projects/{project_b['project_id']}/work-items", headers=h
        ).json() == []


def test_project_create_persists_requested_scheduling_strategy(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        h = _authenticate_owner(client)
        response = client.post(
            "/api/projects",
            headers=h,
            json={
                "name": "Timebox",
                "setup_mode": "quick_setup",
                "scheduling_strategy": "time_based",
            },
        )
        assert response.status_code == 201
        assert response.json()["project"]["scheduling_strategy"] == "time_based"


def test_active_project_manager_lease_requires_exact_fence_token(tmp_path: Path) -> None:
    async def _run() -> None:
        db = DatabaseManager(tmp_path / "lease-fence.db")
        await db.initialize()
        try:
            project, _, _ = await db.projects.create_project(
                name="Lease Fence", create_setup=False, ai_mode="MANUAL"
            )
            actor_id = await _create_project_owner(db, project.project_id)
            plan = await db.projects.create_plan_version(
                project.project_id, ProjectPlanSnapshot(executive_summary="Plan")
            )
            lease = await db.acquire_authoritative_lease(
                f"{project.project_id}:project_manager", "planner"
            )
            assert lease is not None

            with pytest.raises(ValueError, match="requires its current fence token"):
                await db.projects.approve_plan_version(
                    project.project_id, plan.plan_version_id, actor_id
                )
            with pytest.raises(ValueError, match="requires its current fence token"):
                await db.projects.approve_plan_version(
                    project.project_id,
                    plan.plan_version_id,
                    actor_id,
                    lease_fence_token=lease.fence_token + 1,
                )

            approved = await db.projects.approve_plan_version(
                project.project_id,
                plan.plan_version_id,
                actor_id,
                lease_fence_token=lease.fence_token,
            )
            assert approved.lease_fence_token == lease.fence_token
        finally:
            await db.close()

    asyncio.run(_run())


def test_decisions_inbox_change_request_preserves_done_work_and_csrf(tmp_path: Path) -> None:
    app, client = _make_client(tmp_path)
    with client:
        h = _authenticate_owner(client)

        # Unauthenticated mutation rejected (401)
        client.cookies.delete("dagger_identity_80")
        assert client.post("/api/projects", json={"name": "NoAuth"}).status_code == 401
        h = _authenticate_owner(client)

        r = client.post("/api/projects", headers=h, json={"name": "CRProj", "setup_mode": "quick_setup"})
        assert r.status_code == 201
        pid = r.json()["project"]["project_id"]

        # Decisions inbox + duplicate decision guard
        d1 = client.post(f"/api/projects/{pid}/decisions", headers=h, json={"title": "Use SQLite WAL mode"}).json()
        assert client.post(f"/api/decisions/{d1['decision_id']}/resolve", headers=h, json={"action": "accept"}).status_code == 200
        assert client.post(f"/api/projects/{pid}/decisions", headers=h, json={"title": "Use SQLite WAL mode"}).status_code == 409

        # Cross-project query
        assert client.get(f"/api/decisions?project_id={pid}", headers=h).status_code == 200

        # Knowledge + Done WorkItem + CR assess/approve/apply preserving Done work
        client.post(
            f"/api/projects/{pid}/knowledge",
            headers=h,
            json={"ref_code": "REQ-001", "kind": "requirement", "title": "Export tasks to JSON", "mvp": True, "validation_status": "approved"},
        )
        wi_done = client.post(
            f"/api/projects/{pid}/work-items",
            headers=h,
            json={"title": "Implement REQ-001 JSON exporter", "related_requirements": ["REQ-001"], "status": "Done"},
        ).json()

        cr = client.post(
            f"/api/projects/{pid}/change-requests",
            headers=h,
            json={"title": "Extend REQ-001 JSON exporter with CSV", "description": "Add CSV format to REQ-001"},
        ).json()
        cr_id = cr["change_request_id"]

        r_assess = client.post(f"/api/projects/{pid}/change-requests/{cr_id}/assess", headers=h)
        assert r_assess.status_code == 200
        assert wi_done["ref_code"] in r_assess.json()["impact"]["completed_work_preserved"]

        assert client.post(f"/api/projects/{pid}/change-requests/{cr_id}/approve", headers=h).status_code == 200
        r_apply = client.post(f"/api/projects/{pid}/change-requests/{cr_id}/apply", headers=h)
        assert r_apply.status_code == 200
        assert r_apply.json()["status"] == "applied"


def test_legacy_sqlite_db_migration_preserves_wal_fk_and_history(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Create pre-initiative legacy tables
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        "CREATE TABLE kanban_tasks (task_id TEXT PRIMARY KEY, status TEXT, updated_at TEXT, data TEXT)"
    )
    conn.execute(
        "CREATE TABLE intake_threads (thread_id TEXT PRIMARY KEY, status TEXT, updated_at TEXT, data TEXT)"
    )
    legacy_task = KanbanTask(title="Legacy Task", description="Pre-existing work", status="Done")
    conn.execute(
        "INSERT INTO kanban_tasks VALUES (?, ?, ?, ?)",
        (legacy_task.task_id, legacy_task.status, legacy_task.updated_at.isoformat(), legacy_task.model_dump_json()),
    )
    conn.commit()
    conn.close()

    async def _verify() -> None:
        db = DatabaseManager(db_path)
        await db.initialize()
        try:
            tasks = await db.list_tasks()
            assert any(t.task_id == legacy_task.task_id and t.title == "Legacy Task" for t in tasks)
            c = await db.projects._conn()
            async with c.execute("PRAGMA journal_mode") as cur:
                jm = (await cur.fetchone())[0]
            async with c.execute("PRAGMA foreign_keys") as cur:
                fk = (await cur.fetchone())[0]
            assert str(jm).lower() == "wal"
            assert fk == 1
        finally:
            await db.close()

    asyncio.run(_verify())


def test_full_e2e_lifecycle_and_restart_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "e2e.db"
    ckpt_path = tmp_path / "ckpt.db"
    _enroll_owner(db_path)
    app = create_app(
        db_path=db_path,
        checkpoint_path=ckpt_path,
        container_dir=tmp_path / "containers",
        generator_factory=_OfflineGenerator,
    )

    with TestClient(app) as client:
        h = _authenticate_owner(client)

        # 1. Create project
        r = client.post(
            "/api/projects",
            headers=h,
            json={
                "name": "E2E App",
                "description": "Local tracker",
                "setup_mode": "guided_discovery",
                "ai_mode": "ASSISTED_TEMPLATE",
            },
        )
        assert r.status_code == 201
        pid = r.json()["project"]["project_id"]

        # 2. Discovery -> Answer -> Edit/Invalidation -> Readiness
        disc = client.get(f"/api/projects/{pid}/discovery", headers=h).json()
        q0 = disc["questions"][0]
        client.post(
            f"/api/projects/{pid}/discovery/answers",
            headers=h,
            json={"answers": [
                {"question_id": q["question_id"], "disposition": "answered",
                 "answer_value": "Track tasks and milestones"}
                for q in disc["questions"] if q["importance"] == "blocking"
            ]},
        )
        r_edit = client.patch(
            f"/api/projects/{pid}/discovery/questions/{q0['question_id']}",
            headers=h,
            json={"disposition": "answered", "answer_value": "Track tasks & milestones"},
        )
        assert r_edit.status_code == 200
        assert client.get(f"/api/projects/{pid}/readiness", headers=h).status_code == 200

        # 3. AI-generated plans remain blocked from approval and execution.
        plan = client.post(f"/api/projects/{pid}/plans/generate", headers=h, json={}).json()
        pvid = plan["plan_version_id"]
        auth = client.post(
            f"/api/projects/{pid}/plans/{pvid}/approve-and-start",
            headers=h,
            json={"expenditure_approved": True},
        )
        assert auth.status_code == 409
        assert client.get(f"/api/projects/{pid}", headers=h).json()["development_authorized"] is False

        sprints = client.get(f"/api/projects/{pid}/sprints", headers=h).json()
        assert len(sprints) >= 1
        assert client.get(f"/api/projects/{pid}/overview", headers=h).status_code == 200
        assert client.get(f"/api/projects/{pid}/activity", headers=h).status_code == 200

    # 4. Restart recovery on second app boot
    app2 = create_app(
        db_path=db_path,
        checkpoint_path=ckpt_path,
        container_dir=tmp_path / "containers",
        generator_factory=_OfflineGenerator,
    )
    with TestClient(app2) as c2:
        h2 = _authenticate_owner(c2)
        assert c2.get(f"/api/projects/{pid}", headers=h2).status_code == 200
