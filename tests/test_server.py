import asyncio
import json
import shutil
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from dagger import cli, server


def _enroll_and_sign_in_owner(http):
    asyncio.run(
        http.app.state.identity_store.enroll_first_owner(
            "owner", "Test Owner", "a sufficiently long passphrase"
        )
    )
    response = http.post(
        "/api/auth/login",
        json={"username": "owner", "password": "a sufficiently long passphrase"},
        headers={"Origin": "http://testserver"},
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("DAGGER_DEPLOYMENT_PROFILE", raising=False)
    directory = Path(".dagger-server-tests") / uuid4().hex
    directory.mkdir(parents=True)

    class Generator:
        started = False
        stopped = False

        def __init__(self, db, **kwargs):
            self.db = db
            self.export_dir = kwargs["export_dir"]

        async def refresh_catalog(self):
            return await self.db.list_capabilities()

        def start(self):
            self.started = True

        async def aclose(self):
            self.stopped = True

    class Orchestrator:
        def __init__(self, db, registry, manager, *, bus, checkpointer, bus_path, worktree_path, skill_roots):
            self.bus = bus
            self.worktree_path = worktree_path
            self.calls = []

        async def start(self, run_id, goal, kanban_id=None):
            self.calls.append(("start", run_id, goal, kanban_id))
            await self.bus.set_graph({"nodes": [{"id": run_id}], "edges": []})
            await self.bus.publish({"event_type": "NODE_SPAWNED", "run_id": run_id})

        async def resume(self, run_id, decision):
            self.calls.append(("resume", run_id, decision))

        async def get_state(self, run_id):
            return {"run_id": run_id, "next": ["human_review_gate"]}

        async def get_graph(self, run_id=None):
            return await self.bus.get_graph()

    monkeypatch.setattr(server, "Orchestrator", Orchestrator)
    app = server.create_app(
        directory / "board.sqlite", generator_factory=Generator,
        container_dir=directory / "containers",
    )
    try:
        with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as http:
            yield http
        assert app.state.generator.started
        assert app.state.generator.stopped
    finally:
        shutil.rmtree(directory, ignore_errors=True)
        directory.parent.rmdir() if directory.parent.exists() and not any(directory.parent.iterdir()) else None


def test_health_catalog_and_task_validation(client):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/containers").status_code == 200
    assert client.get("/api/capabilities").status_code == 200
    assert client.post("/api/generator/refresh").status_code == 200
    response = client.post("/api/tasks", json={"title": "Build"})
    assert response.status_code == 201
    task = response.json()
    assert task["status"] == "Backlog"
    assert client.get("/api/tasks").json()[0]["task_id"] == task["task_id"]
    assert client.patch(f"/api/tasks/{task['task_id']}", json={"status": "bogus"}).status_code == 422
    assert client.patch("/api/tasks/missing", json={"status": "Running"}).status_code == 404


def test_trusted_local_owner_requires_opt_in_and_preserves_project_membership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    class Generator:
        def __init__(self, *args, **kwargs):
            pass

        async def refresh_catalog(self):
            return []

        def start(self):
            pass

        async def aclose(self):
            pass

    monkeypatch.setenv("DAGGER_DEPLOYMENT_PROFILE", "PERSONAL_LOCAL")
    monkeypatch.setenv("DAGGER_DATA_DIR", str(tmp_path))
    app = server.create_app(
        tmp_path / "dagger.sqlite3", checkpoint_path=tmp_path / "checkpoints.db",
        container_dir=tmp_path / "containers", generator_factory=Generator,
    )
    with TestClient(app, client=("127.0.0.1", 50000)) as http:
        result = CliRunner().invoke(
            cli.app, ["--project", str(tmp_path), "identity", "local-trust", "enable"],
        )
        assert result.exit_code != 0
        assert not (tmp_path / "local-trust.json").exists()
        owner = asyncio.run(app.state.identity_store.enroll_first_owner(
            "owner", "Test Owner", "a sufficiently long passphrase",
        ))
        headers = {"X-Dagger-Token": app.state.api_auth_token}
        assert http.get("/api/auth/identity", headers=headers).json()["authenticated"] is False
        assert http.get("/api/projects", headers=headers).status_code == 403

        result = CliRunner().invoke(
            cli.app, ["--project", str(tmp_path), "identity", "local-trust", "enable"],
        )
        assert result.exit_code == 0, result.output
        assert json.loads((tmp_path / "local-trust.json").read_text()) == {"owner_id": owner.principal_id}
        assert http.get("/api/projects").status_code == 401
        identity = http.get("/api/auth/identity", headers=headers).json()
        assert identity["authenticated"] is True
        assert identity["local_trust_mode"] is True
        assert identity["identity"]["id"] == owner.principal_id
        created = http.post("/api/projects", headers=headers, json={
            "name": "Trusted test", "setup_mode": "manual_planning", "ai_mode": "MANUAL",
        })
        assert created.status_code == 201
        project_id = created.json()["project"]["project_id"]
        assert http.get(f"/api/projects/{project_id}", headers=headers).status_code == 200
        assert http.get("/api/projects/other-project", headers=headers).status_code == 403
        issued = http.post(f"/api/projects/{project_id}/agents", headers=headers, json={
            "display_name": "Reviewer", "role": "assurance_reviewer",
        })
        assert issued.status_code == 201
        agent_headers = {"Authorization": f"Bearer {issued.json()['credential']}"}
        assert http.get(f"/api/projects/{project_id}", headers=agent_headers).status_code == 200
        assert http.post(
            f"/api/projects/{project_id}/plans/not-a-plan/approve", headers=agent_headers,
        ).status_code == 403
        assert http.post("/api/projects", headers={**headers, "Origin": "https://example.test"}, json={
            "name": "Blocked", "setup_mode": "manual_planning", "ai_mode": "MANUAL",
        }).status_code == 403
    with TestClient(app, client=("203.0.113.1", 50000)) as http:
        headers = {"X-Dagger-Token": app.state.api_auth_token}
        assert http.get("/api/projects", headers=headers).status_code == 403
        assert http.get("/api/auth/identity", headers=headers).json()["authenticated"] is False

    monkeypatch.setenv("DAGGER_DEPLOYMENT_PROFILE", "HIGH_ASSURANCE")
    high_assurance = server.create_app(
        tmp_path / "dagger.sqlite3", checkpoint_path=tmp_path / "checkpoints.db",
        container_dir=tmp_path / "containers", generator_factory=Generator,
    )
    with TestClient(high_assurance, client=("127.0.0.1", 50000)) as http:
        headers = {"X-Dagger-Token": high_assurance.state.api_auth_token}
        assert http.get("/api/projects", headers=headers).status_code == 403
        assert http.get("/api/auth/identity", headers=headers).json()["local_trust_mode"] is False
    monkeypatch.setenv("DAGGER_DEPLOYMENT_PROFILE", "PERSONAL_LOCAL")
    result = CliRunner().invoke(
        cli.app, ["--project", str(tmp_path), "identity", "local-trust", "disable"],
    )
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "local-trust.json").exists()


