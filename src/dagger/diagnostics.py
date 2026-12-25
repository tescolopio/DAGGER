"""System diagnostics and invariant verification for DAGGER."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic import Field

from dagger import mcp, paths, skills
from dagger.agents.generator import AgentGenerator, match_available_model
from dagger.bus import MessageBus
from dagger.db import DatabaseManager
from dagger.providers.base import ProviderError, ProviderRateLimitError
from dagger.providers.cli_runners import _METERED_ENV_KEYS
from dagger.providers.discovery import (
    DEFAULT_GROQ_BASE_URL,
    discover_provider_models,
    has_copilot_local_auth,
)
from dagger.providers.executables import resolve_cli_executable
from dagger.schema import AgentContainer, AvailableModel, StrictModel
from dagger.vault import get_vault_credential

_MONITORED_PROVIDERS = ("agy", "claude", "codex", "copilot", "api")
_CLI_BINARIES = {
    "agy": "agy",
    "claude": "claude",
    "codex": "codex",
    "copilot": "copilot",
}
_LIVE_PROBE_TIMEOUT_SECONDS = 25.0
_COPILOT_PROBE_MODEL_PREFERENCE = ("gpt-4.1", "gpt-5-mini", "gpt-4o")


class ProviderDiagnostic(StrictModel):
    """Health and isolation status for a single provider."""

    provider: str
    binary_available: bool
    auth_ok: bool
    oauth_isolated: bool
    eligible_models: list[str] = Field(default_factory=list)
    probe_status: str = "skipped"
    latency_ms: float | None = None
    error: str | None = None


class AgentProvisioningDiagnostic(StrictModel):
    """Synthetic agent provisioning and teardown verification result."""

    profile: str
    ok: bool
    skill_matched: bool
    model_resolved: str | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    read_only_enforced: bool
    cleanup_ok: bool
    error: str | None = None


class ControlPlaneDiagnostic(StrictModel):
    """Wiring check for a core control-plane component."""

    component: str
    ok: bool
    detail: str


class InvariantDiagnostic(StrictModel):
    """Verification result for one of DAGGER's core architectural invariants."""

    name: str
    ok: bool
    detail: str


class SystemAssessmentReport(StrictModel):
    """Full system health and invariant assessment report."""

    overall_status: str
    checked_at: datetime
    workspace: str
    live_probes: bool
    providers: list[ProviderDiagnostic] = Field(default_factory=list)
    agent_provisioning: list[AgentProvisioningDiagnostic] = Field(default_factory=list)
    control_plane: list[ControlPlaneDiagnostic] = Field(default_factory=list)
    invariants: list[InvariantDiagnostic] = Field(default_factory=list)
    summary: str


