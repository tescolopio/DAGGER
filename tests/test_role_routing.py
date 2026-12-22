import json

import pytest
from typer.testing import CliRunner

from dagger import cli, server
from dagger.agents.generator import AgentGenerator
from dagger.agents.project_manager import ProjectManager
from dagger.db import DatabaseManager
from dagger.providers.discovery import DiscoveryResult
from dagger.providers import BaseProvider, ProviderRegistry
from dagger.schema import (
    AgentContainer,
    AvailableModel,
    DefinitionOfDone,
    TaskEnvelope,
    KanbanTask,
)


def model(pid, name, **kwargs):
    return AvailableModel(provider_id=pid, model_id=name, display_name=name, **kwargs)


async def test_persistent_roles_reject_invalid_models_and_recover(db_path):
    async with DatabaseManager(db_path, seed_path=False) as db:
        assert await db.resolve_role("worker") is None
        await db.replace_provider_models(
            "api",
            [
                model("api", "text"),
                model("api", "audio", is_llm=False),
                model("api", "offline", available=False),
            ],
        )
        for name in ("audio", "offline", "unknown", ""):
            with pytest.raises(ValueError):
                await db.set_role_assignment("worker", "api", name)
        await db.set_role_assignment(" Worker ", " API ", " text ")
    async with DatabaseManager(db_path, seed_path=False) as db:
        assert await db.resolve_role("worker") == ("api", "text")
        await db.replace_provider_models("api", [])
        assert await db.resolve_role("worker") is None
        await db.replace_provider_models("api", [model("api", "text")])
        assert await db.resolve_role("worker") == ("api", "text")


def test_cli_discover_and_assign(tmp_path, monkeypatch):
    async def discover(pid, **kwargs):
        return DiscoveryResult(
            provider_id=pid,
            status="authenticated",
            discovery_status="ok",
            models=[model(pid, "live-model")],
        )

    monkeypatch.setattr("dagger.agents.generator.discover_provider_models", discover)
    runner = CliRunner()

    def invoke(*args):
        result = runner.invoke(cli.app, ["-C", str(tmp_path), *args])
        assert result.exit_code == 0, result.exception
        return json.loads(result.stdout)

    assert invoke("discover", "claude")["models"][0]["model_id"] == "live-model"
    saved = invoke("roles", "planner", "claude", "live-model")
    assert saved in invoke("roles")
    assert (
        runner.invoke(cli.app, ["-C", str(tmp_path), "roles", "worker"]).exit_code != 0
    )


async def test_codex_seed_and_catalog_fallback(tmp_path, db_path, monkeypatch):
    async with DatabaseManager(db_path) as db:
        gen = AgentGenerator(db, export_dir=tmp_path / "exports")
        names = ["other", "gpt-6.3-astra"]

        async def discover(pid, **kwargs):
            return DiscoveryResult(
                provider_id=pid,
                status="authenticated",
                discovery_status="ok",
                models=[model(pid, name) for name in names],
            )

        monkeypatch.setattr(gen, "_discover_for_provider", discover)
        assert (await db.get_container("tdd_engineer_codex")).model == names[1]
        await gen.refresh_provider("codex")
        assert await db.resolve_role("planner") == ("codex", names[1])
        names.pop()
        await gen.refresh_provider("codex")
        assert (await db.get_container("tdd_engineer_codex")).model == "other"
        assert await db.resolve_role("planner") is None


def test_planner_routes_to_service_and_preserves_fallback_order():
    first = AgentContainer(name="first", role="planner", provider="claude")
    local = AgentContainer(
        name="local", role="triage", provider="api", cost_tier="local_free"
    )
    api = AgentContainer(name="api", role="worker", provider="api", model="old")
    candidates = [first, local, api]
    routed = ProjectManager.prefer_route(candidates, ("api", "new"))
    assert routed[0].model == "new" and routed[0].container_id == api.container_id
    assert routed[1:] == [first, local]
    assert api.model == "old"
    assert ProjectManager.prefer_route(candidates, ("codex", "missing")) == candidates


@pytest.mark.parametrize(
    "role,tools", [("auditor", ["read", "search"]), ("worker", ["read", "write"])]
)
async def test_dispatch_preserves_tools_and_does_not_mutate_seed(
    db, tmp_path, role, tools
):
    source = AgentContainer(
        name="source", role=role, provider="gemini", allowed_tools=tools
    )
    target = AgentContainer(name="target", role="worker", provider="codex", active=True)
    await db.upsert_container(target)
    await db.replace_provider_models("codex", [model("codex", "assigned")])
    await db.set_role_assignment(role, "codex", "assigned")

    calls = []

    class Runner(BaseProvider):
        async def run(self, container, task):
            calls.append(container)
            return "done"

    registry = ProviderRegistry(defaults=False)
    registry.register("codex", Runner("codex"))
    await db.upsert_container(source)
    await db.upsert_task(KanbanTask(task_id="board", title="Board"))
    orch = server.Orchestrator(db, registry, None, bus_path=tmp_path / "bus")
    task = TaskEnvelope(
        task_id="t",
        run_id="r",
        kanban_id="board",
        prompt="work",
        container_id=source.container_id,
        parent_task_id="milestone",
        dod=DefinitionOfDone(acceptance_criteria=[]),
    )
    assert await orch._run_provider(source, task) == "done"
    (used,) = calls
    assert (used.provider, used.model, used.allowed_tools) == (
        "codex",
        "assigned",
        tools,
    )
    assert source.provider == "gemini"


async def test_search_tool_bypasses_llm_route(db, monkeypatch):
    source = AgentContainer(
        container_id="tavily_researcher",
        name="Search",
        role="researcher",
        provider="api",
        model="tavily-search",
        allowed_tools=["read", "search"],
    )
    await db.upsert_container(
        AgentContainer(name="Coder", role="worker", provider="codex", active=True)
    )
    await db.replace_provider_models("codex", [model("codex", "gpt-6.3-astra")])

    async def capture(self, container, envelope):
        return container

    monkeypatch.setattr(server.BaseOrchestrator, "_run_provider", capture)
    orch = server.Orchestrator.__new__(server.Orchestrator)
    orch.db = db
    assert await orch._run_provider(source, None) == source


async def test_codex_seed_prefers_astra_when_previous_model_disappears(
    db_path, tmp_path, monkeypatch
):
    async with DatabaseManager(db_path) as db:
        seed = await db.get_container("tdd_engineer_codex")
        seed.model = "retired"
        await db.upsert_container(seed)
        gen = AgentGenerator(db, export_dir=tmp_path / "exports")

        async def discover(pid, **kwargs):
            return DiscoveryResult(
                provider_id=pid,
                status="authenticated",
                discovery_status="ok",
                models=[model(pid, "other"), model(pid, "gpt-6.3-astra")],
            )

        monkeypatch.setattr(gen, "_discover_for_provider", discover)
        try:
            await gen.refresh_provider("codex")
            assert (await db.get_container(seed.container_id)).model == "gpt-6.3-astra"
        finally:
            await gen.aclose()