def test_project_api_requires_scoped_identity_and_agent_cannot_approve(client):
    assert client.get("/api/deployment/profile").json() == {
        "profile": "PERSONAL_LOCAL",
        "paid_consumption_authorized_by_default": False,
    }
    assert client.get("/api/projects").status_code == 403
    _enroll_and_sign_in_owner(client)
    created = client.post(
        "/api/projects",
        json={"name": "Scoped Test Project", "setup_mode": "manual_planning", "ai_mode": "MANUAL"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["project"]["deployment_profile"] == "PERSONAL_LOCAL"
    project_id = created.json()["project"]["project_id"]
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    assert client.get("/api/projects").json()[0]["project_id"] == project_id
    policy_update = client.put(
        f"/api/projects/{project_id}/assurance-policy",
        json={"required_reviewer_independence": "IR-3"},
    )
    assert policy_update.status_code == 200
    assert policy_update.json()["required_reviewer_independence"] == "IR-3"

    issued = client.post(
        f"/api/projects/{project_id}/agents",
        json={"display_name": "Review Agent", "role": "assurance_reviewer"},
    )
    assert issued.status_code == 201, issued.text
    credential = issued.json()["credential"]

    client.cookies.delete("dagger_identity_80")
    headers = {"Authorization": f"Bearer {credential}"}
    assert client.get(f"/api/projects/{project_id}", headers=headers).status_code == 200
    assert client.get("/api/projects/not-a-member", headers=headers).status_code == 403
    policy_update = client.put(
        f"/api/projects/{project_id}/assurance-policy",
        json={"required_reviewer_independence": "IR-1"},
        headers=headers,
    )
    assert policy_update.status_code == 403
    provider_policy = client.put(
        f"/api/dynamic/policies/project/{project_id}",
        json={"allowed_providers": ["codex"], "execution_trust_confirmed": True},
        headers=headers,
    )
    assert provider_policy.status_code == 403
    approval = client.post(
        f"/api/projects/{project_id}/plans/not-a-plan/approve", headers=headers
    )
    assert approval.status_code == 403


def test_graph_websocket_and_running_transition(client):
    task_id = client.post("/api/tasks", json={"title": "Ship it", "auto_groom": False}).json()["task_id"]
    with client.websocket_connect("/ws") as websocket:
        assert websocket.receive_json() == {"nodes": [], "edges": []}
        task = client.patch(f"/api/tasks/{task_id}", json={"status": "Running"}).json()
        assert task["run_id"]
        snapshots = [websocket.receive_json(), websocket.receive_json()]
        assert any(snapshot["nodes"] for snapshot in snapshots)
    assert client.get(f"/api/runs/{task['run_id']}/events").json() == []
    assert client.post(f"/api/tasks/{task_id}/approve").status_code == 202


def test_auto_start_and_missing_review(client):
    task = client.post("/api/tasks", json={"title": "Goal", "auto_start": True}).json()
    assert task["status"] == "Running"
    assert task["run_id"]
    assert client.post("/api/tasks/missing/approve").status_code == 404


def test_completion_requires_approval_and_restart_gets_new_run(client):
    assert client.post("/api/tasks", json={"title": "Bypass", "status": "Done"}).status_code == 409
    task = client.post("/api/tasks", json={"title": "Restart", "auto_start": True}).json()
    task_id = task["task_id"]
    assert client.post("/api/tasks", json={"task_id": task_id, "title": "Overwrite"}).status_code == 409
    assert client.patch(f"/api/tasks/{task_id}", json={"status": "Done"}).status_code == 409
    assert client.patch(f"/api/tasks/{task_id}", json={"run_id": "other"}).status_code == 422
    assert client.patch(f"/api/tasks/{task_id}", json={"status": "Failed"}).status_code == 200
    restarted = client.patch(f"/api/tasks/{task_id}", json={"status": "Running"})
    assert restarted.status_code == 200
    assert restarted.json()["run_id"] != task["run_id"]


def test_websocket_streams_graph_events(client):
    with client.websocket_connect("/ws/graph") as websocket:
        task = client.post("/api/tasks", json={"title": "Stream", "auto_start": True}).json()
        event = websocket.receive_json()
        for _ in range(10):
            if event.get("event_type") == "NODE_SPAWNED":
                break
            event = websocket.receive_json()
        assert event["event_type"] == "NODE_SPAWNED"
        assert event["run_id"] == task["run_id"]


def test_websocket_origin_policy(client):
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/ws/graph", headers={"origin": "https://evil.example"}):
            pass
    assert error.value.code == 1008
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/ws/graph", headers={"origin": "http://localhost:5173"}):
            pass
    assert error.value.code == 1008
    with client.websocket_connect("/ws", headers={"origin": "http://testserver"}) as websocket:
        assert websocket.receive_json() == {"nodes": [], "edges": []}


def test_container_yaml_hot_reload(client):
    directory = client.app.state.generator.export_dir
    time.sleep(0.2)
    (directory / "custom.yaml").write_text(
        "container_id: custom\nname: Custom\nrole: developer\nprovider: api\n",
        encoding="utf-8",
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if any(c["container_id"] == "custom" for c in client.get("/api/containers").json()):
            break
        time.sleep(0.1)
    else:
        pytest.fail("container definition was not reloaded")


def test_cli_default_and_commands(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    result = CliRunner().invoke(cli.app, ["serve"])
    assert result.exit_code == 0
    assert calls[0][1]["host"] == "127.0.0.1"
    assert calls[0][1]["port"] == 8420
    async def run(goal):
        calls.append(goal)

    async def refresh():
        calls.append("refreshed")

    monkeypatch.setattr(cli, "_run", run)
    monkeypatch.setattr(cli, "_refresh", refresh)
    assert CliRunner().invoke(cli.app, ["run", "Make a thing"]).exit_code == 0
    assert calls[-1] == "Make a thing"
    assert CliRunner().invoke(cli.app, ["refresh"]).exit_code == 0
    assert calls[-1] == "refreshed"


def test_select_pm_containers_excludes_swarm_and_ranks_planners_deterministically():
    from dagger.schema import AgentContainer, AvailableModel, EndpointCapability

    containers = [
        AgentContainer(container_id="agy_swarm_squad", name="Swarm", role="swarm_squad", provider="agy", model="Gemini 4 Neon (High)"),
        AgentContainer(container_id="custom_swarm", name="Custom Swarm", role="swarm_squad", provider="agy", model="Gemini 4 Neon (High)"),
        AgentContainer(container_id="tavily_researcher", name="Tavily", role="researcher", provider="api", model="tavily-search", cost_tier="metered_api"),
        AgentContainer(container_id="audio_tool", name="Whisper Tool", role="researcher", provider="api", model="whisper-large-v3", cost_tier="metered_api"),
        AgentContainer(container_id="groq_fast_router", name="Groq", role="fast_router", provider="api", model="llama-3.3-70b-versatile", cost_tier="metered_api"),
        AgentContainer(container_id="fast_auditor_agy", name="Fast Agy", role="fast_auditor", provider="agy", model="Gemini 4 Hydrogen (Low)"),
        AgentContainer(container_id="copilot_patcher", name="Copilot", role="patcher", provider="copilot", model="gpt-4.1"),
        AgentContainer(container_id="repo_auditor_agy", name="Repo Gemini", role="repo_auditor", provider="gemini", model="gemini-2.5-pro"),
        AgentContainer(container_id="repo_auditor_agy", name="Repo Agy", role="repo_auditor", provider="agy", model="Gemini 4 Neon (High)"),
        AgentContainer(container_id="architect_claude", name="Architect", role="architect", provider="claude", model="claude-sonnet-4-5"),
    ]
    capabilities = [
        EndpointCapability(
            provider=c.provider,
            model_name=c.model or "default",
            healthy=True,
            is_llm=(c.container_id not in {"tavily_researcher", "audio_tool"}),
        )
        for c in containers
    ]

    ranked = server._select_pm_containers(containers, capabilities)
    assert [c.container_id for c in ranked] == [
        "architect_claude",
        "repo_auditor_agy",
        "repo_auditor_agy",
        "copilot_patcher",
        "fast_auditor_agy",
        "groq_fast_router",
    ]
    assert "tavily_researcher" not in [c.container_id for c in ranked]
    assert "audio_tool" not in [c.container_id for c in ranked]

    # When discovered models mark claude-sonnet-4-5 unavailable but gemini-2.5-pro available,
    # confirmed-available containers are preferred ahead of unverified/unavailable ones.
    discovered = [
        AvailableModel(provider_id="claude", model_id="claude-sonnet-4-5", available=False, is_llm=True),
        AvailableModel(provider_id="gemini", model_id="gemini-2.5-pro", available=True, is_llm=True),
    ]
    ranked_with_models = server._select_pm_containers(containers, capabilities, discovered)
    assert ranked_with_models[0].container_id != "architect_claude"
    assert ranked_with_models[-1].container_id == "architect_claude"

    # When only swarm containers are active/healthy, none are eligible for PM planning.
    swarm_only = [c for c in containers if c.role == "swarm_squad"]
    assert server._select_pm_containers(swarm_only, capabilities) == []


def test_pm_execute_skips_swarm_enforces_read_only_sets_worktree_and_falls_back(tmp_path, monkeypatch):
    import json
    from dagger.providers import BaseProvider, ProviderError, ProviderRegistry
    from dagger.schema import AgentContainer, EndpointCapability

    project_dir = tmp_path / "target_repo"
    project_dir.mkdir()
    (project_dir / "README.md").write_text("# CS Guru\n", encoding="utf-8")

    plan_calls: list[tuple[str, list[str], str | None]] = []

    class FakeProvider(BaseProvider):
        def __init__(self, name: str):
            super().__init__(name)

        async def run(self, container, task):
            if "Decompose this project" in task.prompt:
                plan_calls.append((container.container_id, list(container.allowed_tools), task.worktree_path))
                if container.container_id == "architect_claude":
                    raise ProviderError("claude primary unavailable")
                dod = {
                    "acceptance_criteria": ["README exists"],
                    "expected_artifacts": ["README.md"],
                    "verification_commands": ["test -s README.md"],
                }
                return "```json\n" + json.dumps({
                    "milestones": [
                        {"milestone_id": "m1", "title": "Assess", "required_skills": ["review"], "dod": dod},
                        {"milestone_id": "m2", "title": "Plan", "depends_on": ["m1"], "required_skills": ["review"], "dod": dod},
                    ]
                }) + "\n```"
            return "worker-ok"

    class Registry(ProviderRegistry):
        def __init__(self, **kwargs):
            super().__init__(defaults=False, **kwargs)
            for name in ("claude", "agy"):
                self.register(name, FakeProvider(name))

    class Generator:
        def __init__(self, db, **kwargs):
            self.db = db

        async def refresh_catalog(self):
            for c in await self.db.list_containers():
                await self.db.upsert_container(c.model_copy(update={"active": False}))
            seeded = [
                AgentContainer(
                    container_id="agy_swarm_squad", name="Swarm", role="swarm_squad",
                    provider="agy", model="Gemini 4 Neon (High)",
                    allowed_tools=["read", "search", "write", "edit"], active=True,
                ),
                AgentContainer(
                    container_id="architect_claude", name="Architect", role="architect",
                    provider="claude", model="claude-sonnet-4-5",
                    allowed_tools=["read", "search", "write"], active=True,
                ),
                AgentContainer(
                    container_id="repo_auditor_agy", name="Repo Agy", role="repo_auditor",
                    provider="agy", model="Gemini 4 Neon (High)",
                    allowed_tools=["read", "search", "edit"], strengths=["review"], active=True,
                ),
                AgentContainer(
                    container_id="fast_auditor_agy", name="Fast Agy", role="fast_auditor",
                    provider="agy", model="Gemini 4 Hydrogen (Low)",
                    allowed_tools=["read", "search"], strengths=["review"], active=True,
                ),
            ]
            for c in seeded:
                await self.db.upsert_container(c)
                await self.db.upsert_capability(
                    EndpointCapability(provider=c.provider, model_name=c.model or "default", healthy=True)
                )

        def start(self):
            pass

        async def aclose(self):
            pass

    monkeypatch.setattr(server, "ProviderRegistry", Registry)
    app = server.create_app(
        tmp_path / "state" / "dagger.sqlite3",
        tmp_path / "state" / "checkpoints.sqlite3",
        generator_factory=Generator,
        container_dir=tmp_path / "containers",
        project=project_dir,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as http:
        resp = http.post("/api/tasks", json={"title": "Assess CS Guru", "auto_start": True})
        assert resp.status_code == 201
        task_id = resp.json()["task_id"]
        for _ in range(100):
            board = http.get("/api/tasks").json()
            if board[0]["status"] in {"Review", "Failed"}:
                break
            time.sleep(0.05)
        assert board[0]["status"] == "Review"

        assert board[0]["task_id"] == task_id

        # Swarm was never called; architect_claude failed over cleanly to repo_auditor_agy;
        # both PM invocations ran read-only with worktree_path == project_dir.
        expected_root = str(project_dir.resolve())
        assert plan_calls == [
            ("architect_claude", ["read", "search"], expected_root),
            ("repo_auditor_agy", ["read", "search"], expected_root),
        ]

        # Persisted container definitions were not mutated by the read-only PM copy.
        containers_by_id = {c["container_id"]: c for c in http.get("/api/containers").json()}
        assert containers_by_id["architect_claude"]["allowed_tools"] == ["read", "search", "write"]
        assert containers_by_id["repo_auditor_agy"]["allowed_tools"] == ["read", "search", "edit"]


def test_pm_execute_all_candidates_fail_surfaces_error_in_card_logs(tmp_path, monkeypatch):
    from dagger.providers import BaseProvider, ProviderError, ProviderRegistry
    from dagger.schema import AgentContainer, EndpointCapability

    project_dir = tmp_path / "repo"
    project_dir.mkdir()

    class FailingProvider(BaseProvider):
        def __init__(self, name: str):
            super().__init__(name)

        async def run(self, container, task):
            raise ProviderError(f"{container.container_id} boom")

    class Registry(ProviderRegistry):
        def __init__(self, **kwargs):
            super().__init__(defaults=False, **kwargs)
            for name in ("claude", "agy"):
                self.register(name, FailingProvider(name))

    class Generator:
        def __init__(self, db, **kwargs):
            self.db = db

        async def refresh_catalog(self):
            for c in await self.db.list_containers():
                await self.db.upsert_container(c.model_copy(update={"active": False}))
            for c in (
                AgentContainer(
                    container_id="architect_claude", name="Architect", role="architect",
                    provider="claude", model="claude-sonnet-4-5", active=True,
                ),
                AgentContainer(
                    container_id="repo_auditor_agy", name="Repo Agy", role="repo_auditor",
                    provider="agy", model="Gemini 4 Neon (High)", active=True,
                ),
            ):
                await self.db.upsert_container(c)
                await self.db.upsert_capability(
                    EndpointCapability(provider=c.provider, model_name=c.model or "default", healthy=True)
                )

        def start(self):
            pass

        async def aclose(self):
            pass

    monkeypatch.setattr(server, "ProviderRegistry", Registry)
    app = server.create_app(
        tmp_path / "state" / "dagger.sqlite3",
        tmp_path / "state" / "checkpoints.sqlite3",
        generator_factory=Generator,
        container_dir=tmp_path / "containers",
        project=project_dir,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as http:
        resp = http.post("/api/tasks", json={"title": "Doomed plan", "auto_start": True})
        assert resp.status_code == 201
        task_id = resp.json()["task_id"]
        for _ in range(100):
            board = http.get("/api/tasks").json()
            if board[0]["status"] in {"Review", "Failed"}:
                break
            time.sleep(0.05)
        assert board[0]["status"] == "Failed"
        logs = http.get(f"/api/tasks/{task_id}/logs").json()["logs"]
        stderr_texts = [
            entry["text"] for entry in logs
            if entry["node_id"] == "pm_plan_node" and entry["channel"] == "stderr"
        ]
        assert any(
            "All PM planner containers failed" in text
            and "architect_claude" in text
            and "repo_auditor_agy" in text
            for text in stderr_texts
        )


def test_providers_status_all_provider_models_and_refresh_endpoint(tmp_path, monkeypatch):
    from dagger.providers.discovery import DiscoveryResult
    from dagger.schema import AvailableModel

    vault_file = tmp_path / "credentials.env"
    monkeypatch.setenv("DAGGER_CREDENTIALS_FILE", str(vault_file))

    class StubGenerator:
        def __init__(self, db, **kwargs):
            self.db = db
            self.last_discovery: dict[str, DiscoveryResult] = {}
            self.refreshed_providers: list[str] = []

        async def refresh_catalog(self):
            groq_models = [
                AvailableModel(
                    provider_id="groq",
                    model_id="llama-3.3-70b-versatile",
                    display_name="llama-3.3-70b-versatile",
                    available=True,
                    is_llm=True,
                    context_window=131072,
                    discovery_source="live",
                ),
                AvailableModel(
                    provider_id="groq",
                    model_id="whisper-large-v3",
                    display_name="whisper-large-v3",
                    available=True,
                    is_llm=False,
                    discovery_source="live",
                ),
                AvailableModel(
                    provider_id="groq",
                    model_id="retired-model",
                    display_name="retired-model",
                    available=False,
                    is_llm=True,
                    discovery_source="live",
                ),
            ]
            tavily_models = [
                AvailableModel(
                    provider_id="tavily",
                    model_id="tavily-search",
                    display_name="Tavily Search",
                    available=True,
                    is_llm=False,
                    discovery_source="static",
                ),
            ]
            await self.db.replace_provider_models("groq", groq_models)
            await self.db.replace_provider_models("tavily", tavily_models)
            self.last_discovery["groq"] = DiscoveryResult(
                provider_id="groq",
                status="configured",
                detail="Groq API verified (1 LLM models discovered)",
                models=groq_models,
                discovery_status="ok",
            )
            self.last_discovery["claude"] = DiscoveryResult(
                provider_id="claude",
                status="unauthenticated",
                detail="Claude CLI is not authenticated",
                models=[],
                discovery_status="unverified",
                version="2.1.326",
            )
            return []

        async def refresh_provider(self, provider_id: str) -> DiscoveryResult:
            self.refreshed_providers.append(provider_id)
            models = [
                AvailableModel(
                    provider_id=provider_id,
                    model_id="qwen2.5-coder:14b",
                    display_name="qwen2.5-coder:14b",
                    available=True,
                    is_llm=True,
                    discovery_source="live",
                )
            ]
            await self.db.replace_provider_models(provider_id, models)
            res = DiscoveryResult(
                provider_id=provider_id,
                status="authenticated",
                detail="Healthy local endpoint (1 models)",
                models=models,
                discovery_status="ok",
                base_url="http://127.0.0.1:11434/v1",
            )
            self.last_discovery[provider_id] = res
            return res

        def start(self):
            pass

        async def aclose(self):
            pass

    monkeypatch.setattr(
        "dagger.server.resolve_cli_executable",
        lambda provider: "/usr/bin/claude" if provider == "claude" else None,
    )
    app = server.create_app(
        tmp_path / "dagger.sqlite3",
        tmp_path / "checkpoints.sqlite3",
        generator_factory=StubGenerator,
        container_dir=tmp_path / "containers",
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as http:
        resp = http.get("/api/providers/status")
        assert resp.status_code == 200
        providers = resp.json()["providers"]
        assert [p["provider_id"] for p in providers] == [
            "claude",
            "codex",
            "copilot",
            "agy",
            "groq",
            "api",
            "tavily",
            "local",
        ]
        by_id = {p["provider_id"]: p for p in providers}
        assert by_id["claude"]["cli_version"] == "2.1.326"

        # Verify first-class api and local metadata
        assert by_id["api"]["supports_base_url"] is True
        assert by_id["api"]["supports_api_key"] is True
        assert by_id["api"]["requires_api_key"] is True
        assert by_id["api"]["category"] == "llm"

        assert by_id["local"]["supports_base_url"] is True
        assert by_id["local"]["supports_api_key"] is False
        assert by_id["local"]["requires_api_key"] is False
        assert by_id["local"]["category"] == "local"

        assert by_id["tavily"]["category"] == "tool"

        # Available models only includes available=True entries
        assert by_id["groq"]["available_model_count"] == 2
        assert {m["model_id"] for m in by_id["groq"]["available_models"]} == {
            "llama-3.3-70b-versatile",
            "whisper-large-v3",
        }
        assert by_id["groq"]["discovery_status"] == "ok"
        assert by_id["groq"]["last_discovered_at"] is not None

        # GET /api/models query filtering
        all_models = http.get("/api/models").json()["models"]
        assert len(all_models) == 4
        groq_avail_llm = http.get(
            "/api/models",
            params={"provider_id": "groq", "available_only": True, "llm_only": True},
        ).json()["models"]
        assert [m["model_id"] for m in groq_avail_llm] == ["llama-3.3-70b-versatile"]

        llm_only = http.get("/api/models", params={"llm_only": True}).json()["models"]
        assert all(m["is_llm"] is True for m in llm_only)
        assert all(m["model_id"] != "tavily-search" for m in llm_only)

        # POST /api/providers/{id}/refresh
        bad_refresh = http.post("/api/providers/not-a-provider/refresh")
        assert bad_refresh.status_code == 400

        local_refresh = http.post("/api/providers/local/refresh")
        assert local_refresh.status_code == 200
        body = local_refresh.json()
        assert body["provider_id"] == "local"
        assert body["status"] == "authenticated"
        assert body["available_model_count"] == 1
        assert body["available_models"][0]["model_id"] == "qwen2.5-coder:14b"
        assert app.state.generator.refreshed_providers == ["local"]


def test_copilot_login_command_env_isolation_and_agy_login_flows(tmp_path, monkeypatch):
    from dagger.providers.discovery import DiscoveryResult
    from dagger.schema import AvailableModel

    vault_file = tmp_path / "credentials.env"
    monkeypatch.setenv("DAGGER_CREDENTIALS_FILE", str(vault_file))

    class StubGenerator:
        def __init__(self, db, **kwargs):
            self.db = db
            self.last_discovery: dict[str, DiscoveryResult] = {}
            self.next_results: dict[str, DiscoveryResult] = {}
            self.refresh_calls: list[str] = []

        async def refresh_catalog(self):
            return []

        async def refresh_provider(self, provider_id: str) -> DiscoveryResult:
            self.refresh_calls.append(provider_id)
            res = self.next_results[provider_id]
            await self.db.replace_provider_models(provider_id, res.models)
            self.last_discovery[provider_id] = res
            return res

        def start(self):
            pass

        async def aclose(self):
            pass

    app = server.create_app(
        tmp_path / "dagger.sqlite3",
        tmp_path / "checkpoints.sqlite3",
        generator_factory=StubGenerator,
        container_dir=tmp_path / "containers",
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as http:
        _enroll_and_sign_in_owner(http)
        # 1. Copilot uses ["copilot", "login"] (NOT "copilot auth login") and strips metered + COPILOT_* env vars
        monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
        monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "ghu_secret")
        monkeypatch.setenv("COPILOT_PROVIDER_API_KEY", "cp_secret")
        monkeypatch.setenv("COPILOT_PROVIDER_BEARER_TOKEN", "cp_bearer")
        monkeypatch.setenv("COPILOT_PROVIDER_BASE_URL", "https://override.example")

        captured_cmds: list[tuple[str, ...]] = []
        captured_envs: list[dict[str, str]] = []

        class FakeProc:
            returncode = None

            async def communicate(self):
                return (b"Open https://github.com/login/device and enter ABCD-1234\n", b"")

            def terminate(self):
                self.returncode = -15

            async def wait(self):
                return 0

        async def fake_exec(*args, **kwargs):
            captured_cmds.append(args)
            captured_envs.append(kwargs.get("env", {}))
            return FakeProc()

        monkeypatch.setattr("shutil.which", lambda cmd: f"/usr/bin/{cmd}" if cmd == "copilot" else None)
        monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)

        resp = http.post("/api/providers/copilot/login")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "awaiting_callback"
        assert body["requires_callback"] is True
        assert body["device_code"] == "ABCD-1234"
        assert captured_cmds[0] == ("copilot", "login")
        for forbidden in (
            "GROQ_API_KEY",
            "COPILOT_GITHUB_TOKEN",
            "COPILOT_PROVIDER_API_KEY",
            "COPILOT_PROVIDER_BEARER_TOKEN",
            "COPILOT_PROVIDER_BASE_URL",
        ):
            assert forbidden not in captured_envs[0]

        # 2. agy missing binary -> HTTP 400
        monkeypatch.setattr("dagger.server.resolve_cli_executable", lambda provider: None)
        assert http.post("/api/providers/agy/login").status_code == 400

        # 3. agy present & authenticated -> status="authenticated", requires_callback=False, available_models
        monkeypatch.setattr("shutil.which", lambda cmd: f"/usr/bin/{cmd}" if cmd == "agy" else None)
        monkeypatch.setattr(
            "dagger.server.resolve_cli_executable",
            lambda provider: f"/usr/bin/{provider}" if provider == "agy" else None,
        )
        agy_model = AvailableModel(
            provider_id="agy",
            model_id="gemini-4-neon-high",
            display_name="Gemini 4 Neon (High)",
            available=True,
            is_llm=True,
            discovery_source="live",
        )
        app.state.generator.next_results["agy"] = DiscoveryResult(
            provider_id="agy",
            status="authenticated",
            detail="Found at /usr/bin/agy (1 models)",
            models=[agy_model],
            discovery_status="ok",
        )
        agy_ok = http.post("/api/providers/agy/login")
        assert agy_ok.status_code == 200
        agy_body = agy_ok.json()
        assert agy_body["status"] == "authenticated"
        assert agy_body["requires_callback"] is False
        assert len(agy_body["available_models"]) == 1
        assert agy_body["provider_status"]["available_model_count"] == 1


def test_credentials_for_local_and_api_clearing_base_url_and_downshift_400(tmp_path, monkeypatch):
    from dagger.providers.discovery import DiscoveryResult
    from dagger.schema import AvailableModel
    from dagger.vault import get_base_url

    vault_file = tmp_path / "credentials.env"
    monkeypatch.setenv("DAGGER_CREDENTIALS_FILE", str(vault_file))

    class StubGenerator:
        def __init__(self, db, **kwargs):
            self.db = db
            self.last_discovery: dict[str, DiscoveryResult] = {}

        async def refresh_catalog(self):
            return []

        async def refresh_provider(self, provider_id: str) -> DiscoveryResult:
            if provider_id == "local":
                url = get_base_url("local") or "http://127.0.0.1:8080/v1"
                models = [
                    AvailableModel(
                        provider_id="local",
                        model_id="llama3.1:8b",
                        display_name="llama3.1:8b",
                        available=True,
                        is_llm=True,
                        discovery_source="live",
                    )
                ]
                res = DiscoveryResult(
                    provider_id="local",
                    status="authenticated",
                    detail=f"Healthy local endpoint at {url}",
                    models=models,
                    discovery_status="ok",
                    base_url=url,
                )
            else:
                url = get_base_url("api")
                models = (
                    [
                        AvailableModel(
                            provider_id="api",
                            model_id="gpt-4.1-mini",
                            display_name="gpt-4.1-mini",
                            available=True,
                            is_llm=True,
                            discovery_source="live",
                        )
                    ]
                    if url
                    else []
                )
                res = DiscoveryResult(
                    provider_id=provider_id,
                    status="configured",
                    detail="Configured",
                    models=models,
                    discovery_status="ok" if url else "unverified",
                    base_url=url,
                )
            await self.db.replace_provider_models(provider_id, res.models)
            self.last_discovery[provider_id] = res
            return res

        async def downshift_container(self, container_id: str, target_model=None, target_container_id=None):
            if container_id == "missing_container":
                raise ValueError(f"unknown container: {container_id}")
            raise ValueError(f"Model {target_model!r} is not available for provider 'groq'")

        def start(self):
            pass

        async def aclose(self):
            pass

    app = server.create_app(
        tmp_path / "dagger.sqlite3",
        tmp_path / "checkpoints.sqlite3",
        generator_factory=StubGenerator,
        container_dir=tmp_path / "containers",
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as http:
        _enroll_and_sign_in_owner(http)
        # 1. Local provider: keyless + base_url succeeds and discovers models
        local_resp = http.post(
            "/api/providers/credentials",
            json={"provider": "local", "base_url": "http://127.0.0.1:11434/v1"},
        )
        assert local_resp.status_code == 200
        local_body = local_resp.json()
        assert local_body["status"] == "saved"
        assert local_body["provider"] == "local"
        assert local_body["available_model_count"] == 1
        assert local_body["available_models"][0]["model_id"] == "llama3.1:8b"
        assert local_body["provider_status"]["base_url"] == "http://127.0.0.1:11434/v1"
        assert get_base_url("local") == "http://127.0.0.1:11434/v1"

        # Invalid local base_url -> HTTP 400
        bad_local = http.post(
            "/api/providers/credentials",
            json={"provider": "local", "base_url": "http://user:pass@127.0.0.1:11434/v1"},
        )
        assert bad_local.status_code == 400

        # 2. Custom API: save api_key + base_url, then clear base_url with ""
        api_resp = http.post(
            "/api/providers/credentials",
            json={"provider": "api", "api_key": "sk-test-123", "base_url": "https://api.example.test/v1"},
        )
        assert api_resp.status_code == 200
        assert api_resp.json()["available_model_count"] == 1
        assert api_resp.json()["provider_status"]["base_url"] == "https://api.example.test/v1"

        clear_resp = http.post(
            "/api/providers/credentials",
            json={"provider": "api", "api_key": "sk-test-123", "base_url": ""},
        )
        assert clear_resp.status_code == 200
        assert clear_resp.json()["available_model_count"] == 0
        assert clear_resp.json()["provider_status"]["base_url"] is None
        assert get_base_url("api") is None

        # 3. Cross-provider downshift raises ValueError -> HTTP 400 with detail
        ds_bad = http.post(
            "/api/containers/groq_fast_router/downshift",
            json={"target_model": "claude-haiku-4-5"},
        )
        assert ds_bad.status_code == 400
        assert "not available for provider" in ds_bad.json()["detail"]

        # Unknown container still returns HTTP 404
        ds_missing = http.post(
            "/api/containers/missing_container/downshift",
            json={"target_model": "llama-3.1-8b-instant"},
        )
        assert ds_missing.status_code == 404


@pytest.mark.asyncio
async def test_orchestrator_surfaces_human_questions_on_review_and_failure(tmp_path: Path) -> None:
    from httpx import ASGITransport, AsyncClient
    from dagger.schema import KanbanTask

    app = server.create_app(
        tmp_path / "dagger.sqlite3",
        tmp_path / "checkpoints.sqlite3",
        container_dir=tmp_path / "containers",
    )
    async with app.router.lifespan_context(app):
        orch = app.state.orchestrator
        # 1. Simulate human_review_gate pause
        task = KanbanTask(
            task_id="t-review",
            title="Review task",
            description="Needs review",
            status="Running",
            run_id="run-review",
        )
        await app.state.db.upsert_task(task)
        await orch._surface_human_questions(
            "t-review",
            ["Milestone 'M1' requires human input: Verify API contract"],
        )
        await orch._update_task("t-review", status="Review")

        updated = await app.state.db.get_task("t-review")
        assert updated is not None
        assert updated.status == "Review"
        assert updated.backlog_review is not None
        assert updated.backlog_review.questions == [
            "Milestone 'M1' requires human input: Verify API contract"
        ]

        # 2. Clarifying a Review task with questions moves it back to Backlog
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            clar_resp = await client.post(
                "/api/tasks/t-review/clarify",
                headers={"X-Dagger-Token": app.state.api_auth_token},
                json={
                    "question_answers": [
                        {
                            "question": "Milestone 'M1' requires human input: Verify API contract",
                            "answer": "Use v2 JSON schema",
                        }
                    ]
                },
            )
            assert clar_resp.status_code == 200
            body = clar_resp.json()
            assert body["status"] == "Backlog"
            assert body["backlog_review"]["answered_questions"][0]["answer"] == "Use v2 JSON schema"

            # 3. Non-Backlog task without questions still returns 409
            task_no_q = KanbanTask(
                task_id="t-failed-no-q",
                title="Failed no q",
                description="Failed",
                status="Failed",
            )
            await app.state.db.upsert_task(task_no_q)
            resp_409 = await client.post(
                "/api/tasks/t-failed-no-q/clarify",
                headers={"X-Dagger-Token": app.state.api_auth_token},
                json={"answer": "Retry"},
            )
            assert resp_409.status_code == 409


@pytest.mark.asyncio
async def test_orchestrator_start_surfaces_questions_only_when_needed_and_preserves_review(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock
    from dagger.schema import BacklogReview, KanbanTask, QuestionAnswer

    app = server.create_app(
        tmp_path / "dagger.sqlite3",
        tmp_path / "checkpoints.sqlite3",
        container_dir=tmp_path / "containers",
    )
    async with app.router.lifespan_context(app):
        orch = app.state.orchestrator

        # 1. Clean all-DOD_PASSED Review does NOT surface questions
        await app.state.db.upsert_task(
            KanbanTask(task_id="t-clean", title="Clean", description="Clean", status="Planning", run_id="run-clean")
        )
        orch.graph.ainvoke = AsyncMock(return_value={})
        orch.get_state = AsyncMock(
            return_value={
                "next": ("human_review_gate",),
                "milestones": [{"milestone_id": "m1", "title": "M1"}],
                "audits": {"m1": {"status": "DOD_PASSED", "human_review_required": False}},
            }
        )
        await orch.start("run-clean", "Clean", kanban_id="t-clean")
        clean_task = await app.state.db.get_task("t-clean")
        assert clean_task is not None
        assert clean_task.status == "Review"
        assert clean_task.backlog_review is None

        # 2. human_review_required=True surfaces question
        await app.state.db.upsert_task(
            KanbanTask(task_id="t-hr", title="HR", description="HR", status="Planning", run_id="run-hr")
        )
        orch.get_state = AsyncMock(
            return_value={
                "next": ("human_review_gate",),
                "milestones": [{"milestone_id": "m1", "title": "M1"}],
                "audits": {
                    "m1": {
                        "status": "DOD_FAILED",
                        "human_review_required": True,
                        "remediation_brief": "Need API key scope",
                    }
                },
            }
        )
        await orch.start("run-hr", "HR", kanban_id="t-hr")
        hr_task = await app.state.db.get_task("t-hr")
        assert hr_task is not None
        assert hr_task.status == "Review"
        assert hr_task.backlog_review is not None
        assert hr_task.backlog_review.questions == [
            "Milestone 'M1' requires human input: Need API key scope"
        ]

        # 3. Exception -> Failed surfaces error question while preserving existing BacklogReview fields
        await app.state.db.upsert_task(
            KanbanTask(
                task_id="t-err",
                title="Err",
                description="Err",
                status="Planning",
                run_id="run-err",
                backlog_review=BacklogReview(
                    readiness="ready",
                    refined_spec="Keep this spec",
                    answered_questions=[QuestionAnswer(question="Q1", answer="A1")],
                ),
            )
        )
        orch.graph.ainvoke = AsyncMock(side_effect=RuntimeError("Planner crashed"))
        with pytest.raises(RuntimeError, match="Planner crashed"):
            await orch.start("run-err", "Err", kanban_id="t-err")
        err_task = await app.state.db.get_task("t-err")
        assert err_task is not None
        assert err_task.status == "Failed"
        assert err_task.backlog_review is not None
        assert err_task.backlog_review.refined_spec == "Keep this spec"
        assert len(err_task.backlog_review.answered_questions) == 1
        assert "Planner crashed" in err_task.backlog_review.questions[0]


def test_backlog_review_pm_triage_full_auto_resolution_and_promotion(tmp_path: Path) -> None:
    import json
    import time
    from dagger.schema import AgentContainer, EndpointCapability
    from dagger.server import create_app

    triage_calls = 0
    backlog_calls = 0

    async def runner(container: AgentContainer, prompt: str) -> str:
        nonlocal triage_calls, backlog_calls
        assert container.allowed_tools == ["read", "search"]
        if "triaging backlog clarification questions" in prompt:
            triage_calls += 1
            return json.dumps(
                {
                    "decisions": [
                        {
                            "question": "Which DB mode is used?",
                            "answer": "SQLite WAL mode is configured in DaggerDB.",
                            "evidence": "src/dagger/db.py:PRAGMA journal_mode=WAL",
                            "confidence": "high",
                            "requires_human": False,
                        }
                    ]
                }
            )
        backlog_calls += 1
        if backlog_calls == 1:
            return json.dumps(
                {
                    "readiness": "needs_clarification",
                    "summary": "Needs DB mode clarification",
                    "refined_spec": "",
                    "acceptance_criteria": [],
                    "target_paths": [],
                    "questions": ["Which DB mode is used?"],
                    "missing_requirements": ["db mode"],
                }
            )
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "Ready for planning",
                "refined_spec": "Use SQLite WAL mode",
                "acceptance_criteria": ["WAL mode preserved"],
                "target_paths": ["src/dagger/db.py"],
                "questions": [],
                "missing_requirements": [],
            }
        )

    class _FakeRunner:
        def __init__(self, r):
            self.r = r

        async def run(self, container, task):
            return await self.r(container, task.prompt)

    class _FakeRegistry:
        def __init__(self, r):
            self.runner = _FakeRunner(r)

        def get(self, _provider):
            return self.runner

        async def run(self, container, task):
            return await self.runner.run(container, task)

    class _FakeOrch:
        def __init__(self, r):
            self.registry = _FakeRegistry(r)

        async def start(self, *_args, **_kwargs):
            return None

    app = create_app(
        tmp_path / "dagger.db",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        app.state.orchestrator = _FakeOrch(runner)
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet-4", healthy=True),
        )
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet-4",
            ),
        )
        res = client.post(
            "/api/tasks",
            json={
                "title": "Check DB mode",
                "description": "Verify DB settings",
                "auto_promote": True,
                "auto_groom": True,
            },
        )
        assert res.status_code == 201
        task_id = res.json()["task_id"]

        deadline = time.time() + 5.0
        task_data = None
        while time.time() < deadline:
            tasks_list = client.get("/api/tasks").json()
            task_data = next((t for t in tasks_list if t["task_id"] == task_id), None)
            if task_data and task_data.get("status") == "Planning":
                break
            time.sleep(0.05)

        assert task_data is not None
        assert task_data["status"] == "Planning"
        assert triage_calls == 1
        assert backlog_calls == 2
        assert "PM Auto-Clarifications:" in task_data["description"]
        assert "Verify DB settings" in task_data["description"]
        answered = task_data["backlog_review"]["answered_questions"]
        assert len(answered) == 1
        assert answered[0]["source"] == "pm_agent"
        assert answered[0]["evidence"] == "src/dagger/db.py:PRAGMA journal_mode=WAL"


def test_backlog_review_pm_triage_partial_resolution_escalates_remaining_only(tmp_path: Path) -> None:
    import json
    import time
    from dagger.schema import AgentContainer, EndpointCapability
    from dagger.server import create_app

    triage_calls = 0
    backlog_calls = 0

    async def runner(container: AgentContainer, prompt: str) -> str:
        nonlocal triage_calls, backlog_calls
        assert container.allowed_tools == ["read", "search"]
        if "Conversational Intake Agent" in prompt:
            return json.dumps(
                {
                    "reply": "Created task",
                    "proposed_tasks": [],
                    "clarifications": [],
                    "open_questions": [],
                    "readiness_score": 50,
                }
            )
        if "triaging backlog clarification questions" in prompt:
            triage_calls += 1
            return json.dumps(
                {
                    "decisions": [
                        {
                            "question": "Where is QuestionAnswer defined?",
                            "answer": "In src/dagger/schema.py",
                            "evidence": "src/dagger/schema.py:QuestionAnswer",
                            "confidence": "high",
                            "requires_human": False,
                        },
                        {
                            "question": "What should the default timeout be?",
                            "answer": "",
                            "evidence": "",
                            "confidence": "low",
                            "requires_human": True,
                        },
                    ]
                }
            )
        backlog_calls += 1
        return json.dumps(
            {
                "readiness": "needs_clarification",
                "summary": "Needs clarification",
                "refined_spec": "",
                "acceptance_criteria": [],
                "target_paths": [],
                "questions": [
                    "Where is QuestionAnswer defined?",
                    "What should the default timeout be?",
                ],
                "missing_requirements": ["timeout"],
            }
        )

    class _FakeRunner:
        def __init__(self, r):
            self.r = r

        async def run(self, container, task):
            return await self.r(container, task.prompt)

    class _FakeRegistry:
        def __init__(self, r):
            self.runner = _FakeRunner(r)

        def get(self, _provider):
            return self.runner

        async def run(self, container, task):
            return await self.runner.run(container, task)

    class _FakeOrch:
        def __init__(self, r):
            self.registry = _FakeRegistry(r)

        async def start(self, *_args, **_kwargs):
            return None

    app = create_app(
        tmp_path / "dagger.db",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        app.state.orchestrator = _FakeOrch(runner)
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet-4", healthy=True),
        )
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet-4",
            ),
        )
        thread_res = client.post("/api/intake/threads", json={"title": "Partial triage"})
        assert thread_res.status_code == 201
        thread_id = thread_res.json()["thread_id"]

        res = client.post(
            "/api/tasks",
            json={
                "title": "Partial triage task",
                "description": "Original desc",
                "intake_thread_id": thread_id,
                "auto_promote": True,
                "auto_groom": True,
            },
        )
        assert res.status_code == 201
        task_id = res.json()["task_id"]

        deadline = time.time() + 5.0
        task_data = None
        while time.time() < deadline:
            tasks_list = client.get("/api/tasks").json()
            task_data = next((t for t in tasks_list if t["task_id"] == task_id), None)
            if (
                task_data
                and task_data.get("readiness") == "needs_clarification"
                and backlog_calls >= 2
                and len((task_data.get("backlog_review") or {}).get("answered_questions", [])) == 1
            ):
                break
            time.sleep(0.05)

        assert task_data is not None
        assert task_data["status"] == "Backlog"
        assert task_data["readiness"] == "needs_clarification", task_data["backlog_review"]["summary"]
        assert triage_calls == 1
        assert backlog_calls == 2
        assert task_data["backlog_review"]["questions"] == ["What should the default timeout be?"]
        answered = task_data["backlog_review"]["answered_questions"]
        assert len(answered) == 1
        assert answered[0]["source"] == "pm_agent"
        assert answered[0]["evidence"] == "src/dagger/schema.py:QuestionAnswer"

        msgs_res = client.get(f"/api/intake/threads/{thread_id}")
        assert msgs_res.status_code == 200
        assistant_msgs = [
            m
            for m in msgs_res.json()["messages"]
            if m["role"] == "assistant" and m.get("open_questions")
        ]
        assert assistant_msgs
        assert assistant_msgs[-1]["open_questions"] == ["What should the default timeout be?"]


def test_backlog_review_pm_triage_preserves_followup_questions_from_rerun(tmp_path: Path) -> None:
    import json
    import time
    from dagger.schema import AgentContainer, EndpointCapability
    from dagger.server import create_app

    triage_calls = 0
    backlog_calls = 0

    async def runner(container: AgentContainer, prompt: str) -> str:
        nonlocal triage_calls, backlog_calls
        assert container.allowed_tools == ["read", "search"]
        if "triaging backlog clarification questions" in prompt:
            triage_calls += 1
            return json.dumps(
                {
                    "decisions": [
                        {
                            "question": "Which DB mode is used?",
                            "answer": "SQLite WAL mode",
                            "evidence": "src/dagger/db.py:PRAGMA journal_mode=WAL",
                            "confidence": "high",
                            "requires_human": False,
                        }
                    ]
                }
            )
        backlog_calls += 1
        if backlog_calls == 1:
            return json.dumps(
                {
                    "readiness": "needs_clarification",
                    "summary": "Needs DB mode",
                    "refined_spec": "",
                    "acceptance_criteria": [],
                    "target_paths": [],
                    "questions": ["Which DB mode is used?"],
                    "missing_requirements": ["db mode"],
                }
            )
        return json.dumps(
            {
                "readiness": "needs_clarification",
                "summary": "Needs follow-up",
                "refined_spec": "",
                "acceptance_criteria": [],
                "target_paths": [],
                "questions": ["Which DB mode is used?", "What retention period is required?"],
                "missing_requirements": ["retention"],
            }
        )

    class _FakeRunner:
        def __init__(self, r):
            self.r = r

        async def run(self, container, task):
            return await self.r(container, task.prompt)

    class _FakeRegistry:
        def __init__(self, r):
            self.runner = _FakeRunner(r)

        def get(self, _provider):
            return self.runner

        async def run(self, container, task):
            return await self.runner.run(container, task)

    class _FakeOrch:
        def __init__(self, r):
            self.registry = _FakeRegistry(r)

        async def start(self, *_args, **_kwargs):
            return None

    app = create_app(
        tmp_path / "dagger.db",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        app.state.orchestrator = _FakeOrch(runner)
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet-4", healthy=True),
        )
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet-4",
            ),
        )
        thread_res = client.post("/api/intake/threads", json={"title": "Followup triage"})
        assert thread_res.status_code == 201
        thread_id = thread_res.json()["thread_id"]

        res = client.post(
            "/api/tasks",
            json={
                "title": "Followup triage task",
                "description": "Original desc",
                "intake_thread_id": thread_id,
                "auto_promote": True,
                "auto_groom": True,
            },
        )
        assert res.status_code == 201
        task_id = res.json()["task_id"]

        deadline = time.time() + 5.0
        task_data = None
        while time.time() < deadline:
            tasks_list = client.get("/api/tasks").json()
            task_data = next((t for t in tasks_list if t["task_id"] == task_id), None)
            if (
                task_data
                and task_data.get("readiness") == "needs_clarification"
                and backlog_calls >= 2
                and len((task_data.get("backlog_review") or {}).get("answered_questions", [])) == 1
            ):
                break
            time.sleep(0.05)

        assert task_data is not None
        assert triage_calls == 1
        assert backlog_calls == 2
        assert task_data["backlog_review"]["questions"] == ["What retention period is required?"]
        assert len(task_data["backlog_review"]["answered_questions"]) == 1

        msgs_res = client.get(f"/api/intake/threads/{thread_id}")
        assert msgs_res.status_code == 200
        assistant_msgs = [
            m
            for m in msgs_res.json()["messages"]
            if m["role"] == "assistant" and m.get("open_questions")
        ]
        assert assistant_msgs
        assert assistant_msgs[-1]["open_questions"] == ["What retention period is required?"]


