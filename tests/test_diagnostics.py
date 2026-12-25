"""Unit tests for DAGGER system diagnostics, CLI doctor, and health-audit API."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from dagger import cli
from dagger.db import DatabaseManager
from dagger.diagnostics import (
    _check_oauth_env_isolation,
    _run_live_probe,
    run_system_assessment,
)
from dagger.providers.base import ProviderError
from dagger.providers.discovery import DiscoveryResult
from dagger.schema import AvailableModel, EndpointCapability
from dagger.server import create_app


def _make_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "repo"
    (workspace / "external" / "SkillForge" / "skills").mkdir(parents=True)
    (workspace / "external" / "SkillForge" / "tools").mkdir(parents=True)
    (workspace / "external" / "SkillForge" / "tools" / "validate_skills.py").write_text("# ok\n", encoding="utf-8")
    (workspace / ".agent" / "skills" / "sample").mkdir(parents=True)
    (workspace / ".agent" / "skills" / "sample" / "SKILL.md").write_text(
        "---\nname: sample\ndescription: audit invariants\n---\nBody\n",
        encoding="utf-8",
    )
    return workspace


def _mock_discovery(provider_id: str, timeout: float = 5.0) -> DiscoveryResult:
    if provider_id == "groq":
        return DiscoveryResult(
            provider_id="groq",
            status="configured",
            models=[
                AvailableModel(provider_id="groq", model_id="llama-3.3-70b-versatile", display_name="Llama 3.3", is_llm=True),
                AvailableModel(provider_id="groq", model_id="whisper-large-v3", display_name="Whisper", is_llm=False),
            ],
        )
    return DiscoveryResult(provider_id=provider_id, status="missing_binary", models=[])


@pytest.mark.asyncio
async def test_offline_system_assessment_invariants_and_cleanup(tmp_path: Path) -> None:
    """Offline assessment verifies all 7 invariants, control plane, and leaves DB/workspace clean."""
    workspace = _make_workspace(tmp_path)
    db = DatabaseManager(tmp_path / "dagger.sqlite3")
    await db.initialize()
    try:
        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_mock_discovery),
            patch(
                "dagger.diagnostics.resolve_cli_executable",
                side_effect=lambda provider: f"/nvm/bin/{provider}" if provider in {"codex", "copilot"} else None,
            ),
        ):
            report = await run_system_assessment(workspace, db, live_probes=False)
        assert report.overall_status == "ok"
        assert report.live_probes is False
        assert len(report.providers) == 5
        assert all(p.probe_status == "skipped" for p in report.providers)
        provider_map = {p.provider: p for p in report.providers}
        assert provider_map["codex"].binary_available is True
        assert provider_map["copilot"].binary_available is True

        inv_map = {i.name: i for i in report.invariants}
        assert inv_map["subscription_oauth_env_isolation"].ok is True
        assert inv_map["sqlite_wal_mode"].ok is True
        assert inv_map["atomic_bus_handoff"].ok is True
        assert inv_map["loopback_server_default"].ok is True
        assert inv_map["bounded_retry_hop_limits"].ok is True
        assert inv_map["least_privilege_read_only_auditors"].ok is True
        assert inv_map["skillforge_integrity"].ok is True

        cp_map = {c.component: c for c in report.control_plane}
        assert all(cp_map[name].ok for name in ("IntakeAgent", "BacklogAgent", "ProjectManager", "Orchestrator", "DoDAuditor"))

        prov_map = {p.profile: p for p in report.agent_provisioning}
        assert prov_map["read_only"].ok is True
        assert prov_map["read_only"].read_only_enforced is True
        assert prov_map["read_only"].allowed_tools == ["read", "search"]
        assert prov_map["read_only"].cleanup_ok is True

        assert prov_map["write_capable"].ok is True
        assert prov_map["write_capable"].read_only_enforced is True
        assert prov_map["write_capable"].allowed_tools == ["read", "search", "write", "shell"]
        assert prov_map["write_capable"].cleanup_ok is True

        assert not any(c.container_id.startswith("diag-synth-") for c in await db.list_containers())
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_skillforge_integrity_uses_dagger_install_not_target_workspace(tmp_path: Path) -> None:
    """A managed repository need not contain DAGGER's bundled SkillForge checkout."""
    workspace = tmp_path / "ordinary-project"
    workspace.mkdir()
    install_root = tmp_path / "dagger-install"
    skillforge = install_root / "external" / "SkillForge"
    (skillforge / "skills").mkdir(parents=True)
    (skillforge / "tools").mkdir()
    (skillforge / "tools" / "validate_skills.py").write_text("# ok\n", encoding="utf-8")
    db = DatabaseManager(tmp_path / "dagger.sqlite3")
    await db.initialize()
    try:
        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_mock_discovery),
            patch("dagger.diagnostics.resolve_cli_executable", return_value=None),
            patch("dagger.paths.install_root", return_value=install_root),
        ):
            report = await run_system_assessment(workspace, db, live_probes=False)
        skillforge_check = next(item for item in report.invariants if item.name == "skillforge_integrity")
        assert skillforge_check.ok is True
        assert str(skillforge) in skillforge_check.detail
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_live_probe_statuses_and_oauth_isolation() -> None:
    """Live probe handles healthy JSON, auth-expired, malformed JSON, and OAuth env isolation."""
    assert _check_oauth_env_isolation() is True

    with patch("dagger.providers.cli_runners.AgyCliRunner.run", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = '{"status":"ok","provider":"agy"}'
        status, latency, err = await _run_live_probe("agy", "gemini-4-hydrogen-low")
        assert status == "ok"
        assert latency is not None and latency >= 0.0
        assert err is None

    with patch("dagger.providers.cli_runners.ClaudeCliRunner.run", new_callable=AsyncMock) as mock_run:
        mock_run.side_effect = ProviderError("401 unauthorized: token expired")
        status, _, err = await _run_live_probe("claude", "claude-sonnet")
        assert status == "auth_expired"
        assert err is not None

    with patch("dagger.providers.cli_runners.CodexCliRunner.run", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = "not valid json at all"
        status, _, err = await _run_live_probe("codex", "gpt-5")
        assert status == "malformed_json"
        assert err is not None


@pytest.mark.asyncio
async def test_groq_configured_discovery_and_live_probe_routing(tmp_path: Path) -> None:
    """Groq configured via vault/env filters LLM models and routes live probe to groq."""
    workspace = _make_workspace(tmp_path)
    db = DatabaseManager(tmp_path / "dagger.sqlite3")
    await db.initialize()
    try:
        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_mock_discovery),
            patch("dagger.diagnostics.resolve_cli_executable", return_value=None),
            patch("dagger.diagnostics._has_secret", side_effect=lambda k: k == "GROQ_API_KEY"),
            patch("dagger.providers.api_runner.OpenAICompatibleApiRunner.run", new_callable=AsyncMock) as mock_api_run,
        ):
            mock_api_run.return_value = '{"status":"ok","provider":"api"}'
            report = await run_system_assessment(workspace, db, live_probes=True)
            api_diag = next(p for p in report.providers if p.provider == "api")
            assert api_diag.auth_ok is True
            assert api_diag.eligible_models == ["llama-3.3-70b-versatile"]
            assert api_diag.probe_status == "ok"
            mock_api_run.assert_awaited_once()
            container_arg = mock_api_run.call_args[0][0]
            assert container_arg.provider == "api"
            assert container_arg.api_key_env == "GROQ_API_KEY"
            assert "api.groq.com" in (container_arg.base_url or "")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_live_assessment_degraded_on_probe_failure(tmp_path: Path) -> None:
    """When live_probes=True and a provider probe fails, overall_status is degraded."""
    workspace = _make_workspace(tmp_path)
    db = DatabaseManager(tmp_path / "dagger.sqlite3")
    await db.initialize()
    await db.upsert_capability(
        EndpointCapability(
            provider="agy",
            model_name="gemini-2.5-flash",
            healthy=True,
        )
    )
    try:
        def _agy_auth(pid: str, timeout: float = 5.0) -> DiscoveryResult:
            if pid == "agy":
                return DiscoveryResult(
                    provider_id="agy",
                    status="authenticated",
                    models=[AvailableModel(provider_id="agy", model_id="gemini-4-hydrogen-low", display_name="Hydrogen")],
                )
            return DiscoveryResult(provider_id=pid, status="missing_binary", models=[])

        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_agy_auth),
            patch(
                "dagger.diagnostics.resolve_cli_executable",
                side_effect=lambda provider: f"/usr/bin/{provider}" if provider == "agy" else None,
            ),
            patch("dagger.diagnostics._run_live_probe", new_callable=AsyncMock) as mock_probe,
        ):
            mock_probe.return_value = ("timeout", 25000.0, "Probe timed out")
            report = await run_system_assessment(workspace, db, live_probes=True)
            assert report.overall_status == "degraded"
            agy = next(p for p in report.providers if p.provider == "agy")
            assert agy.probe_status == "timeout"
    finally:
        await db.close()


