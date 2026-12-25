"""Regression tests for Phase 10 server.py security, wiring, and API remediation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from dagger.server import create_app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login_as_test_owner):
    monkeypatch.setenv("DAGGER_HOME", str(tmp_path / "dagger_home"))
    monkeypatch.setenv("DAGGER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DAGGER_CONTAINERS_DIR", str(tmp_path / "containers"))
    app = create_app(
        db_path=tmp_path / "dagger.db",
        checkpoint_path=tmp_path / "checkpoints.db",
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as tc:
        login_as_test_owner(tc, app)
        yield tc, app


def test_dynamic_control_plane_wired_on_startup(client) -> None:
    _, app = client
    cp = app.state.dynamic_control_plane
    assert cp is not None
    assert app.state.orchestrator.dynamic_control_plane is cp
    assert app.state.orchestrator.project_manager.dynamic_control_plane is cp


def test_host_header_blocks_dns_rebinding(client) -> None:
    tc, _ = client
    resp = tc.get("/api/project", headers={"Host": "rebind.evil.example:8420"})
    assert resp.status_code in (403, 422)


def test_api_cookies_are_port_scoped_and_renew_after_backend_restart(tmp_path: Path) -> None:
    def make_app(name: str):
        return create_app(
            db_path=tmp_path / name / "dagger.sqlite3",
            checkpoint_path=tmp_path / name / "checkpoints.sqlite3",
            container_dir=tmp_path / name / "containers",
            project=tmp_path,
        )

    def browser_headers(port: int):
        return {
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
            "origin": f"http://127.0.0.1:{port}",
        }

    with (
        TestClient(make_app("first"), base_url="http://127.0.0.1:18421") as first,
        TestClient(make_app("second"), base_url="http://127.0.0.1:18422") as second,
    ):
        assert first.get("/api/auth/session", headers=browser_headers(18421)).status_code == 200
        assert second.get("/api/auth/session", headers=browser_headers(18422)).status_code == 200
        first.cookies.update(second.cookies)
        second.cookies.update(first.cookies)
        assert "dagger_session_18421" in first.cookies
        assert "dagger_session_18422" in first.cookies
        assert first.get("/api/tasks").status_code == 200
        assert second.get("/api/tasks").status_code == 200
        saved_cookies = first.cookies

    with TestClient(make_app("first"), base_url="http://127.0.0.1:18421", cookies=saved_cookies) as restarted:
        assert restarted.get("/api/tasks").status_code == 401
        assert restarted.get("/api/auth/session", headers=browser_headers(18422)).status_code == 401
        assert restarted.get("/api/auth/session", headers=browser_headers(18421)).status_code == 200
        assert restarted.get("/api/tasks").status_code == 200


def test_csrf_blocks_cross_origin_and_cross_site_mutations(client) -> None:
    tc, _ = client
    resp_origin = tc.post(
        "/api/tasks",
        json={"title": "Test", "description": "Test"},
        headers={"Origin": "https://evil.example"},
    )
    assert resp_origin.status_code == 403

    resp_sec_fetch = tc.post(
        "/api/tasks",
        json={"title": "Test", "description": "Test"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert resp_sec_fetch.status_code == 403

    resp_same_origin = tc.post(
        "/api/tasks",
        json={"title": "Valid", "description": "Valid"},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
    )
    assert resp_same_origin.status_code == 201


def test_auditor_privilege_escalation_blocked(client) -> None:
    tc, _ = client
    resp = tc.post(
        "/api/containers",
        json={
            "container_id": "fast_auditor_custom",
            "name": "Custom Auditor",
            "provider": "claude",
            "model": "claude-sonnet-4-5",
            "cost_tier": "flat_subscription",
            "allowed_tools": ["read", "search", "write", "shell"],
            "active": True,
        },
    )
    assert resp.status_code in (403, 422)


def test_oauth_callback_port_pinning(client) -> None:
    tc, app = client
    async def _wait():
        return 0

    app.state.login_sessions = {
        "codex": {
            "proc": SimpleNamespace(returncode=None, stdin=None, terminate=lambda: None, wait=_wait),
            "auth_url": "https://auth.example.com/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback",
        }
    }
    resp_bad = tc.post(
        "/api/providers/codex/login/complete",
        json={"input": "http://127.0.0.1:9999/callback?code=abc"},
    )
    assert resp_bad.status_code == 400

    resp_ok = tc.post(
        "/api/providers/codex/login/complete",
        json={"input": "http://127.0.0.1:1455/auth/callback?code=abc"},
    )
    assert resp_ok.status_code != 400


def test_put_roles_supports_leadership_roles(client) -> None:
    tc, _ = client
    for role in ("orchestrator", "project_manager", "technical_lead"):
        resp = tc.put(
            f"/api/roles/{role}",
            json={"provider_id": "claude", "model_id": "claude-sonnet-4-5"},
        )
        assert resp.status_code == 200
        assert resp.json()["role"] == role


def test_patch_capabilities_supported(client) -> None:
    tc, _ = client
    caps = tc.get("/api/dynamic/capabilities").json()["profiles"]
    assert len(caps) > 0
    key = caps[0]["profile_key"]
    resp = tc.patch(f"/api/dynamic/capabilities/{key}", json={"confidence": "verified"})
    assert resp.status_code == 200


def test_paid_api_revocation_removes_metered_api_tier(client) -> None:
    tc, _ = client
    enable = tc.put(
        "/api/dynamic/policies/project/default",
        json={"paid_consumption_authorized": True},
    )
    assert enable.status_code == 200
    assert "metered_api" in enable.json()["policy"]["allowed_cost_tiers"]

    revoke = tc.put(
        "/api/dynamic/policies/project/default",
        json={"paid_consumption_authorized": False},
    )
    assert revoke.status_code == 200
    assert "metered_api" not in revoke.json()["policy"]["allowed_cost_tiers"]


def test_unauthenticated_mutations_return_401_and_session_token_persisted(tmp_path):
    from fastapi.testclient import TestClient
    from dagger.server import create_app, create_standalone_app
    from starlette.websockets import WebSocketDisconnect

    app = create_app(db_path=tmp_path / "dagger.sqlite3", project=tmp_path)
    token_file = tmp_path / "session.token"

    with TestClient(app) as unauth_client:
        assert token_file.is_file()
        assert (token_file.stat().st_mode & 0o777) == 0o600
        assert token_file.read_text(encoding="utf-8").strip() == app.state.api_auth_token
        assert "dagger_session" not in unauth_client.get("/").headers.get("set-cookie", "")
        assert unauth_client.get("/api/tasks").status_code == 401
        assert unauth_client.get("/api/auth/session").status_code == 401
        resp = unauth_client.post("/api/tasks", json={"title": "Blocked"})
        assert resp.status_code == 401
        resp_put = unauth_client.put("/api/roles", json={"role": "worker", "provider": "codex", "model": "gpt-5.6-luna"})
        assert resp_put.status_code == 401
        with pytest.raises(WebSocketDisconnect) as error:
            with unauth_client.websocket_connect("/ws/graph"):
                pass
        assert error.value.code == 1008

        # Only a same-origin browser fetch can bootstrap the session cookie.
        browser_headers = {
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
            "origin": "http://testserver",
        }
        assert unauth_client.get(
            "/api/auth/session",
            headers={**browser_headers, "origin": "http://localhost:5173"},
        ).status_code == 401
        sess = unauth_client.get("/api/auth/session", headers=browser_headers)
        assert sess.status_code == 200
        assert "dagger_session_80" in sess.cookies
        assert unauth_client.get("/api/tasks").status_code == 200
        cross_origin_mutation = unauth_client.post(
            "/api/tasks",
            headers={"origin": "http://localhost:5173", "sec-fetch-site": "same-site"},
            json={"title": "Blocked cross-origin task"},
        )
        assert cross_origin_mutation.status_code == 403

    service = create_standalone_app(project=tmp_path)
    with TestClient(service) as unauth_standalone:
        assert unauth_standalone.get("/api/workspaces").status_code == 401
        assert unauth_standalone.get("/api/auth/session").status_code == 401
        resp_ws = unauth_standalone.post("/api/workspaces", json={"path": str(tmp_path)})
        assert resp_ws.status_code == 401
        sess = unauth_standalone.get("/api/auth/session", headers=browser_headers)
        assert sess.status_code == 200
        assert unauth_standalone.get("/api/workspaces").status_code == 200
        cross_origin_mutation = unauth_standalone.post(
            "/api/workspaces",
            headers={"origin": "http://localhost:5173", "sec-fetch-site": "same-site"},
            json={"path": str(tmp_path / "other")},
        )
        assert cross_origin_mutation.status_code == 403


@pytest.mark.asyncio
async def test_event_bus_broadcast_redacts_secrets():
    from dagger.bus import EventBus

    bus = EventBus()
    q = await bus.subscribe()
    bus._broadcast({
        "event_type": "CARD_LOG",
        "text": "leak sk-ant-SYNTHETICTEST1234567890 and AKIAIOSFODNN7EXAMPLE",
    })
    ev = q.get_nowait()
    assert "sk-ant-SYNTHETICTEST1234567890" not in ev["text"]
    assert "AKIAIOSFODNN7EXAMPLE" not in ev["text"]
    await bus.unsubscribe(q)


@pytest.mark.asyncio
async def test_server_orchestrator_preserves_dynamic_assigned_envelope(tmp_path):
    from unittest.mock import AsyncMock, patch
    from dagger.db import DatabaseManager
    from dagger.providers import ProviderRegistry
    from dagger.schema import AgentContainer, EndpointCapability, DefinitionOfDone, TaskEnvelope
    from dagger.server import Orchestrator as ServerOrchestrator

    db = DatabaseManager(tmp_path / "dyn.sqlite3")
    await db.initialize()
    db.resolve_role = AsyncMock(return_value=("claude", "claude-opus-4-6"))
    reg = ProviderRegistry()
    orch = ServerOrchestrator(db, reg, None)
    env = TaskEnvelope(
        task_id="env-task-1",
        run_id="run-1",
        kanban_id="board-1",
        prompt="do work",
        container_id="c-codex",
        dod=DefinitionOfDone(acceptance_criteria=[]),
    )
    orch._dynamic_assigned_envelopes = {"env-task-1"}
    c_codex = AgentContainer(
        container_id="c-codex",
        name="Codex",
        role="worker",
        provider="codex",
        model="gpt-5.6-luna",
        allowed_tools=["read", "write"],
    )
    with patch("dagger.agents.orchestrator.Orchestrator._run_provider", new_callable=AsyncMock, return_value="ok") as mock_super:
        res = await orch._run_provider(c_codex, env)
        assert res == "ok"
        called_container = mock_super.call_args.args[0]
        assert called_container.provider == "codex"
        assert called_container.model == "gpt-5.6-luna"
    await db.close()


@pytest.mark.asyncio
async def test_pm_execute_falls_back_on_malformed_json(tmp_path):
    from fastapi.testclient import TestClient
    from dagger.providers.base import BaseProvider
    from dagger.providers import ProviderRegistry
    from dagger.schema import AgentContainer, EndpointCapability
    from dagger.server import create_app

    class MalformedRunner(BaseProvider):
        async def run(self, container, task):
            return "not valid json prose"

    class GoodRunner(BaseProvider):
        async def run(self, container, task):
            return '{"milestones": []}'

    reg = ProviderRegistry()
    reg.register("claude", MalformedRunner("claude"))
    reg.register("codex", GoodRunner("codex"))

    app = create_app(db_path=tmp_path / "pm.sqlite3", project=tmp_path)
    with TestClient(app) as tc:
        for existing in await app.state.db.list_containers():
            await app.state.db.upsert_container(existing.model_copy(update={"active": False}))
        app.state.orchestrator.registry.register("claude", MalformedRunner("claude"))
        app.state.orchestrator.registry.register("codex", GoodRunner("codex"))
        await app.state.db.upsert_container(
            AgentContainer(container_id="pm_bad", name="Bad", role="planner", provider="claude", model="m1", active=True)
        )
        await app.state.db.upsert_container(
            AgentContainer(container_id="pm_good", name="Good", role="planner", provider="codex", model="m2", active=True)
        )
        await app.state.db.upsert_capability(EndpointCapability(provider="claude", model_name="m1", healthy=True))
        await app.state.db.upsert_capability(EndpointCapability(provider="codex", model_name="m2", healthy=True))
        out = await app.state.orchestrator.project_manager.planner("plan this", role="planner")
        assert out == '{"milestones": []}'