def test_patch_container_updates_active_and_model_preserving_readonly(client):
    auditor = {
        "container_id": "c-auditor-ro",
        "name": "Read-Only Auditor",
        "role": "repo_auditor",
        "provider": "claude",
        "model": "claude-sonnet-4",
        "allowed_tools": ["read", "search"],
        "active": True,
    }
    res_create = client.post("/api/containers", json=auditor)
    assert res_create.status_code == 201

    # Validation errors
    assert client.patch("/api/containers/c-auditor-ro", json={}).status_code == 422
    assert client.patch("/api/containers/c-auditor-ro", json={"model": "   "}).status_code == 422
    assert client.patch("/api/containers/does-not-exist", json={"active": False}).status_code == 404

    # Toggle active=False
    res_toggle = client.patch("/api/containers/c-auditor-ro", json={"active": False})
    assert res_toggle.status_code == 200
    body = res_toggle.json()
    assert body["status"] == "ok"
    assert body["container"]["active"] is False
    assert body["container"]["model"] == "claude-sonnet-4"
    assert body["container"]["role"] == "repo_auditor"
    assert body["container"]["allowed_tools"] == ["read", "search"]

    # Update model + active=True in one request
    res_both = client.patch(
        "/api/containers/c-auditor-ro",
        json={"active": True, "model": "claude-opus-4"},
    )
    assert res_both.status_code == 200
    updated = res_both.json()["container"]
    assert updated["active"] is True
    assert updated["model"] == "claude-opus-4"
    assert updated["role"] == "repo_auditor"
    assert updated["allowed_tools"] == ["read", "search"]

    # Verify persistence via GET /api/containers
    containers = client.get("/api/containers").json()
    persisted = next(c for c in containers if c["container_id"] == "c-auditor-ro")
    assert persisted["active"] is True
    assert persisted["model"] == "claude-opus-4"
    assert persisted["allowed_tools"] == ["read", "search"]