def test_cli_doctor_json_and_summary(tmp_path: Path) -> None:
    """dagger doctor --json and default summary output work cleanly."""
    workspace = _make_workspace(tmp_path)
    state_dir = tmp_path / "state"

    runner = CliRunner()
    with (
        patch("dagger.paths.resolve_project", return_value=workspace),
        patch("dagger.paths.project_state_dir", return_value=state_dir),
        patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_mock_discovery),
        patch("dagger.diagnostics.resolve_cli_executable", return_value=None),
    ):
        res_json = runner.invoke(cli.app, ["doctor", "--json"])
        assert res_json.exit_code == 0, res_json.output
        payload = json.loads(res_json.output)
        assert payload["overall_status"] == "ok"
        assert "providers" in payload
        assert "invariants" in payload

        res_text = runner.invoke(cli.app, ["doctor"])
        assert res_text.exit_code == 0, res_text.output
        assert "DAGGER Doctor:" in res_text.output
        assert "Agent Provisioning:" in res_text.output
        assert "Control Plane:" in res_text.output
        assert "Invariants:" in res_text.output


def test_api_system_health_audit_endpoint(tmp_path: Path) -> None:
    """GET /api/system/health-audit?live=false returns serialized SystemAssessmentReport."""
    workspace = _make_workspace(tmp_path)

    with (
        patch("dagger.paths.resolve_project", return_value=workspace),
        patch("dagger.paths.project_state_dir", return_value=tmp_path / "data"),
        patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_mock_discovery),
        patch("dagger.diagnostics.resolve_cli_executable", return_value=None),
    ):
        app = create_app()
        with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
            resp = client.get("/api/system/health-audit?live=false")
            assert resp.status_code == 200
            data = resp.json()
            assert data["overall_status"] == "ok"
            assert data["live_probes"] is False
            assert len(data["invariants"]) == 7


