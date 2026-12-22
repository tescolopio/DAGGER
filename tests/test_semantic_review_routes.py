"""Offline tests for the project-scoped semantic review API."""

from pathlib import Path
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from dagger.db import DatabaseManager
from dagger.project_schema import KnowledgeItem, ProjectPlanSnapshot, WorkItem
from dagger.server_project import create_project_router


@pytest.mark.asyncio
async def test_review_routes_scope_requests_and_reject_client_outcomes(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "routes.db", seed_path=False) as db:
        project, _, _ = await db.projects.create_project("Project", create_setup=False)
        other, _, _ = await db.projects.create_project("Other", create_setup=False)
        requirement = await db.projects.upsert_knowledge_item(KnowledgeItem(
            project_id=project.project_id, ref_code="REQ-1", kind="requirement",
            title="Search", validation_status="approved",
        ))
        plan = await db.projects.create_plan_bundle(
            project.project_id, ProjectPlanSnapshot(executive_summary="Search"),
            releases=[], sprints=[], work_items=[WorkItem(
                project_id=project.project_id, ref_code="WI-1",
                title="Implement search", related_requirements=[requirement.ref_code],
            )],
        )
        scheduled: list[tuple[str, str]] = []
        cancelled: list[str] = []

        async def publish(_: dict) -> None:
            return None

        app = FastAPI()
        app.include_router(create_project_router(
            lambda: db, lambda: object(), publish,
            schedule_semantic_review=lambda project_id, review_id: scheduled.append((project_id, review_id)),
            cancel_semantic_review_task=cancelled.append,
        ))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
            root = f"/api/projects/{project.project_id}"
            url = f"{root}/plans/{plan.plan_version_id}/semantic-reviews"
            forged = await client.post(url, json={"idempotency_key": "test", "outcome": "PASSED"})
            assert forged.status_code == 422
            first = await client.post(url, json={"idempotency_key": "test"})
            assert first.status_code == 202
            review_id = first.json()["review"]["review_id"]
            second = await client.post(url, json={"idempotency_key": "test"})
            assert second.json()["review"]["review_id"] == review_id
            assert scheduled == [(project.project_id, review_id)] * 2
            detail = await client.get(f"{root}/semantic-reviews/{review_id}")
            assert detail.status_code == 200
            assert detail.json()["fresh"] is True
            assert detail.json()["approval_eligible"] is False
            assert detail.json()["evidence"]["content"]["requirements"][0]["ref_code"] == "REQ-1"
            foreign = await client.get(f"/api/projects/{other.project_id}/semantic-reviews/{review_id}")
            assert foreign.status_code == 404
            foreign_evidence = await client.get(
                f"/api/projects/{other.project_id}/semantic-reviews/{review_id}/evidence",
            )
            assert foreign_evidence.status_code == 404
            canceled = await client.post(f"{root}/semantic-reviews/{review_id}/cancel")
            assert canceled.status_code == 200
            assert canceled.json()["review"]["status"] == "CANCELLED"
            assert cancelled == [review_id]


@pytest.mark.asyncio
async def test_review_execution_unavailable_is_explicit(tmp_path: Path) -> None:
    async with DatabaseManager(tmp_path / "unavailable.db", seed_path=False) as db:
        project, _, _ = await db.projects.create_project("Project", create_setup=False)

        async def publish(_: dict) -> None:
            return None

        app = FastAPI()
        app.include_router(create_project_router(lambda: db, lambda: None, publish))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.post(
                f"/api/projects/{project.project_id}/plans/missing/semantic-reviews",
                json={"idempotency_key": "test"},
            )
            assert response.status_code == 503
            assert await db.projects.list_semantic_reviews(project.project_id) == []


def test_review_api_uses_server_authentication(tmp_path: Path, login_as_test_owner) -> None:
    from dagger.server import create_app

    app = create_app(db_path=tmp_path / "server.db", project=tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/projects/missing/semantic-reviews")
        assert response.status_code == 401
        response = client.post(
            "/api/projects/missing/plans/missing/semantic-reviews",
            json={"idempotency_key": "test"},
        )
        assert response.status_code == 401
        login_as_test_owner(client, app)
        response = client.get(
            "/api/projects/missing/semantic-reviews",
            headers={"X-Dagger-Token": app.state.api_auth_token},
        )
        assert response.status_code == 403


def test_project_ai_rejects_metered_or_remote_local_containers() -> None:
    from dagger.schema import AgentContainer
    from dagger.server import _project_ai_unmetered_container

    local = AgentContainer(
        name="Local", role="reviewer", provider="local", cost_tier="local_free",
        base_url="http://127.0.0.1:8080/v1",
    )
    assert _project_ai_unmetered_container(local, "local")
    assert not _project_ai_unmetered_container(
        local.model_copy(update={"base_url": "https://remote.example/v1"}), "local",
    )
    assert not _project_ai_unmetered_container(
        local.model_copy(update={"api_key_env": "SOME_KEY"}), "local",
    )
    assert not _project_ai_unmetered_container(
        local.model_copy(update={"cost_tier": "metered_api"}), "local",
    )
    assert not _project_ai_unmetered_container(
        local.model_copy(update={"provider": "api"}), "claude",
    )
    subscription = local.model_copy(update={
        "provider": "copilot", "cost_tier": "flat_subscription", "use_token_auth": True,
    })
    assert not _project_ai_unmetered_container(subscription, "copilot")


@pytest.mark.asyncio
async def test_server_recovers_persisted_review_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login_as_test_owner
) -> None:
    from dagger.server import create_app

    path = tmp_path / "restart.db"
    async with DatabaseManager(path, seed_path=False) as db:
        project, _, _ = await db.projects.create_project("Project", create_setup=False)
        plan = await db.projects.create_plan_bundle(
            project.project_id, ProjectPlanSnapshot(executive_summary="Plan"),
            releases=[], sprints=[], work_items=[],
        )
        review = await db.projects.request_semantic_review(project.project_id, plan.plan_version_id, "restart")

    recovered = Event()

    async def fake_execution(*, dynamic_control_plane, project_id, review_id, **kwargs):
        assert project_id == project.project_id and review_id == review.review_id
        await dynamic_control_plane.db.projects.fail_semantic_review(project_id, review_id, "Test failure")
        recovered.set()

    monkeypatch.setattr("dagger.server.execute_authoritative_review", fake_execution)
    app = create_app(db_path=path, project=tmp_path)
    with TestClient(app) as client:
        assert recovered.wait(timeout=5)
        login_as_test_owner(client, app, project_ids=(project.project_id,))
        response = client.get(
            f"/api/projects/{project.project_id}/semantic-reviews/{review.review_id}",
            headers={"X-Dagger-Token": app.state.api_auth_token},
        )
        assert response.status_code == 200
        assert response.json()["review"]["status"] == "FAILED"