def test_bulk_toggle_containers_filters_and_preserves_readonly(client):
    seed = [
        {
            "container_id": "bulk-claude-ro",
            "name": "Claude Auditor",
            "role": "auditor",
            "provider": "claude",
            "model": "claude-sonnet-4",
            "allowed_tools": ["read", "search"],
            "active": True,
        },
        {
            "container_id": "bulk-claude-rw",
            "name": "Claude Engineer",
            "role": "engineer",
            "provider": "claude",
            "model": "claude-sonnet-4",
            "allowed_tools": ["read", "search", "edit", "run_command"],
            "active": True,
        },
        {
            "container_id": "bulk-gemini-ro",
            "name": "Gemini Auditor",
            "role": "auditor",
            "provider": "gemini",
            "model": "gemini-2.5-pro",
            "allowed_tools": ["read"],
            "active": True,
        },
    ]
    for item in seed:
        assert client.post("/api/containers", json=item).status_code == 201

    all_containers = client.get("/api/containers").json()
    expected_claude_ids = {
        c["container_id"] for c in all_containers if c["provider"].lower() == "claude"
    }
    expected_ro_ids = {
        c["container_id"]
        for c in all_containers
        if {t.strip().lower() for t in c["allowed_tools"] if t.strip()}.issubset(
            {"read", "search"}
        )
    }
    expected_claude_rw_ids = {
        c["container_id"]
        for c in all_containers
        if c["provider"].lower() == "claude"
        and not {t.strip().lower() for t in c["allowed_tools"] if t.strip()}.issubset(
            {"read", "search"}
        )
    }

    # Filter by provider (case-insensitive)
    res_prov = client.post(
        "/api/containers/bulk-toggle",
        json={"provider": "CLAUDE", "active": False},
    )
    assert res_prov.status_code == 200
    prov_body = res_prov.json()
    assert prov_body["status"] == "ok"
    assert prov_body["updated_count"] == len(expected_claude_ids)
    assert {c["container_id"] for c in prov_body["containers"]} == expected_claude_ids

    # Filter by read_only=True
    res_ro = client.post(
        "/api/containers/bulk-toggle",
        json={"read_only": True, "active": True},
    )
    assert res_ro.status_code == 200
    ro_ids = {c["container_id"] for c in res_ro.json()["containers"]}
    assert ro_ids == expected_ro_ids
    assert {"bulk-claude-ro", "bulk-gemini-ro"}.issubset(ro_ids)
    assert "bulk-claude-rw" not in ro_ids

    # Combined filter: provider=claude, read_only=False -> active=True
    res_combo = client.post(
        "/api/containers/bulk-toggle",
        json={"provider": "claude", "read_only": False, "active": True},
    )
    assert res_combo.status_code == 200
    combo_body = res_combo.json()
    assert combo_body["updated_count"] == len(expected_claude_rw_ids)
    combo_ids = {c["container_id"] for c in combo_body["containers"]}
    assert combo_ids == expected_claude_rw_ids
    assert "bulk-claude-rw" in combo_ids
    assert all(c["active"] is True for c in combo_body["containers"])

    # Verify read-only boundaries and persistence
    containers = client.get("/api/containers").json()
    claude_ro = next(c for c in containers if c["container_id"] == "bulk-claude-ro")
    assert claude_ro["active"] is True
    assert claude_ro["role"] == "auditor"
    assert claude_ro["allowed_tools"] == ["read", "search"]