@pytest.mark.asyncio
async def test_copilot_probe_prefers_universal_models_and_omits_default_model(tmp_path: Path) -> None:
    """Copilot live probe prefers gpt-4.1/gpt-5-mini/gpt-4o over claude-sonnet-4.6 and omits --model for default."""
    from dagger.providers.cli_runners import CopilotCliRunner
    from dagger.schema import AgentContainer

    # 1. CopilotCliRunner omits --model for empty/default/auto and passes it when explicitly set.
    runner = CopilotCliRunner()
    for default_model in ("", "default", "auto"):
        c = AgentContainer(
            container_id="copilot_test",
            name="Copilot Test",
            provider="copilot",
            model=default_model,
            role="worker",
            cost_tier="flat_subscription",
        )
        args = runner.arguments(c, "hello", None)
        assert "--model" not in args

    explicit_c = AgentContainer(
        container_id="copilot_test",
        name="Copilot Test",
        provider="copilot",
        model="gpt-4.1",
        role="worker",
        cost_tier="flat_subscription",
    )
    assert "--model" in runner.arguments(explicit_c, "hello", None)

    # 2. _assess_providers prefers gpt-4.1 ahead of claude-sonnet-4.6, and falls back to None if only claude-sonnet-4.6.
    workspace = _make_workspace(tmp_path)
    db = DatabaseManager(tmp_path / "dagger.sqlite3")
    await db.initialize()
    try:
        def _copilot_with_universal(pid: str, timeout: float = 5.0) -> DiscoveryResult:
            if pid == "copilot":
                return DiscoveryResult(
                    provider_id="copilot",
                    status="authenticated",
                    models=[
                        AvailableModel(provider_id="copilot", model_id="claude-sonnet-4.6", display_name="Claude"),
                        AvailableModel(provider_id="copilot", model_id="gpt-4.1", display_name="GPT-4.1"),
                        AvailableModel(provider_id="copilot", model_id="gpt-5-mini", display_name="GPT-5 Mini"),
                    ],
                )
            return DiscoveryResult(provider_id=pid, status="missing_binary", models=[])

        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_copilot_with_universal),
            patch("dagger.diagnostics.resolve_cli_executable", side_effect=lambda provider: "/usr/bin/copilot" if provider == "copilot" else None),
            patch("dagger.diagnostics._run_live_probe", new_callable=AsyncMock) as mock_probe,
        ):
            mock_probe.return_value = ("ok", 10.0, None)
            await run_system_assessment(workspace, db, live_probes=True)
            mock_probe.assert_awaited_once_with("copilot", "gpt-4.1")

        def _copilot_only_sonnet(pid: str, timeout: float = 5.0) -> DiscoveryResult:
            if pid == "copilot":
                return DiscoveryResult(
                    provider_id="copilot",
                    status="authenticated",
                    models=[AvailableModel(provider_id="copilot", model_id="claude-sonnet-4.6", display_name="Claude")],
                )
            return DiscoveryResult(provider_id=pid, status="missing_binary", models=[])

        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_copilot_only_sonnet),
            patch("dagger.diagnostics.resolve_cli_executable", side_effect=lambda provider: "/usr/bin/copilot" if provider == "copilot" else None),
            patch("dagger.diagnostics._run_live_probe", new_callable=AsyncMock) as mock_probe,
        ):
            mock_probe.return_value = ("ok", 10.0, None)
            await run_system_assessment(workspace, db, live_probes=True)
            mock_probe.assert_awaited_once_with("copilot", None)
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("partial", "healthy"), [(False, True), (True, False)])
async def test_skillforge_submodule_is_optional_but_not_half_installed(tmp_path: Path, partial, healthy) -> None:
    install_root = tmp_path / "dagger-install"
    skillforge = install_root / "external" / "SkillForge"
    skillforge.mkdir(parents=True)  # an uninitialised submodule is an empty directory
    if partial:
        (skillforge / "README.md").write_text("partial\n", encoding="utf-8")
    db = DatabaseManager(tmp_path / "dagger.sqlite3")
    await db.initialize()
    try:
        with (
            patch("dagger.diagnostics.discover_provider_models", new_callable=AsyncMock, side_effect=_mock_discovery),
            patch("dagger.diagnostics.resolve_cli_executable", return_value=None),
            patch("dagger.paths.install_root", return_value=install_root),
        ):
            report = await run_system_assessment(tmp_path, db, live_probes=False)
        check = next(item for item in report.invariants if item.name == "skillforge_integrity")
        assert check.ok is healthy
    finally:
        await db.close()