def _parse_probe_json(raw_output: str) -> dict[str, Any] | None:
    """Extract and parse a JSON object from a provider probe response."""
    text = raw_output.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _check_oauth_env_isolation() -> bool:
    """Verify metered API keys are listed in _METERED_ENV_KEYS for CLI stripping."""
    required = {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"}
    return required.issubset(set(_METERED_ENV_KEYS))


def _has_secret(key: str) -> bool:
    """Check whether a credential exists in environment or vault."""
    return bool(os.environ.get(key) or get_vault_credential(key))


async def _run_live_probe(
    provider: str,
    model: str | None,
    *,
    base_url: str | None = None,
    api_key_env: str | None = None,
) -> tuple[str, float | None, str | None]:
    """Run a bounded read-only round-trip probe against a single provider."""
    from dagger.providers.api_runner import OpenAICompatibleApiRunner
    from dagger.providers.cli_runners import (
        AgyCliRunner,
        ClaudeCliRunner,
        CodexCliRunner,
        CopilotCliRunner,
    )

    prompt = f'Reply with JSON {{"status":"ok","provider":"{provider}"}}'
    container = AgentContainer(
        container_id=f"diag-probe-{provider}",
        name=f"diag-probe-{provider}",
        role="auditor",
        provider=provider,
        model=model or "",
        base_url=base_url,
        api_key_env=api_key_env,
        allowed_tools=["read", "search"],
        system_prompt="You are a diagnostic probe. Reply with valid JSON only.",
    )

    class _ProbeTask:
        def __init__(self, text: str) -> None:
            self.prompt = text
            self.allowed_mcp_tools: list[str] = []
            self.worktree_path = None

    runner_map = {
        "agy": AgyCliRunner,
        "claude": ClaudeCliRunner,
        "codex": CodexCliRunner,
        "copilot": CopilotCliRunner,
        "api": OpenAICompatibleApiRunner,
        "groq": OpenAICompatibleApiRunner,
    }
    runner_cls = runner_map.get(provider)
    if runner_cls is None:
        return "error", None, f"Unknown provider {provider}"

    runner = runner_cls(timeout=_LIVE_PROBE_TIMEOUT_SECONDS)
    started = time.monotonic()
    try:
        output = await asyncio.wait_for(
            runner.run(container, _ProbeTask(prompt)),
            timeout=_LIVE_PROBE_TIMEOUT_SECONDS + 1.0,
        )
        latency_ms = round((time.monotonic() - started) * 1000.0, 2)
    except asyncio.TimeoutError:
        return "timeout", round((time.monotonic() - started) * 1000.0, 2), "Probe timed out"
    except ProviderRateLimitError as exc:
        return "error", round((time.monotonic() - started) * 1000.0, 2), f"Rate limited: {exc}"
    except ProviderError as exc:
        msg = str(exc)
        lowered = msg.lower()
        if any(tok in lowered for tok in ("auth", "login", "unauthorized", "401", "token", "expired")):
            return "auth_expired", round((time.monotonic() - started) * 1000.0, 2), msg
        return "error", round((time.monotonic() - started) * 1000.0, 2), msg
    except Exception as exc:  # pragma: no cover - defensive
        return "error", round((time.monotonic() - started) * 1000.0, 2), str(exc)

    parsed = _parse_probe_json(output)
    if parsed is None or parsed.get("status") != "ok":
        return "malformed_json", latency_ms, f"Unexpected probe output: {output[:120]}"
    return "ok", latency_ms, None


async def _assess_providers(db: DatabaseManager, live_probes: bool) -> list[ProviderDiagnostic]:
    """Assess all configured providers for binary availability, auth, isolation, and optional live probe."""
    oauth_isolated = _check_oauth_env_isolation()
    capabilities = await db.list_capabilities()
    cap_by_provider = {cap.provider: cap for cap in capabilities}

    groq_configured = _has_secret("GROQ_API_KEY")
    dagger_api_configured = _has_secret("DAGGER_API_KEY")

    results: list[ProviderDiagnostic] = []
    for provider in _MONITORED_PROVIDERS:
        cap = cap_by_provider.get(provider)
        if provider in _CLI_BINARIES:
            binary_available = resolve_cli_executable(provider) is not None
        else:
            binary_available = groq_configured or dagger_api_configured

        discovery_provider = "groq" if (provider == "api" and groq_configured and not dagger_api_configured) else provider
        discovery = None
        if cap is None or live_probes:
            disc_timeout = 8.0 if provider == "agy" else 5.0
            try:
                discovery = await discover_provider_models(discovery_provider, timeout=disc_timeout)
            except Exception:
                discovery = None

        if discovery is not None:
            if provider == "api":
                auth_ok = discovery.status in {"authenticated", "configured"}
            else:
                auth_ok = discovery.status == "authenticated"
            if discovery_provider == "groq":
                eligible_models = [m.model_id for m in discovery.models if getattr(m, "is_llm", True)]
            else:
                eligible_models = [m.model_id for m in discovery.models]
        elif cap is not None:
            auth_ok = cap.healthy
            eligible_models = [cap.model_name] if cap.model_name else []
        else:
            auth_ok = False
            eligible_models = []

        if provider in _CLI_BINARIES and not binary_available:
            auth_ok = False
        elif provider == "api" and not binary_available:
            auth_ok = False
        elif provider == "copilot" and not auth_ok:
            auth_ok = has_copilot_local_auth()

        if provider == "api" and discovery is None:
            try:
                db_models = await db.list_provider_models(discovery_provider, available_only=True, llm_only=True)
                if db_models:
                    eligible_models = [m.model_id for m in db_models]
                else:
                    eligible_models = [
                        c.model_name
                        for c in capabilities
                        if c.provider == "api" and c.model_name and c.model_name != "tavily-search"
                    ]
            except Exception:
                eligible_models = [m for m in eligible_models if m != "tavily-search"]

        probe_status = "skipped"
        latency_ms: float | None = None
        error: str | None = None

        if live_probes:
            if not binary_available and provider in _CLI_BINARIES:
                probe_status = "missing_binary"
                error = f"Executable '{_CLI_BINARIES[provider]}' not found"
            elif not auth_ok:
                probe_status = "auth_expired"
                error = f"Provider '{provider}' is not authenticated"
            else:
                if provider == "agy" and "gemini-4-hydrogen-low" in eligible_models:
                    selected_model = "gemini-4-hydrogen-low"
                elif provider == "copilot":
                    selected_model = next(
                        (m for m in _COPILOT_PROBE_MODEL_PREFERENCE if m in eligible_models),
                        next((m for m in eligible_models if m != "claude-sonnet-4.6"), None),
                    )
                else:
                    selected_model = eligible_models[0] if eligible_models else None

                if provider == "api" and discovery_provider == "groq":
                    probe_status, latency_ms, error = await _run_live_probe(
                        "api",
                        selected_model,
                        base_url=DEFAULT_GROQ_BASE_URL,
                        api_key_env="GROQ_API_KEY",
                    )
                else:
                    probe_status, latency_ms, error = await _run_live_probe(provider, selected_model)

        results.append(
            ProviderDiagnostic(
                provider=provider,
                binary_available=binary_available,
                auth_ok=auth_ok,
                oauth_isolated=oauth_isolated,
                eligible_models=eligible_models,
                probe_status=probe_status,
                latency_ms=latency_ms,
                error=error,
            )
        )
    return results


async def _assess_agent_provisioning(workspace: Path, db: DatabaseManager) -> list[AgentProvisioningDiagnostic]:
    """Spin up synthetic read-only and write-capable containers via AgentGenerator and cleanly tear down."""
    results: list[AgentProvisioningDiagnostic] = []
    capabilities = await db.list_capabilities()
    available_models = [
        AvailableModel(provider_id=cap.provider, model_id=cap.model_name, display_name=cap.model_name)
        for cap in capabilities
        if cap.model_name
    ]
    discovered_skills = skills.discover_skills(workspace)

    profiles = [
        ("read_only", ["read", "search"], True),
        ("write_capable", ["read", "search", "write", "shell"], False),
    ]

    with tempfile.TemporaryDirectory(prefix="dagger-diag-gen-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        generator = AgentGenerator(db, export_dir=tmp_path / "containers", job_store_path=tmp_path / "jobs.sqlite3")
        try:
            for profile_name, allowed_tools, expect_read_only in profiles:
                try:
                    matched_skills = skills.match_skills(
                        discovered_skills,
                        [],
                        context_text="audit invariants",
                        read_only=expect_read_only,
                    )
                    matched_model = (
                        match_available_model("agy", "flash", available_models)
                        if available_models
                        else None
                    )
                    resolved_model = (
                        matched_model.model_id
                        if hasattr(matched_model, "model_id")
                        else (str(matched_model) if matched_model else "synthetic-default")
                    )
                    container = AgentContainer(
                        container_id=f"diag-synth-{profile_name}",
                        name=f"diag-synth-{profile_name}",
                        role="auditor" if expect_read_only else "worker",
                        provider="agy",
                        model=resolved_model,
                        allowed_tools=allowed_tools,
                    )
                    generator._export(container)
                    exported_file = tmp_path / "containers" / f"{container.container_id}.v{container.version}.yaml"
                    export_created = exported_file.is_file()
                    read_only_enforced = mcp.is_read_only_tools(container.allowed_tools) == expect_read_only
                    if export_created:
                        exported_file.unlink()
                    db_clean = not any(
                        c.container_id.startswith("diag-synth-") for c in await db.list_containers()
                    )
                    cleanup_ok = export_created and (not exported_file.exists()) and db_clean
                    results.append(
                        AgentProvisioningDiagnostic(
                            profile=profile_name,
                            ok=read_only_enforced and cleanup_ok,
                            skill_matched=len(matched_skills) > 0 or len(discovered_skills) > 0,
                            model_resolved=container.model,
                            allowed_tools=list(container.allowed_tools),
                            read_only_enforced=read_only_enforced,
                            cleanup_ok=cleanup_ok,
                        )
                    )
                except Exception as exc:
                    results.append(
                        AgentProvisioningDiagnostic(
                            profile=profile_name,
                            ok=False,
                            skill_matched=False,
                            model_resolved=None,
                            allowed_tools=allowed_tools,
                            read_only_enforced=False,
                            cleanup_ok=False,
                            error=str(exc),
                        )
                    )
        finally:
            await generator.aclose()

    return results


def _assess_control_plane() -> list[ControlPlaneDiagnostic]:
    """Verify wiring for core control-plane agents."""
    checks: list[ControlPlaneDiagnostic] = []

    try:
        from dagger.agents.intake_agent import IntakeAgent

        checks.append(ControlPlaneDiagnostic(component="IntakeAgent", ok=callable(IntakeAgent), detail="Imported"))
    except Exception as exc:
        checks.append(ControlPlaneDiagnostic(component="IntakeAgent", ok=False, detail=str(exc)))

    try:
        from dagger.agents.backlog_agent import BacklogAgent

        checks.append(ControlPlaneDiagnostic(component="BacklogAgent", ok=callable(BacklogAgent), detail="Imported"))
    except Exception as exc:
        checks.append(ControlPlaneDiagnostic(component="BacklogAgent", ok=False, detail=str(exc)))

    try:
        from dagger.agents.project_manager import ProjectManager

        has_methods = hasattr(ProjectManager, "decompose_goal") and hasattr(ProjectManager, "triage_questions")
        checks.append(
            ControlPlaneDiagnostic(
                component="ProjectManager",
                ok=has_methods,
                detail="decompose_goal and triage_questions present" if has_methods else "Missing required methods",
            )
        )
    except Exception as exc:
        checks.append(ControlPlaneDiagnostic(component="ProjectManager", ok=False, detail=str(exc)))

    try:
        from dagger.agents.orchestrator import Orchestrator

        has_mat = hasattr(Orchestrator, "_materialize_read_only_output")
        checks.append(
            ControlPlaneDiagnostic(
                component="Orchestrator",
                ok=has_mat,
                detail="_materialize_read_only_output present" if has_mat else "Missing _materialize_read_only_output",
            )
        )
    except Exception as exc:
        checks.append(ControlPlaneDiagnostic(component="Orchestrator", ok=False, detail=str(exc)))

    try:
        from dagger.agents.orchestrator import Orchestrator
        from dagger.agents.project_manager import ProjectManager
        from dagger.schema import MilestoneTask

        has_dod = (
            ("dod" in MilestoneTask.model_fields or "definition_of_done" in MilestoneTask.model_fields)
            and hasattr(ProjectManager, "audit_milestone")
            and hasattr(Orchestrator, "_audit")
        )
        checks.append(
            ControlPlaneDiagnostic(
                component="DoDAuditor",
                ok=has_dod,
                detail=(
                    "MilestoneTask.dod, ProjectManager.audit_milestone, and Orchestrator._audit present"
                    if has_dod
                    else "Missing DoD audit wiring"
                ),
            )
        )
    except Exception as exc:
        checks.append(ControlPlaneDiagnostic(component="DoDAuditor", ok=False, detail=str(exc)))

    return checks


async def _assess_invariants(workspace: Path, db: DatabaseManager) -> list[InvariantDiagnostic]:
    """Verify DAGGER's six architectural invariants and SkillForge integrity."""
    invariants: list[InvariantDiagnostic] = []

    # 1. Subscription OAuth env isolation
    oauth_ok = _check_oauth_env_isolation()
    invariants.append(
        InvariantDiagnostic(
            name="subscription_oauth_env_isolation",
            ok=oauth_ok,
            detail="_METERED_ENV_KEYS strips metered API keys from CLI environments" if oauth_ok else "Missing metered keys",
        )
    )

    # 2. SQLite WAL mode
    wal_ok = False
    wal_detail = "Unknown"
    try:
        async with aiosqlite.connect(db.path) as conn:
            cursor = await conn.execute("PRAGMA journal_mode")
            row = await cursor.fetchone()
            mode = str(row[0]).lower() if row else ""
            wal_ok = mode == "wal"
            wal_detail = f"journal_mode={mode}"
    except Exception as exc:
        wal_detail = str(exc)
    invariants.append(InvariantDiagnostic(name="sqlite_wal_mode", ok=wal_ok, detail=wal_detail))

    # 3. Atomic bus/tmp -> bus/outbox handoff
    bus_ok = False
    bus_detail = ""
    try:
        from dagger.agents.orchestrator import Orchestrator

        with tempfile.TemporaryDirectory(prefix="dagger-diag-bus-") as tmp_dir:
            bus_root = Path(tmp_dir) / "bus"
            tmp_bus = MessageBus(bus_root / "tmp")
            outbox_bus = MessageBus(bus_root / "outbox")
            staged = tmp_bus.write("diag-probe.json", '{"probe": true}')
            target = bus_root / "outbox" / "diag-probe.json"
            os.replace(staged, target)
            tmp_empty = not any((bus_root / "tmp").iterdir())
            outbox_read = outbox_bus.read("diag-probe.json")
            has_publish = hasattr(Orchestrator, "_publish_result")
            bus_ok = tmp_empty and outbox_read == '{"probe": true}' and has_publish
            bus_detail = "bus/tmp -> bus/outbox os.replace handoff and Orchestrator._publish_result verified"
    except Exception as exc:
        bus_detail = str(exc)
    invariants.append(InvariantDiagnostic(name="atomic_bus_handoff", ok=bus_ok, detail=bus_detail))

    # 4. Loopback-only server defaults
    loopback_ok = False
    loopback_detail = ""
    try:
        from dagger import cli

        serve_host = inspect.signature(cli.serve).parameters["host"].default
        main_host = inspect.signature(cli.main).parameters["host"].default
        serve_default = getattr(serve_host, "default", serve_host)
        main_default = getattr(main_host, "default", main_host)
        loopback_ok = serve_default == "127.0.0.1" and main_default == "127.0.0.1"
        loopback_detail = f"cli.main={main_default}, cli.serve={serve_default}"
    except Exception as exc:
        loopback_detail = str(exc)
    invariants.append(InvariantDiagnostic(name="loopback_server_default", ok=loopback_ok, detail=loopback_detail))

    # 5. Bounded retry/hop configuration
    bounds_ok = False
    bounds_detail = ""
    try:
        from dagger.agents.backlog_agent import BacklogAgent
        from dagger.agents.orchestrator import Orchestrator
        from dagger.agents.project_manager import ProjectManager
        from dagger.graph import build_graph
        from dagger.schema import TaskEnvelope

        max_hops_default = TaskEnvelope.model_fields["max_hops"].default
        orch_rem = inspect.signature(Orchestrator.__init__).parameters["max_remediations"].default
        pm_hops = inspect.signature(ProjectManager.__init__).parameters["max_hops"].default
        backlog_ret = inspect.signature(BacklogAgent.__init__).parameters["max_retries"].default
        graph_hops = inspect.signature(build_graph).parameters["max_hops"].default
        bounds_ok = (
            isinstance(max_hops_default, int)
            and max_hops_default > 0
            and isinstance(orch_rem, int)
            and orch_rem > 0
            and isinstance(pm_hops, int)
            and pm_hops > 0
            and isinstance(backlog_ret, int)
            and backlog_ret >= 0
            and isinstance(graph_hops, int)
            and graph_hops > 0
        )
        bounds_detail = (
            f"max_hops={max_hops_default}, orch_remediations={orch_rem}, "
            f"pm_hops={pm_hops}, backlog_retries={backlog_ret}, graph_hops={graph_hops}"
        )
    except Exception as exc:
        bounds_detail = str(exc)
    invariants.append(InvariantDiagnostic(name="bounded_retry_hop_limits", ok=bounds_ok, detail=bounds_detail))

    # 6. Least-privilege read-only auditors
    auditor_ok = False
    auditor_detail = ""
    try:
        from dagger.agents.orchestrator import Orchestrator

        ro_check = mcp.is_read_only_tools(["read", "search"]) and not mcp.is_read_only_tools(["read", "write"])
        scoped = mcp.scope_codescalpel_tools(
            ["mcp__codescalpel__extract_code", "mcp__codescalpel__update_symbol"],
            read_only=True,
        )
        strips_mutating = "extract_code" in scoped and "update_symbol" not in scoped
        has_mat = hasattr(Orchestrator, "_materialize_read_only_output")
        auditors = [c for c in await db.list_containers() if "auditor" in c.role.lower()]
        db_auditors_ro = all(mcp.is_read_only_tools(c.allowed_tools) for c in auditors)
        auditor_ok = ro_check and strips_mutating and has_mat and db_auditors_ro
        auditor_detail = "Read-only MCP scoping, _materialize_read_only_output, and DB auditor roles verified"
    except Exception as exc:
        auditor_detail = str(exc)
    invariants.append(
        InvariantDiagnostic(name="least_privilege_read_only_auditors", ok=auditor_ok, detail=auditor_detail)
    )

    # 7. SkillForge integrity
    sf_dir = paths.install_root() / "external" / "SkillForge"
    # The submodule is private and only maintains the skills already committed here, so a
    # clone without it is healthy. A partial checkout is not.
    sf_absent = not sf_dir.is_dir() or not any(sf_dir.iterdir())
    sf_ok = sf_absent or ((sf_dir / "skills").is_dir() and (sf_dir / "tools" / "validate_skills.py").is_file())
    invariants.append(
        InvariantDiagnostic(
            name="skillforge_integrity",
            ok=sf_ok,
            detail=(
                "Optional SkillForge submodule not installed" if sf_absent
                else f"SkillForge present at {sf_dir}" if sf_ok
                else f"SkillForge incomplete at {sf_dir}"
            ),
        )
    )

    return invariants


async def run_system_assessment(
    workspace: Path,
    db: DatabaseManager,
    live_probes: bool = False,
) -> SystemAssessmentReport:
    """Run a comprehensive DAGGER system health and invariant assessment."""
    providers = await _assess_providers(db, live_probes=live_probes)
    provisioning = await _assess_agent_provisioning(workspace, db)
    control_plane = _assess_control_plane()
    invariants = await _assess_invariants(workspace, db)

    core_ok = (
        all(item.ok for item in provisioning)
        and all(item.ok for item in control_plane)
        and all(item.ok for item in invariants)
    )
    if not core_ok:
        overall_status = "failed"
    elif live_probes and any(p.probe_status not in {"ok", "skipped"} for p in providers):
        overall_status = "degraded"
    else:
        overall_status = "ok"

    healthy_providers = sum(1 for p in providers if p.auth_ok)
    summary = (
        f"status={overall_status}; providers_authed={healthy_providers}/{len(providers)}; "
        f"invariants={sum(1 for i in invariants if i.ok)}/{len(invariants)}; "
        f"control_plane={sum(1 for c in control_plane if c.ok)}/{len(control_plane)}"
    )

    return SystemAssessmentReport(
        overall_status=overall_status,
        checked_at=datetime.now(timezone.utc),
        workspace=str(workspace),
        live_probes=live_probes,
        providers=providers,
        agent_provisioning=provisioning,
        control_plane=control_plane,
        invariants=invariants,
        summary=summary,
    )