def test_discovery_and_role_api(client, monkeypatch):
    from dagger.providers.discovery import DiscoveryResult
    from dagger.schema import AvailableModel

    async def refresh(pid):
        model = AvailableModel(provider_id=pid, model_id="test-live", display_name="Test")
        await client.app.state.db.replace_provider_models(pid, [model])
        return DiscoveryResult(provider_id=pid, status="authenticated", models=[model])

    monkeypatch.setattr(client.app.state.generator, "refresh_provider", refresh, raising=False)
    assert client.post("/api/providers/bad/discover").status_code == 400
    assert client.post("/api/providers/claude/discover").json()["available_models"][0]["model_id"] == "test-live"
    roles = client.get("/api/roles").json()["roles"]
    assert all(r["provider_id"] == "codex" and r["model_id"] == "gpt-6.3-astra" for r in roles)
    route = {"provider_id": "claude", "model_id": "test-live"}
    assert client.put("/api/roles/unknown", json=route).status_code == 400
    assert client.put("/api/roles/planner", json={**route, "provider_id": "codex"}).status_code == 400
    assert client.put("/api/roles/planner", json=route).json() == {"role": "planner", **route}
    assert {"role": "planner", **route} in client.get("/api/roles").json()["roles"]


def test_registry_page_serves_browser_module(client):
    page = client.get("/registry")
    assert page.status_code == 200
    assert '<script type="module" src="/registry.js">' in page.text
    module = client.get("/registry.js")
    assert module.headers["content-type"].startswith("text/javascript")
    assert "/api/roles/" in module.text
    assert "/discover" in module.text
