"""Local control-plane API and graph event stream."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import anyio
import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.requests import HTTPConnection
from starlette.types import Receive, Scope, Send
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel, Field, ValidationError
from watchfiles import awatch

from .server_project import create_project_router
from .identity import LocalIdentityStore, Principal, write_local_trust
from dagger import paths
from dagger.dynamic.governance import redact_secrets
from dagger.workspaces import Workspace, WorkspaceStore
from dagger.agents.backlog_agent import BacklogAgent
from dagger.agents.generator import AgentGenerator
from dagger.agents.intake_agent import IntakeAgent, normalize_attachments
from dagger.agents.orchestrator import Orchestrator as BaseOrchestrator
from dagger.agents.project_manager import ProjectManager
from dagger.bus import EventBus
from dagger.db import DatabaseManager
from dagger.schema import (
    AgentContainer,
    AvailableModel,
    BacklogReview,
    DefinitionOfDone,
    IntakeMessage,
    QuestionAnswer,
    IntakeThread,
    KanbanTask,
    ProposedTask,
    ProviderCredentialStatus,
    TaskEnvelope,
)
from dagger.providers import ProviderError, ProviderRegistry
from dagger.providers.cli_runners import AgyCliRunner
from dagger.providers.base import ProviderInvocationError, describe_failure
from dagger.project_ai import (
    ProjectAIExecution,
    ProjectAIProviderError,
    ProjectAIProviderResult,
    execute_project_ai as execute_project_ai_operation,
)
from dagger.semantic_reviewer import (
    ProvisionalReviewExecution,
    execute_semantic_review as execute_semantic_review_operation,
)
from dagger.semantic_correction import (
    execute_semantic_correction as execute_semantic_correction_operation,
)
from dagger.semantic_review_workflow import execute_authoritative_review
from dagger.providers.discovery import (
    CLI_PROBE_STRIPPED_ENV,
    SERVICE_PROVIDER_BY_ID,
    SERVICE_PROVIDER_METADATA,
    DiscoveryResult,
    discover_provider_models,
    has_copilot_local_auth,
)
from dagger.providers.executables import resolve_cli_executable
from dagger.vault import get_base_url, get_vault_credential, save_provider_credentials

logger = logging.getLogger(__name__)


class LoginCompleteRequest(BaseModel):
    input: str = ""


class HumanLoginRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class AgentCredentialRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    role: str


class MemberInvitationRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=1, max_length=120)
    role: str


class AcceptInvitationRequest(BaseModel):
    invitation: str = Field(min_length=20, max_length=256)
    password: str = Field(min_length=14, max_length=1024)


class AssurancePolicyRequest(BaseModel):
    required_reviewer_independence: Literal["IR-0", "IR-1", "IR-2", "IR-3", "IR-4", "IR-5"]


def _trusted_websocket_origin(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        expected_scheme = "https" if websocket.url.scheme == "wss" else "http"
        host = websocket.headers.get("host", "").strip().lower()
        return (
            parsed.scheme == expected_scheme
            and parsed.netloc.lower() == host
            and _is_loopback_host(host)
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or 1 <= parsed.port <= 65535)
        )
    except ValueError:
        return False


class RunRequest(BaseModel):
    goal: str
    run_id: str | None = None


class ReviewRequest(BaseModel):
    decision: bool | str | dict[str, Any]


class CredentialsRequest(BaseModel):
    provider: str
    api_key: str = ""
    base_url: str | None = None


class RoleRequest(BaseModel):
    provider_id: str
    model_id: str


class DownshiftRequest(BaseModel):
    target_model: str | None = None
    target_container_id: str | None = None


class ContainerUpdateRequest(BaseModel):
    active: bool | None = None
    model: str | None = None


class BulkToggleContainersRequest(BaseModel):
    provider: str | None = None
    read_only: bool | None = None
    active: bool


_PM_ROLE_PRIORITY: dict[str, int] = {
    "architect": 0,
    "planner": 0,
    "project_manager": 0,
    "repo_auditor": 1,
    "auditor": 1,
    "engineer": 2,
    "developer": 2,
    "worker": 2,
    "patcher": 2,
    "coder": 2,
    "fast_auditor": 3,
    "fast_router": 4,
    "triage": 4,
    "researcher": 5,
}
_PM_COST_PRIORITY: dict[str, int] = {
    "flat_subscription": 0,
    "local_free": 1,
    "metered_api": 2,
}
_PM_LIGHTWEIGHT_MODEL_MARKERS = ("flash", "hydrogen", "mini", "haiku", "lite", "nano")


def _is_swarm_container(container: AgentContainer) -> bool:
    return container.container_id == "agy_swarm_squad" or container.role == "swarm_squad"


def _infer_service_provider(container: AgentContainer) -> str:
    try:
        from dagger.agents.generator import infer_service_provider

        return infer_service_provider(container)
    except ImportError:
        pass
    if container.cost_tier == "local_free":
        return "local"
    if container.provider in ("claude", "codex", "copilot", "agy"):
        return container.provider
    cid = container.container_id.lower()
    burl = (container.base_url or "").lower()
    model = (container.model or "").lower()
    if "tavily" in cid or model == "tavily-search":
        return "tavily"
    if "groq" in cid or "groq.com" in burl:
        return "groq"
    return "api"


def _is_non_llm_container(container: AgentContainer, capabilities: list[Any]) -> bool:
    service_provider = _infer_service_provider(container)
    if (
        container.container_id == "tavily_researcher"
        or service_provider == "tavily"
        or (container.model or "").strip().lower() == "tavily-search"
    ):
        return True
    matching_caps = [
        item
        for item in capabilities
        if item.provider == container.provider
        and (container.model is None or item.model_name == container.model)
    ]
    if matching_caps and all(getattr(item, "is_llm", True) is False for item in matching_caps):
        return True
    return False


def _model_matches_available(
    service_provider: str, container_model: str | None, model: AvailableModel
) -> bool:
    if not container_model:
        return True
    try:
        from dagger.agents.generator import match_available_model

        return match_available_model(service_provider, container_model, [model]) is not None
    except ImportError:
        pass
    raw = container_model.strip().lower()
    if raw == model.model_id.strip().lower():
        return True
    if model.display_name and raw == model.display_name.strip().lower():
        return True
    if service_provider == "agy":
        known_aliases = {
            label.strip().lower(): slug.strip().lower()
            for slug, label in AgyCliRunner.SUPPORTED_MODEL_SPECS
        }
        if known_aliases.get(raw) == model.model_id.strip().lower():
            return True
    return False


def _pm_container_sort_key(container: AgentContainer) -> tuple[int, int, int, str]:
    role = container.role.casefold()
    if role in _PM_ROLE_PRIORITY:
        role_rank = _PM_ROLE_PRIORITY[role]
    elif "architect" in role or "plan" in role:
        role_rank = 0
    elif "research" in role:
        role_rank = 5
    elif "triage" in role or "router" in role:
        role_rank = 4
    elif "fast" in role:
        role_rank = 3
    elif "auditor" in role:
        role_rank = 1
    else:
        role_rank = 2
    model_lower = (container.model or "").casefold()
    is_lightweight = container.cost_tier == "local_free" or any(
        marker in model_lower for marker in _PM_LIGHTWEIGHT_MODEL_MARKERS
    )
    return (
        role_rank,
        _PM_COST_PRIORITY.get(container.cost_tier, 3),
        1 if is_lightweight else 0,
        container.container_id,
    )


def _select_pm_containers(
    containers: list[AgentContainer],
    capabilities: list[Any],
    provider_models: list[AvailableModel] | None = None,
) -> list[AgentContainer]:
    """Return ranked active+healthy non-swarm LLM containers suitable for PM planning."""
    healthy = {
        (item.provider, item.model_name)
        for item in capabilities
        if item.healthy
        and getattr(item, "available", True)
        and getattr(item, "is_llm", True)
    }
    discovered_by_provider: dict[str, list[AvailableModel]] = {}
    for model in provider_models or []:
        discovered_by_provider.setdefault(model.provider_id.strip().lower(), []).append(model)

    eligible: list[tuple[int, AgentContainer]] = []
    for item in containers:
        if not item.active or _is_swarm_container(item) or _is_non_llm_container(item, capabilities):
            continue
        if not any(
            provider == item.provider and (item.model is None or model == item.model)
            for provider, model in healthy
        ):
            continue
        service_provider = _infer_service_provider(item)
        sp_models = discovered_by_provider.get(service_provider, [])
        availability_rank = 0
        if sp_models:
            matched = [
                m for m in sp_models if _model_matches_available(service_provider, item.model, m)
            ]
            if matched and all(not m.is_llm for m in matched):
                continue
            if any(m.available and m.is_llm for m in matched):
                availability_rank = 0
            else:
                availability_rank = 1
        eligible.append((availability_rank, item))

    eligible.sort(key=lambda pair: (pair[0], _pm_container_sort_key(pair[1])))
    return [container for _, container in eligible]


def _persist_api_token(data_path: Path | None, token: str) -> None:
    if data_path is not None:
        data_path.mkdir(parents=True, exist_ok=True)
        token_file = data_path / "session.token"
        token_file.write_text(token, encoding="utf-8")
        os.chmod(token_file, 0o600)


def _instance_cookie_name(request: HTTPConnection, name: str) -> str:
    port = request.url.port or (443 if request.url.scheme in {"https", "wss"} else 80)
    return f"{name}_{port}"


def _verify_api_token(request: HTTPConnection, expected_token: str | None) -> bool:
    if not expected_token:
        return True
    provided = None
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        provided = auth_header[7:].strip()
    if not provided:
        provided = request.headers.get("x-dagger-token", "").strip() or None
    if not provided:
        provided = request.cookies.get(_instance_cookie_name(request, "dagger_session"), "").strip() or None
    return bool(provided and hmac.compare_digest(provided, expected_token))


def _install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def _http_exception_handler(_request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": redact_secrets(exc.detail)},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"detail": redact_secrets(exc.errors())},
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(_request: Request, _exc: Exception):
        logger.exception("Unhandled server error")
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )


class Orchestrator(BaseOrchestrator):
    """Apply worker preferences at dispatch without changing the stored tool policy."""

    async def _run_provider(self, container, envelope, **kwargs):
        if _is_non_llm_container(container, []):
            return await super()._run_provider(container, envelope, **kwargs)
        envelope_id = (
            getattr(envelope, "task_id", None)
            or getattr(envelope, "envelope_id", None)
            or getattr(envelope, "id", None)
            or getattr(envelope, "milestone_id", None)
        )
        if kwargs.get("dynamic_assigned") or (
            envelope_id is not None
            and envelope_id in getattr(self, "_dynamic_assigned_envelopes", set())
        ):
            return await super()._run_provider(container, envelope, **kwargs)
        read_only = {t.lower() for t in container.allowed_tools} <= {"read", "search"}
        route = await self.db.resolve_role("auditor" if read_only else "worker")
        if route:
            provider, model = route
            for target in await self.db.list_containers():
                if (target.active and not _is_swarm_container(target)
                        and _infer_service_provider(target) == provider):
                    container = container.model_copy(update={
                        "provider": target.provider,
                        "cost_tier": target.cost_tier,
                        "base_url": target.base_url,
                        "use_token_auth": target.use_token_auth,
                        "model": model,
                    })
                    break
        elif _is_swarm_container(container):
            return await super()._run_provider(container, envelope, **kwargs)
        return await super()._run_provider(container, envelope, **kwargs)


class TaskClarifyRequest(BaseModel):
    answer: str | None = None
    question_answers: list[QuestionAnswer] = Field(default_factory=list)
    note: str | None = None


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver", "test"}


def _is_loopback_host(host_header: str) -> bool:
    raw = host_header.strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        host = raw.split("]", 1)[0] + "]"
    else:
        host = raw.split(":", 1)[0]
    return host in _LOOPBACK_HOSTS


def _is_loopback_origin(url_value: str) -> bool:
    try:
        parsed = urlsplit(url_value.strip())
        hostname = (parsed.hostname or "").lower()
        return hostname in {"127.0.0.1", "localhost", "::1"}
    except ValueError:
        return False


def _project_ai_unmetered_container(container: AgentContainer, provider_id: str) -> bool:
    if provider_id in {"claude", "codex", "copilot", "agy"}:
        return (
            container.provider == provider_id
            and container.cost_tier == "flat_subscription"
            and not container.use_token_auth
        )
    if provider_id in {"local", "ollama", "lmstudio"}:
        if (
            container.provider not in {"api", "local", "ollama", "lmstudio"}
            or container.cost_tier != "local_free"
            or container.api_key_env
        ):
            return False
        return _is_loopback_origin(container.base_url or "http://127.0.0.1")
    return False


def _same_origin_url(request: Request, url_value: str) -> bool:
    try:
        parsed = urlsplit(url_value.strip())
        return (
            parsed.scheme == request.url.scheme
            and parsed.netloc.lower() == request.headers.get("host", "").strip().lower()
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def _is_trusted_browser_bootstrap(request: Request) -> bool:
    if (
        request.headers.get("sec-fetch-site", "").strip().lower() != "same-origin"
        or request.headers.get("sec-fetch-mode", "").strip().lower() != "cors"
        or request.headers.get("sec-fetch-dest", "").strip().lower() != "empty"
    ):
        return False
    origin = request.headers.get("origin", "").strip()
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        return (
            _same_origin_url(request, origin)
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def create_app(
    db_path: str | Path | None = None,
    checkpoint_path: str | Path | None = None,
    *,
    generator_factory: Any = AgentGenerator,
    container_dir: str | Path | None = None,
    project: str | Path | None = None,
    include_bundled_containers: bool = False,
    auto_local_owner: bool = False,
) -> FastAPI:
    """Create an app, optionally overriding storage paths for an isolated instance.

    The project (the repository agents work on) defaults to DAGGER_PROJECT or the git root
    of the current directory; its state lives outside the project (see dagger.paths).
    """
    project_root = paths.resolve_project(project)
    data_path = paths.project_state_dir(project_root)
    if container_dir is not None:
        writable_definitions = Path(container_dir)
        bundled_definitions = paths.bundled_containers_dir() if include_bundled_containers else None
    else:
        writable_definitions = paths.writable_containers_dir(project_root)
        bundled_definitions = paths.bundled_containers_dir()
        if bundled_definitions.resolve() == writable_definitions.resolve():
            bundled_definitions = None
    skill_roots = paths.bundled_skill_roots(project_root)
    database_path = Path(db_path) if db_path is not None else data_path / "dagger.sqlite3"
    if db_path is not None:
        data_path = database_path.parent
    checkpoint_file = (
        Path(checkpoint_path) if checkpoint_path is not None else data_path / "checkpoints.sqlite3"
    )
    deployment_profile = os.environ.get(
        "DAGGER_DEPLOYMENT_PROFILE", "PERSONAL_LOCAL"
    ).strip().upper()
    if deployment_profile not in {"PERSONAL_LOCAL", "HIGH_ASSURANCE"}:
        raise ValueError(
            "DAGGER_DEPLOYMENT_PROFILE must be PERSONAL_LOCAL or HIGH_ASSURANCE"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database_path.parent.mkdir(parents=True, exist_ok=True)
        checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
        _persist_api_token(data_path, app.state.api_auth_token)
        db = DatabaseManager(database_path)
        await db.initialize()
        generator = None
        jobs: set[asyncio.Task] = set()
        try:
            async with AsyncSqliteSaver.from_conn_string(str(checkpoint_file)) as checkpointer:
                checkpointer.serde = JsonPlusSerializer(
                    pickle_fallback=False, allowed_msgpack_modules=None
                )
                await checkpointer.conn.execute("PRAGMA journal_mode=WAL")
                await checkpointer.conn.execute("PRAGMA foreign_keys=ON")
                async with checkpointer.conn.execute("PRAGMA integrity_check") as cursor:
                    result = await cursor.fetchone()
                if result is None or result[0] != "ok":
                    raise RuntimeError(f"Checkpoint database integrity check failed: {result}")
                bus = EventBus()
                try:
                    registry = ProviderRegistry(db=db)
                except TypeError:
                    registry = ProviderRegistry()

                async def execute(
                    prompt: str, *, role: str, project_id: str = "default"
                ) -> str:
                    containers = await db.list_containers()
                    capabilities = await db.list_capabilities()
                    provider_models = await db.list_provider_models()
                    candidates = _select_pm_containers(containers, capabilities, provider_models)
                    candidates = ProjectManager.prefer_route(candidates, await db.resolve_role(role))
                    if not candidates:
                        raise RuntimeError("No available non-swarm agent container is configured for PM planning")
                    errors: list[str] = []
                    for container in candidates:
                        pm_container = container.model_copy(update={"allowed_tools": ["read", "search"]})
                        sp = _infer_service_provider(pm_container)
                        dynamic_cp_ref = getattr(app.state, "dynamic_control_plane", None)
                        if dynamic_cp_ref is not None:
                            allowed, reason = await dynamic_cp_ref.governance.is_provider_authorized(
                                project_id, sp, pm_container.cost_tier
                            )
                            if not allowed:
                                errors.append(f"{pm_container.container_id} ({sp}): {reason}")
                                continue
                        manager.provider = pm_container.provider
                        manager.model = pm_container.model
                        try:
                            result = await registry.get(pm_container.provider).run(
                                pm_container,
                                TaskEnvelope(
                                    task_id=str(uuid4()),
                                    run_id=str(uuid4()),
                                    kanban_id=str(uuid4()),
                                    project_id=project_id,
                                    prompt=prompt,
                                    container_id=pm_container.container_id,
                                    worktree_path=str(project_root),
                                    dod=DefinitionOfDone(acceptance_criteria=[]),
                                ),
                            )
                            text = result if isinstance(result, str) else str(result)
                            if role == "planner":
                                from dagger.agents.project_manager import _parse_planner_json

                                _parse_planner_json(text)
                            return text
                        except (ProviderError, ValueError) as exc:
                            logger.warning(
                                "PM planner container %s (%s) failed: %s",
                                pm_container.container_id,
                                pm_container.provider,
                                exc,
                            )
                            errors.append(f"{pm_container.container_id} ({pm_container.provider}): {exc}")
                    raise RuntimeError("All PM planner containers failed: " + "; ".join(errors))

                import inspect
                from dagger.dynamic import DynamicControlPlane

                dynamic_cp = DynamicControlPlane(db)
                await dynamic_cp.initialize()
                app.state.dynamic_control_plane = dynamic_cp
                app.state._dynamic_initialized = True

                pm_kwargs: dict[str, Any] = {
                    "planner": partial(execute, role="planner"),
                    "worker": partial(execute, role="worker"),
                    "workspace": project_root,
                }
                if "dynamic_control_plane" in inspect.signature(ProjectManager).parameters:
                    pm_kwargs["dynamic_control_plane"] = dynamic_cp
                manager = ProjectManager(**pm_kwargs)
                bus_path = data_path / "bus"
                orch_kwargs: dict[str, Any] = {
                    "bus": bus,
                    "checkpointer": checkpointer,
                    "bus_path": bus_path,
                    "worktree_path": project_root,
                    "skill_roots": skill_roots,
                }
                if "dynamic_control_plane" in inspect.signature(Orchestrator).parameters:
                    orch_kwargs["dynamic_control_plane"] = dynamic_cp
                orchestrator = Orchestrator(db, registry, manager, **orch_kwargs)
                bus_path.mkdir(parents=True, exist_ok=True)
                definitions_path = writable_definitions
                definitions_path.mkdir(parents=True, exist_ok=True)
                user_loaded_ids: set[str] = set()

                async def load_definition(path: Path, *, initial: bool = False, is_user: bool = False) -> None:
                    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in {".yaml", ".yml"}:
                        return
                    try:
                        document = yaml.safe_load(path.read_text(encoding="utf-8"))
                        values = document.get("containers", [document]) if isinstance(document, dict) else document
                        if not isinstance(values, list):
                            raise ValueError("expected a container or list of containers")
                        containers = [AgentContainer.model_validate(value) for value in values]
                        for container in containers:
                            is_auditor = (
                                "auditor" in container.container_id.lower()
                                or "auditor" in (container.name or "").lower()
                                or str(getattr(container, "role", "")).lower() == "auditor"
                            )
                            if is_auditor and not (
                                {t.lower() for t in container.allowed_tools} <= {"read", "search"}
                            ):
                                logger.warning("Blocked auditor privilege escalation in %s for %s", path, container.container_id)
                                continue
                            if container.cost_tier == "metered_api" and container.active:
                                policy = await db.get_project_provider_policy("default")
                                if not (policy and policy.paid_consumption_authorized):
                                    container = container.model_copy(update={"active": False})
                            current = await db.get_container(container.container_id)
                            if initial:
                                if is_user:
                                    user_loaded_ids.add(container.container_id)
                                elif container.container_id in user_loaded_ids:
                                    continue
                                elif current and container.version <= current.version:
                                    continue
                            elif current and container.version < current.version:
                                continue
                            await db.upsert_container(container)
                        await bus.publish({"type": "container_updated"})
                    except (OSError, ValueError, yaml.YAMLError, ValidationError):
                        logger.exception("Could not reload container definitions from %s", path)

                # The writable catalog loads first so a user's definition wins over the bundled one.
                for directory in (definitions_path, bundled_definitions):
                    if directory is not None and directory.is_dir():
                        for path in sorted(directory.iterdir()):
                            await load_definition(path, initial=True, is_user=(directory == definitions_path))

                generator = generator_factory(
                    db, job_store_path=data_path / "scheduler.sqlite3",
                    export_dir=definitions_path,
                )
                await generator.refresh_catalog()
                generator.start()
                app.state.db = db
                app.state.identity_store = LocalIdentityStore(db)
                if auto_local_owner and deployment_profile == "PERSONAL_LOCAL":
                    # Only when no owner exists, so disabling local trust later sticks.
                    owner = await app.state.identity_store.provision_local_owner()
                    if owner is not None:
                        for existing in await db.projects.list_projects():
                            await app.state.identity_store.attach_existing_project_owner(
                                existing.project_id, owner
                            )
                        write_local_trust(data_path, owner.principal_id)
                app.state.workspace_root = project_root
                app.state.skill_roots = skill_roots
                app.state.data_path = data_path
                app.state.bus = bus
                app.state.orchestrator = orchestrator
                app.state.generator = generator
                app.state.jobs = jobs
                app.state.active_runs = set()
                app.state.active_backlog_reviews = set()
                app.state.semantic_review_tasks = {}
                app.state.semantic_correction_tasks = {}
                app.state.backlog_semaphore = asyncio.Semaphore(2)
                app.state.login_sessions = {}
                if hasattr(orchestrator, "recover_orphaned_runs"):
                    await orchestrator.recover_orphaned_runs()
                if hasattr(db, "projects"):
                    await db.projects.recover_interrupted_workflows()
                    await db.projects.recover_interrupted_semantic_corrections()

                async def watch_bus() -> None:
                    async for changes in awatch(bus_path):
                        await bus.publish({"type": "file_changed", "count": len(changes)})

                async def watch_definitions() -> None:
                    async for changes in awatch(definitions_path):
                        for _, path in changes:
                            await load_definition(Path(path))

                async def recover_semantic_reviews() -> None:
                    attempts: dict[str, int] = {}
                    while True:
                        for review in await db.projects.list_recoverable_semantic_reviews():
                            active = app.state.semantic_review_tasks.get(review.review_id)
                            if active is not None and not active.done():
                                continue
                            count = attempts.get(review.review_id, 0)
                            if count >= 3:
                                if count == 3:
                                    logger.error("Semantic review %s exceeded its recovery attempt limit", review.review_id)
                                    attempts[review.review_id] = count + 1
                                continue
                            attempts[review.review_id] = count + 1
                            schedule_semantic_review(review.project_id, review.review_id)
                        await asyncio.sleep(30)

                recovery = asyncio.create_task(recover_semantic_reviews())
                jobs.add(recovery)

                async def recover_semantic_corrections() -> None:
                    while True:
                        for correction in await db.projects.list_recoverable_semantic_corrections():
                            active = app.state.semantic_correction_tasks.get(
                                correction.source_review_id
                            )
                            if active is not None and not active.done():
                                continue
                            schedule_semantic_correction(
                                correction.project_id, correction.source_review_id
                            )
                        await asyncio.sleep(30)

                correction_recovery = asyncio.create_task(
                    recover_semantic_corrections()
                )
                jobs.add(correction_recovery)

                def report_recovery_failure(task: asyncio.Task) -> None:
                    if not task.cancelled() and task.exception() is not None:
                        logger.error("Semantic review recovery stopped: %s", type(task.exception()).__name__)

                recovery.add_done_callback(report_recovery_failure)
                watchers = [
                    asyncio.create_task(watch_bus()),
                    asyncio.create_task(watch_definitions()),
                    recovery,
                ]
                try:
                    yield
                finally:
                    for watcher in watchers:
                        watcher.cancel()
                    for job in jobs:
                        job.cancel()
                    for session in list(app.state.login_sessions.values()):
                        await _terminate_login_session(session)
                    app.state.login_sessions.clear()
                    await asyncio.gather(*watchers, *jobs, return_exceptions=True)
                    await generator.aclose()
        finally:
            await db.close()

    app = FastAPI(title="DAGGER", lifespan=lifespan)
    app.state.api_auth_token = secrets.token_urlsafe(32)
    app.state.deployment_profile = deployment_profile
    _install_exception_handlers(app)

    @app.middleware("http")
    async def _security_middleware(request: Request, call_next):
        path = request.url.path
        host_header = request.headers.get("host", "")
        if host_header and not _is_loopback_host(host_header):
            return JSONResponse(status_code=403, content={"detail": "Forbidden: non-loopback Host header"})
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Forbidden: cross-site request blocked"})
            origin = request.headers.get("origin", "").strip()
            if origin and not _same_origin_url(request, origin):
                return JSONResponse(status_code=403, content={"detail": "Forbidden: cross-origin request blocked"})
            referer = request.headers.get("referer", "").strip()
            if referer and not _same_origin_url(request, referer):
                return JSONResponse(status_code=403, content={"detail": "Forbidden: cross-origin referer blocked"})
            if path in {"/api/auth/login", "/api/auth/accept-invitation"} and not (
                request.headers.get("origin") and _same_origin_url(request, request.headers["origin"])
            ):
                return JSONResponse(status_code=403, content={"detail": "Identity changes require a same-origin browser request"})

        principal: Principal | None = None
        identity_store = getattr(app.state, "identity_store", None)
        if identity_store is not None:
            principal = await identity_store.authenticate_session(
                request.cookies.get(_instance_cookie_name(request, "dagger_identity"))
            )
            if principal is None:
                authorization = request.headers.get("authorization", "")
                bearer = authorization[7:].strip() if authorization.lower().startswith("bearer ") else None
                principal = await identity_store.authenticate_agent(bearer)
        legacy_authenticated = _verify_api_token(
            request, getattr(app.state, "api_auth_token", None)
        )
        local_trust_mode = False
        if (
            legacy_authenticated and identity_store is not None
            and deployment_profile == "PERSONAL_LOCAL" and request.client is not None
        ):
            try:
                loopback_peer = ipaddress.ip_address(request.client.host).is_loopback
            except ValueError:
                loopback_peer = False
            if loopback_peer:
                try:
                    trust = json.loads((data_path / "local-trust.json").read_text(encoding="utf-8"))
                except FileNotFoundError:
                    trust = None
                except (OSError, ValueError):
                    logger.exception("Could not read local trust configuration")
                    return JSONResponse(status_code=503, content={"detail": "Invalid local trust configuration"})
                if trust is not None:
                    if not isinstance(trust, dict) or not isinstance(trust.get("owner_id"), str):
                        return JSONResponse(status_code=503, content={"detail": "Invalid local trust configuration"})
                    trusted_owner = await identity_store.active_instance_owner(trust["owner_id"])
                    if trusted_owner is None:
                        return JSONResponse(status_code=503, content={"detail": "Trusted local owner is unavailable"})
                    if principal is None:
                        principal = trusted_owner
                    local_trust_mode = True
        if principal is None and legacy_authenticated:
            principal = Principal(
                "local-api-service", "service", "Legacy local API service"
            )
        request.state.principal = principal
        request.state.local_trust_mode = local_trust_mode

        open_auth_paths = {
            "/api/auth/session",
            "/api/auth/login",
            "/api/auth/identity",
            "/api/auth/accept-invitation",
        }
        if path.startswith("/api/") and path not in open_auth_paths:
            if principal is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized: a valid local identity or API credential is required"},
                )

        if path == "/api/projects":
            if request.method in {"GET", "POST"} and (
                principal is None or principal.kind == "service"
            ):
                return JSONResponse(status_code=403, content={"detail": "A project identity is required"})
            if request.method == "POST" and not (
                principal.kind == "human" and principal.instance_owner
            ):
                return JSONResponse(status_code=403, content={"detail": "An enrolled human Project Owner is required"})

        project_id: str | None = None
        if path.startswith("/api/projects/"):
            project_id = path.split("/", 3)[3].split("/", 1)[0]
        elif path.startswith("/api/dynamic/projects/"):
            project_id = path.split("/", 4)[4].split("/", 1)[0]
        elif path.startswith("/api/dynamic/policies/project/"):
            policy_project_id = path.rsplit("/", 1)[-1]
            if policy_project_id != "default":
                project_id = policy_project_id
        elif request.query_params.get("project_id") not in {None, "", "default"}:
            project_id = request.query_params["project_id"]
        if project_id and principal is not None:
            action = "read" if request.method in {"GET", "HEAD"} else "contribute"
            if path.endswith("/plans/generate"):
                action = "planning"
            if "semantic-reviews" in path:
                action = "review"
            if path.endswith("/corrections"):
                action = "planning"
            if path.endswith("/agents"):
                action = "membership_admin"
            if "/members/" in path:
                action = "membership_admin"
            if path.endswith("/assurance-policy"):
                action = "governance"
            if path.startswith("/api/dynamic/policies/project/"):
                action = "governance"
            if any(
                segment in path
                for segment in (
                    "/approve", "/publish", "/authorize", "/approve-and-start",
                    "/provider-policy",
                )
            ):
                action = "governance"
            if not await identity_store.authorize(principal, project_id, action):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Project membership or role does not authorize this operation"},
                )

        global_governance_paths = (
            "/api/dynamic/resources/limits",
            "/api/providers/credentials",
        )
        global_governance = (
            path in global_governance_paths
            or path == "/api/dynamic/policies/project/default"
            or path.startswith("/api/dynamic/capabilities/")
            or path.startswith("/api/dynamic/roles/")
            or path.startswith("/api/admin/")
            or (path.startswith("/api/providers/") and "/login" in path)
        )
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and global_governance:
            if principal is None or principal.kind != "human" or not principal.instance_owner:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "An enrolled human Project Owner is required for governance changes"},
                )

        if path.startswith("/api/") and path not in open_auth_paths and not legacy_authenticated:
            # Human sessions and scoped agent credentials are valid API credentials.
            if principal is None:
                return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
        return await call_next(request)

    @app.get("/api/auth/session")
    async def auth_session(request: Request):
        expected_token = getattr(app.state, "api_auth_token", None)
        if not _verify_api_token(request, expected_token) and not _is_trusted_browser_bootstrap(request):
            raise HTTPException(status_code=401, detail="Unauthorized: session bootstrap requires a same-origin browser fetch")
        response = JSONResponse({"authenticated": True})
        if expected_token:
            response.set_cookie(
                key=_instance_cookie_name(request, "dagger_session"),
                value=expected_token,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return response

    @app.get("/api/auth/identity")
    async def auth_identity(request: Request):
        principal = getattr(request.state, "principal", None)
        return {
            "authenticated": principal is not None and principal.kind != "service",
            "local_trust_mode": getattr(request.state, "local_trust_mode", False),
            "identity": (
                {
                    "id": principal.principal_id,
                    "kind": principal.kind,
                    "display_name": principal.display_name,
                    "username": principal.username,
                    "instance_owner": principal.instance_owner,
                }
                if principal is not None and principal.kind != "service"
                else None
            ),
            "owner_enrollment_required": await app.state.identity_store.owner_enrollment_required(),
        }

    @app.post("/api/auth/login")
    async def auth_login(payload: HumanLoginRequest, request: Request):
        result = await app.state.identity_store.login(payload.username, payload.password)
        if result is None:
            raise HTTPException(status_code=401, detail="Invalid username or passphrase")
        token, principal = result
        response = JSONResponse(
            {
                "authenticated": True,
                "identity": {
                    "id": principal.principal_id,
                    "kind": principal.kind,
                    "display_name": principal.display_name,
                    "username": principal.username,
                    "instance_owner": principal.instance_owner,
                },
                "owner_enrollment_required": False,
            }
        )
        response.set_cookie(
            key=_instance_cookie_name(request, "dagger_identity"),
            value=token,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            path="/",
            max_age=8 * 60 * 60,
        )
        return response

    @app.post("/api/auth/accept-invitation")
    async def accept_human_invitation(payload: AcceptInvitationRequest, request: Request):
        try:
            result = await app.state.identity_store.accept_human_invitation(
                payload.invitation, payload.password
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=400, detail="Invitation is invalid, expired, or already used")
        token, principal = result
        response = JSONResponse(
            {
                "authenticated": True,
                "identity": {
                    "id": principal.principal_id,
                    "kind": principal.kind,
                    "display_name": principal.display_name,
                    "username": principal.username,
                    "instance_owner": principal.instance_owner,
                },
                "owner_enrollment_required": False,
            }
        )
        response.set_cookie(
            key=_instance_cookie_name(request, "dagger_identity"),
            value=token,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            path="/",
            max_age=8 * 60 * 60,
        )
        return response

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request):
        await app.state.identity_store.logout(request.cookies.get(_instance_cookie_name(request, "dagger_identity")))
        response = JSONResponse({"authenticated": False, "identity": None})
        response.delete_cookie(_instance_cookie_name(request, "dagger_identity"), path="/", samesite="strict")
        return response

    @app.post("/api/projects/{project_id}/agents", status_code=201)
    async def issue_project_agent(project_id: str, payload: AgentCredentialRequest, request: Request):
        principal = request.state.principal
        try:
            credential = await app.state.identity_store.issue_agent_credential(
                project_id, payload.role, payload.display_name, principal
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"credential": credential, "role": payload.role}

    @app.post("/api/projects/{project_id}/members/invitations", status_code=201)
    async def create_member_invitation(
        project_id: str, payload: MemberInvitationRequest, request: Request
    ):
        try:
            invitation = await app.state.identity_store.create_human_invitation(
                project_id, payload.username, payload.display_name, payload.role,
                request.state.principal,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"invitation": invitation, "expires_in_days": 7}

    @app.delete("/api/projects/{project_id}/members/{principal_id}")
    async def revoke_project_member(project_id: str, principal_id: str, request: Request):
        try:
            await app.state.identity_store.revoke_project_membership(
                project_id, principal_id, request.state.principal
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"project_id": project_id, "principal_id": principal_id, "revoked": True}

    @app.put("/api/projects/{project_id}/assurance-policy")
    async def update_project_assurance(
        project_id: str, payload: AssurancePolicyRequest, request: Request
    ):
        project = await app.state.db.projects.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Project not found")
        levels = ("IR-0", "IR-1", "IR-2", "IR-3", "IR-4", "IR-5")
        current_index = levels.index(project.required_reviewer_independence)
        requested_index = levels.index(payload.required_reviewer_independence)
        if requested_index < current_index and not await app.state.identity_store.authorize(
            request.state.principal, project_id, "assurance_reduction"
        ):
            raise HTTPException(
                status_code=403,
                detail="Only the Project Owner can reduce the assurance requirement",
            )
        try:
            updated = await app.state.db.projects.update_reviewer_assurance(
                project_id,
                payload.required_reviewer_independence,
                request.state.principal.principal_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "project_id": updated.project_id,
            "required_reviewer_independence": updated.required_reviewer_independence,
            "revision": updated.assurance_policy_revision,
            "updated_by": updated.assurance_policy_updated_by,
        }

    @app.post("/api/admin/projects/{project_id}/attach-owner")
    async def attach_owner_to_existing_project(project_id: str, request: Request):
        try:
            await app.state.identity_store.attach_existing_project_owner(
                project_id, request.state.principal
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"project_id": project_id, "role": "project_owner"}

    def launch(coro: Any, run_id: str | None = None) -> None:
        if run_id is not None and run_id in app.state.active_runs:
            coro.close()
            raise HTTPException(status_code=409, detail="Run is already executing")
        if run_id is not None:
            app.state.active_runs.add(run_id)
        task = asyncio.create_task(coro)
        app.state.jobs.add(task)

        def finished(job: asyncio.Task) -> None:
            app.state.jobs.discard(job)
            if run_id is not None:
                app.state.active_runs.discard(run_id)
            if not job.cancelled() and job.exception() is not None:
                logger.error("Graph execution failed: %s", job.exception())

        task.add_done_callback(finished)

    @app.get("/api/graph")
    async def graph(run_id: str | None = None):
        return await app.state.orchestrator.get_graph(run_id)

    @app.get("/api/containers")
    async def containers():
        return await app.state.db.list_containers()

    @app.get("/api/health")
    async def health():
        capabilities = await app.state.db.list_capabilities()
        scheduler = getattr(app.state.generator, "scheduler", None)
        return {
            "status": "ok",
            "scheduler_running": bool(scheduler and scheduler.running),
            "providers": sorted({item.provider for item in capabilities}),
            "healthy_providers": sorted({item.provider for item in capabilities if item.healthy}),
        }

    @app.get("/api/deployment/profile")
    async def deployment_profile_status():
        return {
            "profile": app.state.deployment_profile,
            "paid_consumption_authorized_by_default": False,
        }

    @app.get("/api/system/health-audit")
    async def system_health_audit(live: bool = False):
        from dagger.diagnostics import run_system_assessment

        report = await run_system_assessment(
            app.state.workspace_root,
            app.state.db,
            live_probes=live,
        )
        return report.model_dump(mode="json")

    @app.get("/api/capabilities")
    async def capabilities():
        return await app.state.db.list_capabilities()

    @app.post("/api/containers", status_code=201)
    async def create_container(container: AgentContainer):
        is_auditor = (
            "auditor" in container.container_id.lower()
            or "auditor" in (container.name or "").lower()
            or str(getattr(container, "role", "")).lower() == "auditor"
        )
        if is_auditor and not (
            {t.lower() for t in container.allowed_tools} <= {"read", "search"}
        ):
            raise HTTPException(
                status_code=403,
                detail="Auditor containers are restricted to read-only tools (read, search)",
            )
        return await app.state.db.upsert_container(container)

    @app.patch("/api/containers/{container_id}")
    async def update_container(container_id: str, req: ContainerUpdateRequest):
        if req.active is None and req.model is None:
            raise HTTPException(
                status_code=422,
                detail="At least one of 'active' or 'model' must be provided",
            )
        model_val: str | None = None
        if req.model is not None:
            model_val = req.model.strip()
            if not model_val:
                raise HTTPException(status_code=422, detail="model must not be blank")
        updated = await app.state.db.update_container(
            container_id,
            active=req.active,
            model=model_val,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Unknown container: {container_id}")
        return {"status": "ok", "container": updated.model_dump(mode="json")}

    @app.post("/api/containers/bulk-toggle")
    async def bulk_toggle_containers(req: BulkToggleContainersRequest):
        if req.provider is not None and not req.provider.strip():
            raise HTTPException(status_code=422, detail="provider must not be blank")
        updated = await app.state.db.bulk_toggle_containers(
            active=req.active,
            provider=req.provider,
            read_only=req.read_only,
        )
        return {
            "status": "ok",
            "updated_count": len(updated),
            "containers": [c.model_dump(mode="json") for c in updated],
        }

    @app.post("/api/generator/refresh")
    async def refresh_catalog():
        return await app.state.generator.refresh_catalog()

    async def _refresh_single_provider(pid: str) -> DiscoveryResult | None:
        refresh_fn = getattr(app.state.generator, "refresh_provider", None)
        if callable(refresh_fn):
            result = await refresh_fn(pid)
            return result if isinstance(result, DiscoveryResult) else None
        await app.state.generator.refresh_catalog()
        return None

    async def _build_provider_status(
        pid: str,
        *,
        capabilities: list[Any] | None = None,
        models_by_provider: dict[str, list[AvailableModel]] | None = None,
        discovery_override: DiscoveryResult | None = None,
    ) -> ProviderCredentialStatus:
        meta = SERVICE_PROVIDER_BY_ID[pid]
        caps = capabilities if capabilities is not None else await app.state.db.list_capabilities()
        if models_by_provider is not None:
            db_models = models_by_provider.get(pid, [])
        else:
            db_models = await app.state.db.list_provider_models(pid)

        last_map = getattr(app.state.generator, "last_discovery", None)
        last_disc: DiscoveryResult | None = (
            discovery_override
            if discovery_override is not None
            else (last_map.get(pid) if isinstance(last_map, dict) else None)
        )

        if discovery_override is not None:
            provider_models = list(discovery_override.models)
        else:
            provider_models = db_models if db_models else (list(last_disc.models) if last_disc is not None else [])

        available_models = [item for item in provider_models if item.available]
        supports_base_url = bool(meta["supports_base_url"])
        configured_url = get_base_url(pid) if supports_base_url else None
        if pid == "local":
            base_url = (
                configured_url
                or (last_disc.base_url if last_disc and last_disc.base_url else None)
                or meta.get("default_base_url")
            )
        elif pid == "api":
            base_url = configured_url
        else:
            base_url = None

        if last_disc is not None:
            discovery_status = last_disc.discovery_status
            discovery_error = last_disc.discovery_error
            last_discovered_at = last_disc.checked_at
        elif provider_models:
            last_discovered_at = max(m.last_checked for m in provider_models)
            if any(m.discovery_source == "fallback" for m in provider_models):
                discovery_status = "fallback"
            elif available_models:
                discovery_status = "ok"
            else:
                discovery_status = "unverified"
            discovery_error = None
        else:
            discovery_status = "unverified"
            discovery_error = None
            last_discovered_at = None

        kind = meta["kind"]
        executable_path: str | None = None
        if kind == "subscription_cli":
            binary = meta["binary"]
            found = resolve_cli_executable(binary)
            executable_path = found
            prov_caps = [
                item
                for item in caps
                if (getattr(item, "service_provider", None) or item.provider) == pid
            ]
            if not found:
                status = "missing_binary"
                detail = f"{binary} binary not found in PATH"
            elif last_disc is not None:
                status = last_disc.status
                detail = last_disc.detail
            elif pid == "copilot":
                if prov_caps and any(item.healthy for item in prov_caps):
                    status = "authenticated"
                    detail = f"Found at {found}"
                elif prov_caps and not any(item.healthy for item in prov_caps):
                    status = "unauthenticated"
                    detail = f"{binary} found at {found}, but not authenticated (run copilot login)"
                elif has_copilot_local_auth():
                    status = "authenticated"
                    detail = f"Found at {found}"
                else:
                    status = "unauthenticated"
                    detail = f"{binary} found at {found}, but not authenticated (run copilot login)"
            elif prov_caps and not any(item.healthy for item in prov_caps):
                status = "expired"
                detail = f"{binary} found at {found}, but health check failed"
            else:
                status = "authenticated"
                detail = f"Found at {found}"
        elif kind == "api_key":
            env_key = meta["env_key"]
            configured = bool(get_vault_credential(env_key))
            if last_disc is not None:
                if not configured and last_disc.status not in ("unauthenticated", "unconfigured"):
                    status = "unauthenticated"
                    detail = "No API key configured"
                else:
                    status = last_disc.status
                    detail = last_disc.detail
            elif configured:
                status = "configured"
                if pid == "api" and not base_url:
                    detail = "API key configured; set Base URL to discover available models"
                else:
                    detail = "Configured in local vault/env"
            else:
                status = "unauthenticated"
                detail = "No API key configured"
        else:
            if last_disc is not None:
                status = last_disc.status
                detail = last_disc.detail
            else:
                local_healthy = any(
                    (getattr(item, "service_provider", None) == "local" or item.cost_tier == "local_free")
                    and item.healthy
                    for item in caps
                ) or bool(available_models)
                status = "authenticated" if local_healthy else "unreachable"
                detail = (
                    f"Healthy local endpoint detected at {base_url}"
                    if local_healthy
                    else f"No local endpoint active at {base_url}"
                )

        return ProviderCredentialStatus(
            provider_id=pid,
            display_name=meta["display_name"],
            kind=kind,
            status=status,
            detail=detail,
            executable_path=executable_path,
            cli_version=last_disc.version if last_disc is not None else None,
            supports_login=bool(meta["supports_login"]),
            supports_api_key=bool(meta["supports_api_key"]),
            supports_base_url=supports_base_url,
            requires_api_key=bool(meta["requires_api_key"]),
            base_url=base_url,
            category=meta["category"],
            available_models=available_models,
            available_model_count=len(available_models),
            discovery_status=discovery_status,
            discovery_error=discovery_error,
            last_discovered_at=last_discovered_at,
        )

    @app.get("/api/providers/status")
    async def providers_status():
        capabilities = await app.state.db.list_capabilities()
        all_models = await app.state.db.list_provider_models()
        models_by_provider: dict[str, list[AvailableModel]] = {}
        for model in all_models:
            models_by_provider.setdefault(model.provider_id.strip().lower(), []).append(model)
        providers: list[dict[str, Any]] = []
        for meta in SERVICE_PROVIDER_METADATA:
            item = await _build_provider_status(
                meta["provider_id"],
                capabilities=capabilities,
                models_by_provider=models_by_provider,
            )
            providers.append(item.model_dump(mode="json"))
        return {"providers": providers}

    @app.get("/api/models")
    async def list_models(
        provider_id: str | None = None,
        available_only: bool = False,
        llm_only: bool = False,
    ):
        models = await app.state.db.list_provider_models(
            provider_id,
            available_only=available_only,
            llm_only=llm_only,
        )
        return {"models": [item.model_dump(mode="json") for item in models]}

    @app.get("/api/roles")
    async def roles():
        return {"roles": await app.state.db.list_role_assignments()}

    @app.put("/api/roles/{role}")
    async def assign_role(role: str, request: RoleRequest):
        normalized_role = role.strip().lower()
        if normalized_role in {"orchestrator", "project_manager", "technical_lead"}:
            cp = getattr(app.state, "dynamic_control_plane", None)
            if cp is not None:
                from dagger.dynamic import RolePolicy

                existing = await cp.db.get_role_policy(normalized_role)
                policy = existing if existing else RolePolicy(role=normalized_role)
                await cp.db.upsert_role_policy(policy)
            return {"role": normalized_role, "provider_id": request.provider_id, "model_id": request.model_id}
        try:
            return await app.state.db.set_role_assignment(role, request.provider_id, request.model_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/providers/{provider_id}/discover")
    @app.post("/api/providers/{provider_id}/refresh")
    async def refresh_provider(provider_id: str):
        pid = provider_id.strip().lower()
        if pid not in SERVICE_PROVIDER_BY_ID:
            raise HTTPException(status_code=400, detail=f"Unknown provider: {provider_id}")
        disc = await _refresh_single_provider(pid)
        status_obj = await _build_provider_status(pid, discovery_override=disc)
        return status_obj.model_dump(mode="json")

    async def _terminate_login_session(session: dict[str, Any] | None) -> None:
        if not session:
            return
        proc = session.get("proc")
        if proc is None or getattr(proc, "returncode", None) is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except (ProcessLookupError, asyncio.TimeoutError):
                pass

    async def _read_available_output(proc: Any, timeout: float = 2.0) -> str:
        """Read available stdout/stderr incrementally without killing a waiting process."""
        stdout_stream = getattr(proc, "stdout", None)
        stderr_stream = getattr(proc, "stderr", None)
        has_async_streams = any(
            asyncio.iscoroutinefunction(getattr(s, "read", None))
            for s in (stdout_stream, stderr_stream)
            if s is not None
        )
        if not has_async_streams:
            if hasattr(proc, "communicate"):
                try:
                    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                    return (
                        (stdout or b"").decode(errors="replace")
                        + "\n"
                        + (stderr or b"").decode(errors="replace")
                    ).strip()
                except asyncio.TimeoutError:
                    return ""
            return ""

        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        tasks: dict[asyncio.Task[bytes], tuple[Any, list[str]]] = {}
        for stream, target in ((stdout_stream, stdout_chunks), (stderr_stream, stderr_chunks)):
            if stream is not None:
                tasks[asyncio.create_task(stream.read(4096))] = (stream, target)

        try:
            while tasks:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                combined = "".join(stdout_chunks) + "\n" + "".join(stderr_chunks)
                url_seen = bool(re.search(r"https?://\S+", combined))
                wait_timeout = min(0.2, remaining) if url_seen else remaining
                done, _ = await asyncio.wait(
                    tasks.keys(),
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    if url_seen:
                        break
                    continue
                for task in done:
                    stream, target = tasks.pop(task)
                    try:
                        data = task.result()
                    except Exception:
                        continue
                    if data:
                        target.append(data.decode(errors="replace"))
                        tasks[asyncio.create_task(stream.read(4096))] = (stream, target)
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks.keys(), return_exceptions=True)

        stdout_text = "".join(stdout_chunks).strip()
        stderr_text = "".join(stderr_chunks).strip()
        return "\n".join(part for part in (stdout_text, stderr_text) if part)


    @app.post("/api/providers/{provider_id}/login")
    async def provider_login(provider_id: str):
        pid = provider_id.strip().lower()
        if pid == "agy":
            if not resolve_cli_executable(pid):
                raise HTTPException(status_code=400, detail=f"{pid} binary not found in PATH")
            refresh_fn = getattr(app.state.generator, "refresh_provider", None)
            if callable(refresh_fn):
                disc = await refresh_fn(pid)
            else:
                disc = await discover_provider_models(pid)
                await app.state.db.replace_provider_models(pid, disc.models)
            status_obj = await _build_provider_status(
                pid,
                discovery_override=disc if isinstance(disc, DiscoveryResult) else None,
            )
            avail_models = [item.model_dump(mode="json") for item in status_obj.available_models]
            if status_obj.status == "authenticated":
                return {
                    "provider_id": pid,
                    "status": "authenticated",
                    "requires_callback": False,
                    "message": (
                        f"{status_obj.display_name} is authenticated "
                        f"({status_obj.available_model_count} available models)."
                    ),
                    "auth_url": None,
                    "device_url": None,
                    "device_code": None,
                    "available_models": avail_models,
                    "provider_status": status_obj.model_dump(mode="json"),
                }
            guidance = (
                "Antigravity CLI (`agy`) does not provide a non-interactive login subcommand.\n"
                "Sign in through your local Antigravity IDE / CLI session so `agy models` succeeds, "
                'then click "Check Login Status" to verify authentication and discover available models.'
            )
            return {
                "provider_id": pid,
                "status": "manual_action_required",
                "requires_callback": False,
                "message": guidance,
                "auth_url": None,
                "device_url": None,
                "device_code": None,
                "available_models": avail_models,
                "provider_status": status_obj.model_dump(mode="json"),
            }

        login_cmds = {
            "claude": ["claude", "auth", "login"],
            "codex": ["codex", "login"],
            "copilot": ["copilot", "login"],
        }
        cmd = login_cmds.get(pid)
        if cmd is None:
            raise HTTPException(status_code=400, detail=f"Login not supported for provider: {provider_id}")
        if not shutil.which(cmd[0]):
            return {
                "provider_id": pid,
                "status": "missing_binary",
                "requires_callback": False,
                "message": f"{cmd[0]} binary not found in PATH",
                "auth_url": None,
                "device_url": None,
                "device_code": None,
            }
        login_sessions: dict[str, dict[str, Any]] = getattr(app.state, "login_sessions", {})
        app.state.login_sessions = login_sessions
        await _terminate_login_session(login_sessions.pop(pid, None))
        try:
            env = os.environ.copy()
            for key in CLI_PROBE_STRIPPED_ENV:
                env.pop(key, None)
            env["BROWSER"] = "echo"
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            output = await _read_available_output(proc, timeout=2.0)
        except OSError as exc:
            return {
                "provider_id": pid,
                "status": "error",
                "requires_callback": False,
                "message": str(exc),
                "auth_url": None,
                "device_url": None,
                "device_code": None,
            }
        url_match = re.search(r"https?://\S+", output)
        code_match = re.search(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b", output)
        auth_url = url_match.group(0).rstrip(".,)\"'<>]") if url_match else None
        device_code = code_match.group(0) if code_match else None
        if getattr(proc, "returncode", None) not in (None, 0) and auth_url is None and device_code is None:
            return {
                "provider_id": pid,
                "status": "error",
                "requires_callback": False,
                "message": output or f"{pid} login exited with code {proc.returncode}",
                "auth_url": None,
                "device_url": None,
                "device_code": None,
            }
        login_sessions[pid] = {
            "proc": proc,
            "auth_url": auth_url,
            "device_code": device_code,
            "output": output,
        }
        return {
            "provider_id": pid,
            "status": "awaiting_callback",
            "requires_callback": True,
            "message": output or f"Started {pid} login flow",
            "auth_url": auth_url,
            "device_url": auth_url,
            "device_code": device_code,
        }

    @app.post("/api/providers/{provider_id}/login/complete")
    async def provider_login_complete(provider_id: str, req: LoginCompleteRequest | None = None):
        pid = provider_id.strip().lower()
        meta = SERVICE_PROVIDER_BY_ID.get(pid)
        if meta is None or not meta["supports_login"]:
            raise HTTPException(status_code=400, detail=f"Login not supported for provider: {provider_id}")

        raw = (req.input if req is not None else "").strip()
        target_url: str | None = None
        if raw:
            lowered = raw.lower()
            if lowered.startswith("http://") or lowered.startswith("https://"):
                try:
                    parsed = urlsplit(raw)
                    port = parsed.port
                except ValueError:
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid callback URL: only http://localhost:<port> or http://127.0.0.1:<port> is allowed",
                    ) from None
                if (
                    parsed.scheme != "http"
                    or parsed.hostname not in {"localhost", "127.0.0.1"}
                    or parsed.username is not None
                    or parsed.password is not None
                    or port is None
                    or not (1 <= port <= 65535)
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid callback URL: only http://localhost:<port> or http://127.0.0.1:<port> is allowed",
                    )
                target_url = f"http://127.0.0.1:{port}{parsed.path or ''}"
                if parsed.query:
                    target_url = f"{target_url}?{parsed.query}"

        login_sessions: dict[str, dict[str, Any]] = getattr(app.state, "login_sessions", {})
        session = login_sessions.get(pid)

        if target_url is not None:
            registered_port: int | None = None
            if session is not None and session.get("auth_url"):
                try:
                    auth_parsed = urlsplit(str(session["auth_url"]))
                    redirect_uris = parse_qs(auth_parsed.query).get("redirect_uri", [])
                    if redirect_uris:
                        registered_port = urlsplit(redirect_uris[0]).port
                    if registered_port is None:
                        registered_port = auth_parsed.port
                except ValueError:
                    registered_port = None
            if registered_port is None or urlsplit(target_url).port != registered_port:
                raise HTTPException(
                    status_code=400,
                    detail="Callback port does not match active login session",
                )

        if session is not None and raw:
            proc = session["proc"]
            try:
                if target_url is not None:
                    try:
                        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                            await client.get(target_url)
                    except (httpx.HTTPError, OSError) as exc:
                        logger.warning("Localhost callback relay failed for %s: %s", pid, exc)
                else:
                    stdin = getattr(proc, "stdin", None)
                    if stdin is not None:
                        try:
                            stdin.write((raw + "\n").encode("utf-8"))
                            if hasattr(stdin, "drain"):
                                await stdin.drain()
                        except (BrokenPipeError, OSError) as exc:
                            logger.warning("Failed writing login code to %s stdin: %s", pid, exc)

                if getattr(proc, "returncode", None) is None and hasattr(proc, "wait"):
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        await _terminate_login_session(session)
            finally:
                await _terminate_login_session(session)
                login_sessions.pop(pid, None)

            await app.state.generator.refresh_catalog()
            status_obj = await _build_provider_status(pid)
            return status_obj.model_dump(mode="json")

        if session is not None:
            proc = session["proc"]
            if getattr(proc, "returncode", None) is not None:
                login_sessions.pop(pid, None)
            elif hasattr(proc, "wait"):
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.25)
                    login_sessions.pop(pid, None)
                except asyncio.TimeoutError:
                    pass

        disc = await _refresh_single_provider(pid)
        status_obj = await _build_provider_status(pid, discovery_override=disc)
        return status_obj.model_dump(mode="json")

    @app.post("/api/providers/credentials")
    async def save_credentials(req: CredentialsRequest):
        pid = req.provider.strip().lower()
        try:
            save_provider_credentials(pid, req.api_key, base_url=req.base_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        disc = await _refresh_single_provider(pid)
        caps = await app.state.db.list_capabilities()
        status_obj = await _build_provider_status(pid, capabilities=caps, discovery_override=disc)
        available_models = [item.model_dump(mode="json") for item in status_obj.available_models]
        return {
            "status": "saved",
            "provider": pid,
            "catalog_count": len(caps),
            "available_models": available_models,
            "available_model_count": len(available_models),
            "provider_status": status_obj.model_dump(mode="json"),
        }

    @app.get("/api/usage/summary")
    async def usage_summary():
        return await app.state.db.get_usage_summary()

    @app.get("/api/rolodex")
    async def rolodex():
        entries = await app.state.generator.get_rolodex()
        text = app.state.generator.generate_rolodex_text(entries)
        return {"entries": entries, "text": text}

    @app.get("/api/skills")
    async def list_skills():
        from .skills import discover_skills

        workspace_root = getattr(app.state, "workspace_root", Path.cwd())
        skills = discover_skills(workspace_root, getattr(app.state, "skill_roots", ()))
        counts_by_source: dict[str, int] = {}
        for skill in skills:
            counts_by_source[skill.source] = counts_by_source.get(skill.source, 0) + 1
        return {
            "skills": [s.to_summary().model_dump() for s in skills],
            "count": len(skills),
            "sources": counts_by_source,
        }

    @app.post("/api/containers/{container_id}/downshift")
    async def downshift_container(container_id: str, req: DownshiftRequest | None = None):
        body = req or DownshiftRequest()
        try:
            container = await app.state.generator.downshift_container(
                container_id,
                target_model=body.target_model,
                target_container_id=body.target_container_id,
            )
        except ValueError as exc:
            detail = str(exc)
            status_code = 404 if detail.lower().startswith("unknown container") else 400
            raise HTTPException(status_code=status_code, detail=detail) from None
        return {"status": "downshifted", "container": container}

    @app.get("/api/tasks")
    async def tasks():
        return await app.state.db.list_tasks()

    @app.get("/api/tasks/{task_id}/logs")
    async def task_logs(task_id: str, run_id: str | None = None, limit: int = 500):
        if not (1 <= limit <= 2000):
            raise HTTPException(status_code=422, detail="limit must be between 1 and 2000")
        task = await app.state.db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        effective_run_id = run_id if run_id is not None else task.run_id
        logs = await app.state.db.list_card_logs(task_id, run_id=run_id, limit=limit)
        return {
            "task_id": task_id,
            "run_id": effective_run_id,
            "logs": logs,
        }

    async def execute_read_only(
        prompt: str,
        *,
        provider_id: str | None = None,
        model: str | None = None,
        role: str = "intake",
        project_id: str = "default",
        selection_mode: Literal["AUTOMATIC", "PROVIDER_PREFERENCE", "MANUAL"] | None = None,
        allow_fallback: bool = False,
        permitted_tools: list[str] | None = None,
        structured_output_schema: dict[str, Any] | None = None,
        structured_output_mode: Literal["auto", "json_object"] = "auto",
        execution_metadata: dict[str, Any] | None = None,
        project_ai_unmetered: bool = False,
    ) -> tuple[str, str, str | None]:
        tools = ["read", "search"] if permitted_tools is None else permitted_tools
        if not set(tools).issubset({"read", "search"}):
            raise HTTPException(status_code=400, detail="Read-only execution tools are required")
        dynamic_cp_ref = getattr(app.state, "dynamic_control_plane", None)
        if selection_mode is not None and dynamic_cp_ref is None:
            raise HTTPException(status_code=503, detail="Dynamic provider assignment is unavailable")
        if selection_mode is not None and dynamic_cp_ref is not None:
            from dagger.dynamic.assignment_engine import NoQualifiedModelError
            from dagger.dynamic.models import AssignmentRequest

            try:
                decision = await dynamic_cp_ref.assign_role(
                    AssignmentRequest(
                        project_id=project_id,
                        run_id=str(uuid4()),
                        task_id=str(uuid4()),
                        role=role,
                        responsibility="Conversational project discovery and requirements elicitation.",
                        selection_mode=selection_mode,
                        preferred_provider=(
                            provider_id if selection_mode != "AUTOMATIC" else None
                        ),
                        requested_model=model if selection_mode == "MANUAL" else None,
                        allow_fallback=allow_fallback,
                        data_classification="internal",
                    )
                )
            except NoQualifiedModelError as exc:
                raise HTTPException(
                    status_code=503,
                    detail=redact_secrets(f"No eligible model for intake assignment: {exc}"),
                ) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            provider_id = decision.selected_provider
            model = decision.selected_model
            if execution_metadata is not None:
                execution_metadata.update(
                    {
                        "decision_id": decision.decision_id,
                        "role": decision.role,
                        "responsibility": decision.responsibility,
                        "selection_mode": decision.selection_mode,
                        "requested_provider": decision.requested_provider,
                        "requested_model": decision.requested_model,
                        "actual_provider": decision.selected_provider,
                        "actual_model": decision.selected_model,
                        "model_developer": decision.model_developer,
                        "model_version": decision.model_version,
                        "execution_config": decision.execution_config,
                        "resource_pool_id": decision.resource_pool_id,
                        "assignment_rationale": decision.assignment_rationale,
                        "fallback_candidates": decision.fallback_candidates,
                    }
                )
        containers = await app.state.db.list_containers()
        capabilities = await app.state.db.list_capabilities()
        provider_models = await app.state.db.list_provider_models()

        cli_providers = {"claude", "codex", "copilot", "agy"}
        api_providers = {"groq", "local", "api", "ollama", "lmstudio"}
        allowed_providers = cli_providers | api_providers

        def _first_available_model(sp_id: str) -> str | None:
            for pm in provider_models:
                if pm.provider_id.lower() == sp_id and pm.available and pm.is_llm:
                    return pm.model_id
            return None

        candidates: list[AgentContainer] = []
        if provider_id:
            req = provider_id.strip().lower()
            if req not in allowed_providers:
                raise HTTPException(status_code=400, detail=f"Unsupported LLM provider: {provider_id}")
            for item in containers:
                if (
                    item.active
                    and not _is_swarm_container(item)
                    and not _is_non_llm_container(item, capabilities)
                    and _infer_service_provider(item) == req
                ):
                    effective_model = model if model is not None else item.model
                    if req in api_providers and not effective_model:
                        effective_model = _first_available_model(req)
                    candidates.append(
                        item.model_copy(
                            update={
                                "allowed_tools": tools,
                                "model": effective_model,
                            }
                        )
                    )
            if not candidates:
                effective_model = model
                if req in api_providers and not effective_model:
                    effective_model = _first_available_model(req)
                if req == "groq":
                    synth = AgentContainer(
                        container_id="read-only-groq",
                        name="read-only-groq",
                        role=role,
                        provider="api",
                        cost_tier="metered_api",
                        base_url=get_base_url("groq") or "https://api.groq.com/openai/v1",
                        model=effective_model,
                        allowed_tools=tools,
                        active=True,
                    )
                elif req in {"local", "ollama", "lmstudio"}:
                    local_defaults = {
                        "local": "http://127.0.0.1:8080/v1",
                        "ollama": "http://127.0.0.1:11434/v1",
                        "lmstudio": "http://127.0.0.1:1234/v1",
                    }
                    synth = AgentContainer(
                        container_id="read-only-local",
                        name="read-only-local",
                        role=role,
                        provider=req,
                        cost_tier="local_free",
                        base_url=get_base_url(req) or local_defaults[req],
                        model=effective_model,
                        allowed_tools=tools,
                        active=True,
                    )
                elif req == "api":
                    synth = AgentContainer(
                        container_id="read-only-api",
                        name="read-only-api",
                        role=role,
                        provider="api",
                        cost_tier="metered_api",
                        base_url=get_base_url("api"),
                        model=effective_model,
                        allowed_tools=tools,
                        active=True,
                    )
                else:
                    synth = AgentContainer(
                        container_id=f"read-only-{req}",
                        name=f"read-only-{req}",
                        role=role,
                        provider=req,
                        cost_tier="flat_subscription",
                        model=effective_model,
                        allowed_tools=tools,
                        active=True,
                    )
                candidates.append(synth)
            else:
                candidates = candidates[:1]
        else:
            ranked = _select_pm_containers(containers, capabilities, provider_models)
            if model is None:
                ranked = ProjectManager.prefer_route(ranked, await app.state.db.resolve_role(role))
            for item in ranked:
                candidates.append(
                    item.model_copy(
                        update={
                            "allowed_tools": tools,
                            "model": model if model is not None else item.model,
                        }
                    )
                )

        if not candidates:
            raise HTTPException(status_code=503, detail="No healthy read-only LLM provider available")

        last_exc: Exception | None = None
        for container in candidates:
            if project_ai_unmetered and (
                provider_id is None or not _project_ai_unmetered_container(container, provider_id)
            ):
                last_exc = PermissionError("Project AI requires a subscription CLI or loopback local provider")
                continue
            if dynamic_cp_ref is not None:
                sp = _infer_service_provider(container)
                allowed, reason = await dynamic_cp_ref.governance.is_provider_authorized(
                    project_id, sp, container.cost_tier
                )
                if not allowed:
                    last_exc = PermissionError(f"Provider {sp} is not authorized: {reason}")
                    continue
            try:
                envelope = TaskEnvelope(
                    task_id=str(uuid4()),
                    run_id=str(uuid4()),
                    kanban_id=str(uuid4()),
                    project_id=project_id,
                    prompt=prompt,
                    container_id=container.container_id,
                    worktree_path=str(project_root),
                    dod=DefinitionOfDone(acceptance_criteria=[]),
                    structured_output_schema=structured_output_schema,
                    structured_output_mode=structured_output_mode,
                )
                if execution_metadata is None:
                    result = await app.state.orchestrator.registry.run(container, envelope)
                else:
                    execution_metadata["generation_method"] = "prompt_json"
                    result = await app.state.orchestrator.registry.run(
                        container, envelope, usage_context=execution_metadata
                    )
                text = result.output if hasattr(result, "output") else str(result)
                used_provider = provider_id.strip().lower() if provider_id else _infer_service_provider(container)
                return str(text), used_provider, container.model
            except Exception as exc:
                if execution_metadata is not None:
                    execution_metadata["error_category"] = (
                        "local_invocation"
                        if isinstance(exc, ProviderInvocationError)
                        else "provider_http_5xx"
                        if isinstance(exc, ProviderError)
                        and re.fullmatch(r"API provider returned HTTP 5\d\d", str(exc))
                        else "timeout"
                        if isinstance(exc, ProviderError)
                        and re.fullmatch(r"[a-z]+ timed out after [0-9.]+s", str(exc))
                        else "provider_failure"
                    )
                    execution_metadata["failure_detail"] = describe_failure(exc)
                    if isinstance(exc, ProviderInvocationError):
                        execution_metadata["local_invocation_detail"] = str(exc)
                last_exc = exc
        raise HTTPException(status_code=502, detail=redact_secrets(f"Read-only LLM execution failed: {last_exc}"))

    async def invoke_project_provider(
        *,
        prompt: str,
        provider_id: str,
        model: str,
        role: str,
        project_id: str,
        permitted_tools: list[str],
        response_schema: type[BaseModel],
        structured_output_mode: Literal["auto", "json_object"],
    ) -> ProjectAIProviderResult:
        metadata: dict[str, Any] = {}
        try:
            output, used_provider, used_model = await execute_read_only(
                prompt,
                provider_id=provider_id,
                model=model,
                role=role,
                project_id=project_id,
                permitted_tools=permitted_tools,
                structured_output_schema=response_schema.model_json_schema(),
                structured_output_mode=structured_output_mode,
                execution_metadata=metadata,
                project_ai_unmetered=True,
            )
        except HTTPException as exc:
            raise ProjectAIProviderError(
                metadata.get("generation_method", "unknown"),
                metadata.get("error_category", "provider_failure"),
                local_invocation_detail=metadata.get("local_invocation_detail"),
                failure_detail=metadata.get("failure_detail"),
            ) from exc
        if used_provider != provider_id or used_model != model:
            raise RuntimeError("Provider execution did not match the dynamic assignment")
        return ProjectAIProviderResult(
            text=output,
            generation_method=metadata.get("generation_method", "unknown"),
            finish_reason=metadata.get("finish_reason"),
        )

    async def execute_project_ai(**kwargs: Any) -> ProjectAIExecution:
        return await execute_project_ai_operation(
            dynamic_control_plane=getattr(app.state, "dynamic_control_plane", None),
            invoke_provider=invoke_project_provider,
            **kwargs,
        )

    async def execute_semantic_review(project_id: str, review_id: str) -> ProvisionalReviewExecution:
        return await execute_semantic_review_operation(
            dynamic_control_plane=getattr(app.state, "dynamic_control_plane", None),
            invoke_provider=invoke_project_provider,
            project_id=project_id,
            review_id=review_id,
        )

    async def execute_semantic_correction(
        project_id: str,
        review_id: str,
        *,
        request_id: str | None = None,
        resume_uncertain: bool = False,
    ):
        return await execute_semantic_correction_operation(
            dynamic_control_plane=getattr(app.state, "dynamic_control_plane", None),
            invoke_provider=invoke_project_provider,
            project_id=project_id,
            review_id=review_id,
            request_id=request_id,
            resume_uncertain=resume_uncertain,
        )

    app.state.execute_semantic_review = execute_semantic_review

    async def run_semantic_correction(project_id: str, review_id: str) -> None:
        try:
            await execute_semantic_correction(project_id, review_id)
            correction = await app.state.db.projects.get_semantic_correction_execution(
                project_id, review_id
            )
            if correction and correction.resulting_re_review_id:
                schedule_semantic_review(
                    project_id, correction.resulting_re_review_id
                )
        except Exception as exc:
            logger.warning(
                "Semantic correction %s failed: %s", review_id, type(exc).__name__
            )
        await app.state.bus.publish(
            {
                "type": "semantic_correction_updated",
                "project_id": project_id,
                "source_review_id": review_id,
            }
        )

    def schedule_semantic_correction(project_id: str, review_id: str) -> None:
        tasks = app.state.semantic_correction_tasks
        active = tasks.get(review_id)
        if active is not None and not active.done():
            return
        task = asyncio.create_task(run_semantic_correction(project_id, review_id))
        tasks[review_id] = task
        app.state.jobs.add(task)

    async def run_authoritative_review(project_id: str, review_id: str) -> None:
        try:
            await execute_authoritative_review(
                dynamic_control_plane=getattr(app.state, "dynamic_control_plane", None),
                invoke_provider=invoke_project_provider,
                project_id=project_id,
                review_id=review_id,
            )
        except Exception as exc:
            logger.warning("Semantic review %s failed: %s", review_id, type(exc).__name__)
        await app.state.bus.publish({
            "type": "semantic_review_updated", "project_id": project_id, "review_id": review_id,
        })

    def schedule_semantic_review(project_id: str, review_id: str) -> None:
        tasks = app.state.semantic_review_tasks
        if review_id in tasks and not tasks[review_id].done():
            return
        task = asyncio.create_task(run_authoritative_review(project_id, review_id))
        tasks[review_id] = task
        app.state.jobs.add(task)

        def finished(job: asyncio.Task) -> None:
            if tasks.get(review_id) is job:
                tasks.pop(review_id, None)
            app.state.jobs.discard(job)
            if not job.cancelled() and job.exception() is not None:
                logger.error("Semantic review notification failed: %s", type(job.exception()).__name__)

        task.add_done_callback(finished)

    def cancel_semantic_review_task(review_id: str) -> None:
        task = app.state.semantic_review_tasks.get(review_id)
        if task is not None:
            task.cancel()

    def _start_task_run(task: KanbanTask) -> KanbanTask:
        if task.run_id and task.run_id in app.state.active_runs:
            raise HTTPException(status_code=409, detail="Previous run is still executing")
        task.run_id = str(uuid4())
        return task

    def _merge_answered_questions(
        existing: list[QuestionAnswer],
        incoming: list[QuestionAnswer],
    ) -> list[QuestionAnswer]:
        merged = list(existing)
        index_by_q = {qa.question.strip(): idx for idx, qa in enumerate(merged)}
        for qa in incoming:
            key = qa.question.strip()
            if key in index_by_q:
                merged[index_by_q[key]] = qa
            else:
                index_by_q[key] = len(merged)
                merged.append(qa)
        return merged

    async def _run_backlog_review(task_id: str) -> None:
        try:
            async with app.state.backlog_semaphore:
                task = await app.state.db.get_task(task_id)
                if task is None or task.status != "Backlog":
                    return
                task.readiness = "reviewing"
                task.updated_at = datetime.now(timezone.utc)
                await app.state.db.upsert_task(task)
                await app.state.bus.publish({"type": "task_updated", "task_id": task_id})

                start_log = {
                    "event_type": "CARD_LOG",
                    "log_id": str(uuid4()),
                    "kanban_id": task.task_id,
                    "run_id": task.run_id or "backlog-review",
                    "node_id": "backlog_agent_node",
                    "provider": "backlog-agent",
                    "channel": "system",
                    "text": "Evaluating task Definition of Ready...",
                    "ts": datetime.now(timezone.utc).isoformat(),
                }
                await app.state.db.append_card_log(start_log)
                await app.state.bus.publish(start_log)

                agent = BacklogAgent(partial(execute_read_only, role="backlog"), project_root, max_retries=1)
                all_tasks = await app.state.db.list_tasks()
                try:
                    review = await agent.evaluate_task(task, existing_tasks=all_tasks)
                except Exception as exc:
                    review = BacklogReview(
                        readiness="error",
                        summary=f"Backlog evaluation error: {exc}",
                        reviewed_at=datetime.now(timezone.utc),
                        review_attempts=(task.backlog_review.review_attempts if task.backlog_review else 0) + 1,
                    )

                latest = await app.state.db.get_task(task_id)
                if latest is None or latest.status != "Backlog":
                    return

                prior_answered = (
                    list(latest.backlog_review.answered_questions)
                    if latest.backlog_review is not None
                    else []
                )
                if prior_answered:
                    review.answered_questions = _merge_answered_questions(
                        prior_answered, review.answered_questions
                    )

                if review.readiness == "needs_clarification" and review.questions:
                    async def _pm_triage_planner(prompt: str) -> str:
                        text, _, _ = await execute_read_only(prompt, role="planner")
                        return text

                    pm_triage = ProjectManager(planner=_pm_triage_planner, workspace=project_root)
                    triage_result = await pm_triage.triage_questions(
                        latest,
                        list(review.questions),
                        board_tasks=all_tasks,
                    )
                    if triage_result.resolved_answers:
                        review.answered_questions = _merge_answered_questions(
                            review.answered_questions,
                            triage_result.resolved_answers,
                        )
                        clarification_lines = ["PM Auto-Clarifications:"]
                        for qa in triage_result.resolved_answers:
                            ev = f" (evidence: {qa.evidence})" if qa.evidence else ""
                            clarification_lines.append(f"- Q: {qa.question}\n  A: {qa.answer}{ev}")
                        clarification_block = "\n".join(clarification_lines)
                        base_desc = (latest.description or "").rstrip()
                        latest.description = (
                            f"{base_desc}\n\n{clarification_block}" if base_desc else clarification_block
                        )
                        latest.backlog_review = review
                        latest.updated_at = datetime.now(timezone.utc)
                        await app.state.db.upsert_task(latest)

                        try:
                            rerun_review = await agent.evaluate_task(latest, existing_tasks=all_tasks)
                        except Exception as exc:
                            rerun_review = BacklogReview(
                                readiness="error",
                                summary=f"Backlog evaluation error: {exc}",
                                reviewed_at=datetime.now(timezone.utc),
                                review_attempts=review.review_attempts + 1,
                            )
                        rerun_review.answered_questions = _merge_answered_questions(
                            review.answered_questions,
                            rerun_review.answered_questions,
                        )
                        if rerun_review.readiness == "needs_clarification":
                            resolved_keys = {qa.question.strip() for qa in triage_result.resolved_answers}
                            merged_questions = list(triage_result.human_questions)
                            seen_q = {q.strip() for q in merged_questions}
                            for q in rerun_review.questions:
                                q_stripped = q.strip()
                                if q_stripped and q_stripped not in resolved_keys and q_stripped not in seen_q:
                                    merged_questions.append(q)
                                    seen_q.add(q_stripped)
                            rerun_review.questions = merged_questions
                        review = rerun_review
                    else:
                        review.questions = list(triage_result.human_questions)

                latest.backlog_review = review
                latest.readiness = review.readiness
                latest.updated_at = datetime.now(timezone.utc)

                done_log = {
                    "event_type": "CARD_LOG",
                    "log_id": str(uuid4()),
                    "kanban_id": latest.task_id,
                    "run_id": latest.run_id or "backlog-review",
                    "node_id": "backlog_agent_node",
                    "provider": "backlog-agent",
                    "channel": "system",
                    "text": f"Backlog review finished: {review.readiness}",
                    "ts": datetime.now(timezone.utc).isoformat(),
                }
                await app.state.db.append_card_log(done_log)
                await app.state.bus.publish(done_log)

                if review.readiness == "ready" and latest.auto_promote:
                    if hasattr(app.state.db, "projects"):
                        authorized, _ = await app.state.db.projects.is_task_development_authorized(
                            latest.task_id
                        )
                        if not authorized:
                            await app.state.db.upsert_task(latest)
                            await app.state.bus.publish({"type": "task_updated", "task_id": latest.task_id})
                            return
                    if latest.run_id and latest.run_id in app.state.active_runs:
                        return
                    latest.status = "Planning"
                    review.auto_promoted = True
                    latest = _start_task_run(latest)
                    await app.state.db.upsert_task(latest)
                    await app.state.bus.publish({"type": "task_updated", "task_id": latest.task_id})
                    launch(
                        app.state.orchestrator.start(
                            latest.run_id,
                            latest.description or latest.title,
                            kanban_id=latest.task_id,
                        ),
                        latest.run_id,
                    )
                    if latest.intake_thread_id and await app.state.db.get_intake_thread(latest.intake_thread_id):
                        await app.state.db.append_intake_message(
                            IntakeMessage(
                                thread_id=latest.intake_thread_id,
                                role="system",
                                content=f"Task '{latest.title}' passed Definition of Ready and was promoted to Planning.",
                                related_task_id=latest.task_id,
                            )
                        )
                        await app.state.bus.publish(
                            {"type": "intake_updated", "thread_id": latest.intake_thread_id}
                        )
                else:
                    await app.state.db.upsert_task(latest)
                    await app.state.bus.publish({"type": "task_updated", "task_id": latest.task_id})
                    if (
                        review.readiness == "needs_clarification"
                        and latest.intake_thread_id
                        and review.questions
                        and await app.state.db.get_intake_thread(latest.intake_thread_id)
                    ):
                        await app.state.db.append_intake_message(
                            IntakeMessage(
                                thread_id=latest.intake_thread_id,
                                role="assistant",
                                content=f"Clarification needed for '{latest.title}':",
                                open_questions=list(review.questions),
                                related_task_id=latest.task_id,
                            )
                        )
                        await app.state.bus.publish(
                            {"type": "intake_updated", "thread_id": latest.intake_thread_id}
                        )
        finally:
            app.state.active_backlog_reviews.discard(task_id)

    def _schedule_backlog_review(task_id: str) -> None:
        if task_id in app.state.active_backlog_reviews:
            return
        app.state.active_backlog_reviews.add(task_id)
        launch(_run_backlog_review(task_id))

    @app.post("/api/tasks", status_code=201)
    async def create_task(payload: dict[str, Any]):
        data = dict(payload)
        auto_start = data.pop("auto_start", False)
        auto_groom = data.pop("auto_groom", True)
        if not isinstance(auto_start, bool):
            raise HTTPException(status_code=422, detail="auto_start must be a boolean")
        if not isinstance(auto_groom, bool):
            raise HTTPException(status_code=422, detail="auto_groom must be a boolean")
        try:
            task = KanbanTask.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if task.status == "Done":
            raise HTTPException(status_code=409, detail="Tasks must be approved before completion")
        if task.run_id is not None:
            raise HTTPException(status_code=422, detail="Run id is assigned by the server")
        if await app.state.db.get_task(task.task_id):
            raise HTTPException(status_code=409, detail="Task already exists")
        if task.project_id:
            project = await app.state.db.projects.get_project(task.project_id)
            if project is None:
                raise HTTPException(status_code=404, detail="Project not found")
            task = task.model_copy(
                update={"development_authorized": project.development_authorized}
            )
        else:
            task = task.model_copy(update={"development_authorized": False})
        if auto_start or task.status in ("Planning", "Running"):
            if hasattr(app.state.db, "projects"):
                if task.work_item_type == "project_setup":
                    raise HTTPException(
                        status_code=403,
                        detail="Project Setup cards are non-executable by the Orchestrator",
                    )
                if task.project_id and not task.development_authorized:
                    raise HTTPException(
                        status_code=403,
                        detail="Development execution is not authorized for this task",
                    )
            task = _start_task_run(task)
            if auto_start and task.status == "Backlog":
                task.status = "Running"
        await app.state.db.upsert_task(task)
        await app.state.bus.publish({"type": "task_updated", "task_id": task.task_id})
        if task.status in ("Planning", "Running") and task.run_id:
            launch(
                app.state.orchestrator.start(
                    task.run_id, task.description or task.title, kanban_id=task.task_id
                ),
                task.run_id,
            )
        elif task.status == "Backlog" and auto_groom:
            _schedule_backlog_review(task.task_id)
        return task

    @app.patch("/api/tasks/{task_id}")
    async def update_task(task_id: str, changes: dict[str, Any]):
        task = await app.state.db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        if "task_id" in changes and changes["task_id"] != task_id:
            raise HTTPException(status_code=422, detail="Task id cannot be changed")
        if "run_id" in changes and changes["run_id"] != task.run_id:
            raise HTTPException(status_code=422, detail="Run id is assigned by the server")
        server_managed_fields = {
            "project_id",
            "work_item_id",
            "work_item_type",
            "ref_code",
            "parent_id",
            "sprint_id",
            "requirement_refs",
            "dependency_refs",
            "development_authorized",
            "pending_decision_count",
            "lifecycle_column",
        }
        if server_managed_fields & changes.keys():
            raise HTTPException(
                status_code=422,
                detail="Task lifecycle and project linkage fields are server-managed",
            )
        if changes.get("status") == "Done" and task.status != "Done":
            raise HTTPException(status_code=409, detail="Tasks must be approved before completion")
        previous_status = task.status
        previous_title = task.title
        previous_description = task.description
        try:
            task = KanbanTask.model_validate(
                {**task.model_dump(), **changes, "task_id": task_id,
                 "updated_at": datetime.now(timezone.utc)}
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        start = (
            (task.status == "Planning" and (previous_status != "Planning" or not task.run_id))
            or (task.status == "Running" and previous_status not in ("Planning", "Running"))
        )
        entering_execution = start or (
            task.status in ("Planning", "Running") and previous_status != task.status
        )
        if entering_execution and hasattr(app.state.db, "projects"):
            authorized, reason = await app.state.db.projects.is_task_development_authorized(task_id)
            if not authorized:
                raise HTTPException(
                    status_code=403,
                    detail=reason or "Development execution is not authorized for this task",
                )
        if start:
            task = _start_task_run(task)
        edited_in_backlog = (
            task.status == "Backlog"
            and (task.title != previous_title or task.description != previous_description)
        )
        if edited_in_backlog:
            task.readiness = "unreviewed"
        await app.state.db.upsert_task(task)
        await app.state.bus.publish({"type": "task_updated", "task_id": task_id})
        if start and task.run_id:
            launch(
                app.state.orchestrator.start(
                    task.run_id, task.description or task.title, kanban_id=task.task_id
                ),
                task.run_id,
            )
        elif edited_in_backlog:
            _schedule_backlog_review(task.task_id)
        return task

    @app.get("/api/intake/providers")
    async def list_intake_providers():
        containers = await app.state.db.list_containers()
        capabilities = await app.state.db.list_capabilities()
        provider_models = await app.state.db.list_provider_models()

        meta_by_id = {m["provider_id"].lower(): m for m in SERVICE_PROVIDER_METADATA}
        models_by_provider: dict[str, list[dict[str, Any]]] = {}
        for pm in provider_models:
            pid = pm.provider_id.lower()
            if pid == "tavily" or not pm.is_llm or not pm.available:
                continue
            models_by_provider.setdefault(pid, []).append(
                {
                    "model_id": pm.model_id,
                    "display_name": pm.display_name or pm.model_id,
                    "available": pm.available,
                    "is_llm": pm.is_llm,
                }
            )

        providers_map: dict[str, dict[str, Any]] = {}
        for item in containers:
            if _is_swarm_container(item) or _is_non_llm_container(item, capabilities):
                continue
            sp_id = _infer_service_provider(item)
            if sp_id == "tavily":
                continue
            meta = meta_by_id.get(sp_id)
            display_name = meta.get("display_name", sp_id) if meta else sp_id
            entry = providers_map.setdefault(
                sp_id,
                {
                    "provider_id": sp_id,
                    "display_name": display_name,
                    "status": "active" if item.active else "inactive",
                    "active": item.active,
                    "default_model": item.model,
                    "models": list(models_by_provider.get(sp_id, [])),
                },
            )
            if item.active:
                entry["active"] = True
                entry["status"] = "active"
            if item.model and not any(m["model_id"] == item.model for m in entry["models"]):
                entry["models"].append(
                    {
                        "model_id": item.model,
                        "display_name": item.model,
                        "available": True,
                        "is_llm": True,
                    }
                )
            if not entry["default_model"] and item.model:
                entry["default_model"] = item.model

        pm_ranked = _select_pm_containers(containers, capabilities, provider_models)
        pm_ranked = ProjectManager.prefer_route(pm_ranked, await app.state.db.resolve_role("intake"))
        default_provider_id = (
            _infer_service_provider(pm_ranked[0])
            if pm_ranked
            else next(iter(providers_map), None)
        )
        default_model = (
            pm_ranked[0].model
            if pm_ranked
            else (
                providers_map[default_provider_id]["default_model"]
                if default_provider_id in providers_map
                else None
            )
        )
        return {
            "providers": list(providers_map.values()),
            "default_provider_id": default_provider_id,
            "default_model": default_model,
        }

    @app.get("/api/intake/threads")
    async def list_intake_threads():
        threads = await app.state.db.list_intake_threads()
        if not threads:
            default_thread = await app.state.db.upsert_intake_thread(IntakeThread(title="Workspace Intake"))
            threads = [default_thread]
        return {"threads": threads}

    @app.post("/api/intake/threads", status_code=201)
    async def create_intake_thread(payload: dict[str, Any]):
        data = dict(payload or {})
        try:
            thread = IntakeThread.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await app.state.db.upsert_intake_thread(thread)
        return thread

    @app.get("/api/intake/threads/{thread_id}")
    async def get_intake_thread(thread_id: str):
        thread = await app.state.db.get_intake_thread(thread_id)
        if thread is None:
            raise HTTPException(status_code=404, detail="Intake thread not found")
        messages = await app.state.db.list_intake_messages(thread_id)
        return {"thread": thread, "messages": messages}

    @app.patch("/api/intake/threads/{thread_id}")
    async def update_intake_thread(thread_id: str, changes: dict[str, Any]):
        thread = await app.state.db.get_intake_thread(thread_id)
        if thread is None:
            raise HTTPException(status_code=404, detail="Intake thread not found")
        allowed = {
            k: v
            for k, v in changes.items()
            if k in {
                "title",
                "provider_id",
                "model",
                "selection_mode",
                "allow_fallback",
                "grill_mode",
            }
        }
        try:
            updated = IntakeThread.model_validate(
                {**thread.model_dump(), **allowed, "thread_id": thread_id, "updated_at": datetime.now(timezone.utc)}
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await app.state.db.upsert_intake_thread(updated)
        return updated

    @app.post("/api/intake/threads/{thread_id}/messages")
    async def post_intake_message(thread_id: str, payload: dict[str, Any]):
        thread = await app.state.db.get_intake_thread(thread_id)
        if thread is None:
            raise HTTPException(status_code=404, detail="Intake thread not found")
        content = str(payload.get("content") or "").strip()
        raw_attachments = payload.get("attachments")
        raw_question_answers = payload.get("question_answers")
        question_answers: list[QuestionAnswer] = []
        if raw_question_answers is not None:
            if not isinstance(raw_question_answers, list):
                raise HTTPException(status_code=422, detail="question_answers must be a list")
            try:
                question_answers = [
                    qa if isinstance(qa, QuestionAnswer) else QuestionAnswer.model_validate(qa)
                    for qa in raw_question_answers
                ]
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Invalid question_answers: {exc}") from exc

        if not content and not raw_attachments and not question_answers:
            raise HTTPException(
                status_code=422,
                detail="content, attachments, or question_answers must not be empty",
            )

        provider_id = payload.get("provider_id", thread.provider_id)
        model = payload.get("model", thread.model)
        selection_mode = payload.get("selection_mode", thread.selection_mode)
        allow_fallback = bool(payload.get("allow_fallback", thread.allow_fallback))
        grill_mode = bool(payload.get("grill_mode", thread.grill_mode))

        try:
            attachments = normalize_attachments(raw_attachments, project_root)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing_messages = await app.state.db.list_intake_messages(thread_id)
        by_message_id = {m.message_id: m for m in existing_messages}
        updated_source_map: dict[str, IntakeMessage] = {}
        for qa in question_answers:
            if not qa.source_message_id:
                continue
            source_msg = by_message_id.get(qa.source_message_id)
            if source_msg is None:
                continue
            q_norm = qa.question.strip()
            replaced = False
            for idx, existing_qa in enumerate(source_msg.question_answers):
                if existing_qa.question.strip() == q_norm:
                    source_msg.question_answers[idx] = qa
                    replaced = True
                    break
            if not replaced:
                source_msg.question_answers.append(qa)
            updated_source_map[source_msg.message_id] = source_msg

        updated_source_messages: list[IntakeMessage] = []
        for source_msg in updated_source_map.values():
            await app.state.db.update_intake_message(source_msg)
            updated_source_messages.append(source_msg)

        user_msg = IntakeMessage(
            thread_id=thread_id,
            role="user",
            content=content,
            provider_id=provider_id,
            model=model,
            selection_mode=selection_mode,
            allow_fallback=allow_fallback,
            attachments=attachments,
            question_answers=question_answers,
        )
        await app.state.db.append_intake_message(user_msg)

        updated_tasks_by_id: dict[str, KanbanTask] = {}
        forwarded_task_ids: set[str] = set()
        grouped_qas: dict[str, list[QuestionAnswer]] = {}
        for qa in question_answers:
            tid = (qa.related_task_id or "").strip()
            if tid:
                grouped_qas.setdefault(tid, []).append(qa)

        for tid, qa_list in grouped_qas.items():
            target = await app.state.db.get_task(tid)
            if target is not None and target.status == "Backlog":
                qa_block = "\n\n".join(
                    f"Q: {qa.question.strip()}\nA: {qa.answer.strip()}" for qa in qa_list
                )
                target.description = (
                    f"{target.description}\n\nClarifications:\n{qa_block}".strip()
                    if target.description
                    else f"Clarifications:\n{qa_block}"
                )
                if target.backlog_review is None:
                    target.backlog_review = BacklogReview()
                target.backlog_review.answered_questions = _merge_answered_questions(
                    target.backlog_review.answered_questions, qa_list
                )
                target.readiness = "unreviewed"
                target.updated_at = datetime.now(timezone.utc)
                await app.state.db.upsert_task(target)
                await app.state.bus.publish({"type": "task_updated", "task_id": target.task_id})
                _schedule_backlog_review(target.task_id)
                forwarded_task_ids.add(tid)
                updated_tasks_by_id[tid] = target

        history = await app.state.db.list_intake_messages(thread_id)
        board_tasks = await app.state.db.list_tasks()
        agent = IntakeAgent(execute_read_only, project_root)
        result = await agent.respond(
            history,
            board_tasks=board_tasks,
            grill_mode=grill_mode,
            provider_id=provider_id,
            model=model,
            selection_mode=selection_mode,
            allow_fallback=allow_fallback,
            attachments=attachments,
            question_answers=question_answers,
        )

        for clar in result.clarifications:
            tid = clar.get("task_id")
            summary = clar.get("answer_summary")
            if not tid or not summary or tid in forwarded_task_ids:
                continue
            target = await app.state.db.get_task(tid)
            if target is not None and target.status == "Backlog":
                target.description = (
                    f"{target.description}\n\nClarification:\n{summary}".strip()
                    if target.description
                    else f"Clarification:\n{summary}"
                )
                target.readiness = "unreviewed"
                target.updated_at = datetime.now(timezone.utc)
                await app.state.db.upsert_task(target)
                await app.state.bus.publish({"type": "task_updated", "task_id": target.task_id})
                _schedule_backlog_review(target.task_id)
                updated_tasks_by_id[tid] = target

        assistant_msg = IntakeMessage(
            thread_id=thread_id,
            role="assistant",
            content=result.reply,
            provider_id=result.provider_id or provider_id,
            model=result.model or model,
            selection_mode=selection_mode,
            allow_fallback=allow_fallback,
            assignment_provenance=result.assignment_provenance,
            proposed_tasks=result.proposed_tasks,
            open_questions=result.open_questions,
            readiness_score=result.readiness_score,
        )
        await app.state.db.append_intake_message(assistant_msg)

        thread.provider_id = provider_id
        thread.model = model
        thread.selection_mode = selection_mode
        thread.allow_fallback = allow_fallback
        thread.grill_mode = grill_mode
        thread.updated_at = datetime.now(timezone.utc)
        await app.state.db.upsert_intake_thread(thread)
        await app.state.bus.publish({"type": "intake_updated", "thread_id": thread_id})

        return {
            "thread": thread,
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "updated_tasks": list(updated_tasks_by_id.values()),
            "updated_source_messages": updated_source_messages,
        }

    @app.post("/api/intake/threads/{thread_id}/commit-tasks")
    async def commit_intake_tasks(thread_id: str, payload: dict[str, Any]):
        thread = await app.state.db.get_intake_thread(thread_id)
        if thread is None:
            raise HTTPException(status_code=404, detail="Intake thread not found")
        message_id = str(payload.get("message_id") or "").strip()
        if not message_id:
            raise HTTPException(status_code=422, detail="message_id is required")
        messages = await app.state.db.list_intake_messages(thread_id)
        target_msg = next((m for m in messages if m.message_id == message_id), None)
        if target_msg is None:
            raise HTTPException(status_code=404, detail="Intake message not found")

        raw_proposal_ids = payload.get("proposal_ids")
        proposal_ids = set(raw_proposal_ids) if raw_proposal_ids is not None else None
        overrides = payload.get("overrides") or {}
        auto_promote = bool(payload.get("auto_promote", True))

        created_tasks: list[KanbanTask] = []
        updated_proposals: list[ProposedTask] = []
        for prop in target_msg.proposed_tasks:
            if proposal_ids is not None and prop.proposal_id not in proposal_ids:
                updated_proposals.append(prop)
                continue
            if prop.added_task_id:
                existing = await app.state.db.get_task(prop.added_task_id)
                if existing is not None:
                    created_tasks.append(existing)
                    updated_proposals.append(prop)
                    continue
            ov = overrides.get(prop.proposal_id) or {}
            title = str(ov.get("title") or prop.title).strip()
            description = str(ov.get("description") if "description" in ov else prop.description).strip()
            ac = ov.get("acceptance_criteria", prop.acceptance_criteria)
            if isinstance(ac, list) and ac:
                ac_block = "\n".join(f"- {c}" for c in ac if str(c).strip())
                if ac_block and "Acceptance Criteria:" not in description:
                    description = f"{description}\n\nAcceptance Criteria:\n{ac_block}".strip()
            new_task = KanbanTask(
                title=title,
                description=description,
                status="Backlog",
                auto_promote=auto_promote,
                intake_thread_id=thread_id,
            )
            await app.state.db.upsert_task(new_task)
            await app.state.bus.publish({"type": "task_updated", "task_id": new_task.task_id})
            _schedule_backlog_review(new_task.task_id)
            created_tasks.append(new_task)
            updated_proposals.append(prop.model_copy(update={"added_task_id": new_task.task_id}))

        target_msg = target_msg.model_copy(update={"proposed_tasks": updated_proposals})
        await app.state.db.update_intake_message(target_msg)
        await app.state.bus.publish({"type": "intake_updated", "thread_id": thread_id})
        return {"tasks": created_tasks, "message": target_msg}

    @app.post("/api/tasks/{task_id}/groom")
    async def groom_task(task_id: str):
        task = await app.state.db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        if task.status != "Backlog":
            raise HTTPException(status_code=409, detail="Only Backlog tasks can be groomed")
        if task_id in app.state.active_backlog_reviews:
            raise HTTPException(status_code=409, detail="Backlog review already in progress")
        _schedule_backlog_review(task_id)
        return task

    @app.post("/api/tasks/{task_id}/clarify")
    async def clarify_task(task_id: str, request: TaskClarifyRequest):
        task = await app.state.db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        has_questions = bool(task.backlog_review and task.backlog_review.questions)
        if task.status in ("Planning", "Running", "DoD Audit", "Done"):
            raise HTTPException(status_code=409, detail="Only Backlog tasks can be clarified")
        if task.status in ("Failed", "Review") and not has_questions:
            raise HTTPException(status_code=409, detail="Only Backlog tasks can be clarified")
        if task.status in ("Failed", "Review") and has_questions:
            task.status = "Backlog"

        answer = (request.answer or "").strip()
        note = (request.note or "").strip()
        now = datetime.now(timezone.utc)
        qas = [
            qa.model_copy(update={"answered_at": qa.answered_at or now})
            for qa in request.question_answers
            if qa.question.strip() and qa.answer.strip()
        ]
        if not answer and not note and not qas:
            raise HTTPException(
                status_code=422,
                detail="answer, note, or question_answers must not be empty",
            )

        parts: list[str] = []
        if qas:
            parts.append(
                "\n\n".join(f"Q: {qa.question.strip()}\nA: {qa.answer.strip()}" for qa in qas)
            )
        if answer:
            parts.append(answer)
        if note:
            parts.append(f"Note: {note}" if (qas or answer) else note)
        clarification_block = "\n\n".join(parts)

        task.description = (
            f"{task.description}\n\nClarifications:\n{clarification_block}".strip()
            if task.description
            else f"Clarifications:\n{clarification_block}"
        )
        if task.backlog_review is None:
            task.backlog_review = BacklogReview()
        if qas:
            task.backlog_review.answered_questions = _merge_answered_questions(
                task.backlog_review.answered_questions, qas
            )
        task.readiness = "unreviewed"
        task.updated_at = datetime.now(timezone.utc)
        await app.state.db.upsert_task(task)
        await app.state.bus.publish({"type": "task_updated", "task_id": task.task_id})
        _schedule_backlog_review(task.task_id)
        return task

    @app.post("/api/run", status_code=202)
    async def run(request: RunRequest):
        if not request.goal.strip():
            raise HTTPException(status_code=422, detail="Goal must not be empty")
        run_id = request.run_id or str(uuid4())
        existing_tasks = await app.state.db.list_tasks()
        if run_id in app.state.active_runs or any(item.run_id == run_id for item in existing_tasks):
            raise HTTPException(status_code=409, detail="Run id is already in use")
        normalized_goal = request.goal.strip()
        if any(item.status == "Running" and item.title.strip() == normalized_goal for item in existing_tasks):
            raise HTTPException(status_code=409, detail="An active run for this goal is already in progress")
        task = KanbanTask(title=request.goal, description=request.goal, status="Running", run_id=run_id)
        await app.state.db.upsert_task(task)
        launch(app.state.orchestrator.start(run_id, request.goal, kanban_id=task.task_id), run_id)
        return {"run_id": run_id}

    @app.get("/api/runs/{run_id}")
    async def run_state(run_id: str):
        return await app.state.orchestrator.get_state(run_id)

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str):
        return await app.state.db.list_events(run_id=run_id)

    @app.post("/api/runs/{run_id}/review", status_code=202)
    async def review(run_id: str, request: ReviewRequest):
        launch(app.state.orchestrator.resume(run_id, request.decision), run_id)
        return {"run_id": run_id}

    @app.post("/api/tasks/{task_id}/approve", status_code=202)
    async def approve_task(task_id: str):
        task = await app.state.db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        if not task.run_id:
            raise HTTPException(status_code=409, detail="Task has no run to approve")
        state = await app.state.orchestrator.get_state(task.run_id)
        if "human_review_gate" not in state.get("next", []):
            raise HTTPException(status_code=409, detail="Run is not awaiting review")
        launch(app.state.orchestrator.resume(task.run_id, True), task.run_id)
        return {"run_id": task.run_id}

    @app.post("/api/runs/{run_id}/recover", status_code=200)
    async def recover_run_endpoint(run_id: str):
        if not hasattr(app.state.orchestrator, "recover_run"):
            raise HTTPException(status_code=501, detail="Run recovery not available")
        result = await app.state.orchestrator.recover_run(run_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return result

    @app.websocket("/ws")
    async def websocket_graph(websocket: WebSocket):
        if (
            not _verify_api_token(websocket, getattr(app.state, "api_auth_token", None))
            or not _trusted_websocket_origin(websocket)
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = await app.state.bus.subscribe()
        try:
            await websocket.send_json(redact_secrets(await app.state.orchestrator.get_graph()))
            while True:
                receive = asyncio.create_task(websocket.receive())
                update = asyncio.create_task(queue.get())
                try:
                    done, _ = await asyncio.wait(
                        (receive, update), return_when=asyncio.FIRST_COMPLETED
                    )
                    if receive in done and receive.result()["type"] == "websocket.disconnect":
                        break
                    if update in done:
                        await websocket.send_json(redact_secrets(await app.state.orchestrator.get_graph()))
                finally:
                    for pending in (receive, update):
                        if not pending.done():
                            pending.cancel()
                    await asyncio.gather(receive, update, return_exceptions=True)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            with anyio.CancelScope(shield=True):
                await app.state.bus.unsubscribe(queue)

    @app.websocket("/ws/graph")
    async def websocket_events(websocket: WebSocket):
        if (
            not _verify_api_token(websocket, getattr(app.state, "api_auth_token", None))
            or not _trusted_websocket_origin(websocket)
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = await app.state.bus.subscribe()
        try:
            while True:
                receive = asyncio.create_task(websocket.receive())
                update = asyncio.create_task(queue.get())
                try:
                    done, _ = await asyncio.wait(
                        (receive, update), return_when=asyncio.FIRST_COMPLETED
                    )
                    if receive in done and receive.result()["type"] == "websocket.disconnect":
                        break
                    if update in done:
                        event = update.result()
                        if ("event_type" in event and "run_id" in event) or event.get("type") in {
                            "task_updated",
                            "container_updated",
                            "intake_updated",
                            "file_changed",
                        }:
                            await websocket.send_json(redact_secrets(event))
                finally:
                    for pending in (receive, update):
                        if not pending.done():
                            pending.cancel()
                    await asyncio.gather(receive, update, return_exceptions=True)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            with anyio.CancelScope(shield=True):
                await app.state.bus.unsubscribe(queue)

    @app.get("/api/project")
    async def project_info():
        return {
            "project": str(getattr(app.state, "workspace_root", project_root)),
            "state_dir": str(getattr(app.state, "data_path", data_path)),
        }

    registry_module = Path(__file__).resolve().parents[2] / "frontend/src/components/RegistryView.tsx"

    @app.get("/registry", response_class=HTMLResponse)
    async def registry_page():
        return """<!doctype html><html lang="en"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <title>Model registry · DAGGER</title>
            <script type="module" src="/registry.js"></script>
            <dagger-registry></dagger-registry></html>"""

    @app.get("/registry.js", include_in_schema=False)
    async def registry_script():
        return FileResponse(registry_module, media_type="text/javascript")

    _register_dynamic_routes(app)

    app.include_router(
        create_project_router(
            lambda: app.state.db,
            lambda: getattr(app.state, "dynamic_control_plane", None),
            lambda ev: app.state.bus.publish(ev),
            execute_project_ai,
            schedule_semantic_review,
            cancel_semantic_review_task,
            execute_semantic_correction,
        )
    )

    # Serve the built UI from the same origin, so `dagger` needs no separate frontend server.
    # Mounted last: the API and WebSocket routes above take precedence.
    dist = paths.frontend_dist_dir()
    if (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=dist, html=True), name="ui")

    return app


class WorkspaceRequest(BaseModel):
    path: str = Field(min_length=1)


def create_standalone_app(project: str | Path | None = None, *, generator_factory=AgentGenerator) -> FastAPI:
    """Route each HTTP request or entire WebSocket to one long-lived board."""
    store = WorkspaceStore()

    @asynccontextmanager
    async def lifespan(service: FastAPI):
        if project is not None or not store.read().active_id:
            store.add(project or paths.resolve_project(), activate=True)
        async with AsyncExitStack() as stack:
            service.state.stack = stack
            service.state.runtimes = {}
            service.state.lock = asyncio.Lock()
            yield

    service = FastAPI(title="DAGGER workspaces", lifespan=lifespan)
    service.state.api_auth_token = secrets.token_urlsafe(32)
    _install_exception_handlers(service)

    @service.middleware("http")
    async def _standalone_security_middleware(request: Request, call_next):
        host_header = request.headers.get("host", "")
        if host_header and not _is_loopback_host(host_header):
            return JSONResponse(status_code=403, content={"detail": "Forbidden: non-loopback Host header"})
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Forbidden: cross-site request blocked"})
            origin = request.headers.get("origin", "").strip()
            if origin and not _same_origin_url(request, origin):
                return JSONResponse(status_code=403, content={"detail": "Forbidden: cross-origin request blocked"})
            referer = request.headers.get("referer", "").strip()
            if referer and not _same_origin_url(request, referer):
                return JSONResponse(status_code=403, content={"detail": "Forbidden: cross-origin referer blocked"})
            expected_token = getattr(service.state, "api_auth_token", None)
            if not _verify_api_token(request, expected_token):
                return JSONResponse(status_code=401, content={"detail": "Unauthorized: missing or invalid API token"})
        if request.url.path.startswith("/api/") and request.url.path != "/api/auth/session":
            expected_token = getattr(service.state, "api_auth_token", None)
            if not _verify_api_token(request, expected_token):
                return JSONResponse(status_code=401, content={"detail": "Unauthorized: missing or invalid API token"})
        return await call_next(request)

    @service.get("/api/auth/session")
    async def standalone_auth_session(request: Request):
        expected_token = getattr(service.state, "api_auth_token", None)
        if not _verify_api_token(request, expected_token) and not _is_trusted_browser_bootstrap(request):
            raise HTTPException(status_code=401, detail="Unauthorized: session bootstrap requires a same-origin browser fetch")
        response = JSONResponse({"authenticated": True})
        if expected_token:
            response.set_cookie(
                key=_instance_cookie_name(request, "dagger_session"),
                value=expected_token,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return response

    async def runtime(workspace: Workspace) -> FastAPI:
        async with service.state.lock:
            runtimes = service.state.runtimes
            if workspace.id not in runtimes:
                data = workspace.state_dir
                child = create_app(
                    data / "dagger.sqlite3", project=workspace.path, container_dir=data / "containers",
                    generator_factory=generator_factory, include_bundled_containers=True,
                    auto_local_owner=True,
                )
                child.state.api_auth_token = service.state.api_auth_token
                await service.state.stack.enter_async_context(child.router.lifespan_context(child))
                runtimes[workspace.id] = child
            return runtimes[workspace.id]

    @service.get("/api/workspaces")
    async def list_workspaces():
        return store.read()

    @service.post("/api/workspaces", status_code=201)
    async def add_workspace(request: WorkspaceRequest):
        try:
            candidate = Path(request.path).expanduser().resolve()
            forbidden_exact = {Path("/"), Path.home().resolve()}
            forbidden_roots = {Path("/etc"), Path("/root"), Path.home().resolve() / ".ssh"}
            if (
                not candidate.is_dir()
                or candidate in forbidden_exact
                or candidate in forbidden_roots
                or any(candidate.is_relative_to(root) for root in forbidden_roots)
                or ".dagger" in candidate.parts
                or candidate.name == "credentials.env"
            ):
                raise HTTPException(status_code=422, detail="Workspace path is not an allowed directory")
            return store.add(request.path)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @service.post("/api/workspaces/{key}/switch")
    async def switch_workspace(key: str):
        try:
            workspace = store.read().get(key)
            workspace.validate_root()
            await runtime(workspace)
            return store.switch(key)
        except KeyError as exc:
            raise HTTPException(404, "Unknown workspace") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    async def dispatch(scope: Scope, receive: Receive, send: Send):
        connection = HTTPConnection(scope)
        key = connection.headers.get("x-dagger-workspace", connection.query_params.get("workspace"))
        # The built UI uses root-relative API URLs. Pin same-origin requests to
        # the tab's board even if another tab switches the service default.
        if key is None and "referer" in connection.headers:
            page = urlsplit(connection.headers["referer"])
            if page.netloc == connection.headers.get("host") and page.scheme == scope["scheme"]:
                key = parse_qs(page.query).get("workspace", [None])[0]
        try:
            workspace = store.read().get(key)
            workspace.validate_root()
        except (KeyError, ValueError):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await JSONResponse({"detail": "Workspace unavailable"}, 404)(scope, receive, send)
            return
        if (scope["type"] == "http" and scope["path"] == "/" and key is None
                and scope["method"] == "GET" and (paths.frontend_dist_dir() / "index.html").is_file()):
            from fastapi.responses import RedirectResponse

            await RedirectResponse(f"/?workspace={workspace.id}")(scope, receive, send)
            return
        child = await runtime(workspace)
        await child(scope, receive, send)

    service.mount("/", dispatch)
    return service


def _register_dynamic_routes(app: FastAPI) -> None:
    """Register Phase 3-9 /api/dynamic/* control plane routes."""
    from datetime import datetime, timezone
    from pydantic import ValidationError
    from dagger.dynamic import (
        CAPABILITY_DIMENSIONS,
        AssignmentDecision,
        AssignmentRequest,
        AuthoritativeLease,
        DynamicControlPlane,
        ModelCapabilityProfile,
        NoQualifiedModelError,
        ProjectProviderPolicy,
        RolePolicy,
        SpendingLimitConfig,
    )

    async def _list_active_leases(cp: DynamicControlPlane) -> list[dict[str, Any]]:
        now_iso = datetime.now(timezone.utc).isoformat()
        rows = await cp.db._read(
            "SELECT data FROM authoritative_leases WHERE expires_at > ? ORDER BY acquired_at DESC",
            (now_iso,),
        )
        return [AuthoritativeLease.model_validate_json(r[0]).model_dump(mode="json") for r in rows]

    if not hasattr(app.state, "dynamic_control_plane"):
        app.state.dynamic_control_plane = None
    if not hasattr(app.state, "_dynamic_initialized"):
        app.state._dynamic_initialized = False

    async def _ensure_cp() -> DynamicControlPlane:
        db: DatabaseManager = app.state.db
        if app.state.dynamic_control_plane is None:
            app.state.dynamic_control_plane = DynamicControlPlane(db)
        if not app.state._dynamic_initialized:
            await app.state.dynamic_control_plane.initialize()
            app.state._dynamic_initialized = True
        return app.state.dynamic_control_plane

    @app.get("/api/dynamic/providers")
    async def dynamic_list_providers():
        cp = await _ensure_cp()
        providers = await cp.db.list_dynamic_providers()
        last_dt = max((p.updated_at for p in providers), default=None)
        return {
            "providers": [p.model_dump(mode="json") for p in providers],
            "last_discovered_at": last_dt.isoformat() if last_dt else None,
        }

    @app.post("/api/dynamic/providers/discover")
    async def dynamic_discover_providers():
        cp = await _ensure_cp()
        providers = await cp.discover_providers()
        return {
            "providers": [p.model_dump(mode="json") for p in providers],
            "discovered_count": len(providers),
        }

    @app.get("/api/dynamic/capabilities")
    async def dynamic_list_capabilities():
        cp = await _ensure_cp()
        profiles = await cp.capabilities.list_profiles()
        return {
            "dimensions": list(CAPABILITY_DIMENSIONS),
            "profiles": [p.model_dump(mode="json") for p in profiles],
        }

    @app.put("/api/dynamic/capabilities/{profile_key:path}")
    @app.patch("/api/dynamic/capabilities/{profile_key:path}")
    async def dynamic_update_capability(profile_key: str, payload: dict[str, Any]):
        cp = await _ensure_cp()
        existing = await cp.db.get_capability_profile(profile_key)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Profile not found: {profile_key}")
        merged = existing.model_dump()
        merged.update(payload)
        merged["profile_key"] = profile_key
        updated = await cp.capabilities.upsert_profile(ModelCapabilityProfile.model_validate(merged))
        return {"profile": updated.model_dump(mode="json")}

    @app.get("/api/dynamic/resources")
    async def dynamic_get_resources(project_id: str | None = None):
        cp = await _ensure_cp()
        overview = await cp.resources.get_resource_overview(project_id=project_id)
        return overview.model_dump(mode="json")

    @app.put("/api/dynamic/resources/limits")
    async def dynamic_update_spending_limit(payload: dict[str, Any]):
        cp = await _ensure_cp()
        limit = await cp.db.upsert_spending_limit(SpendingLimitConfig.model_validate(payload))
        return {"limit": limit.model_dump(mode="json")}

    @app.get("/api/dynamic/assignments")
    async def dynamic_list_assignments(
        project_id: str | None = None, run_id: str | None = None, limit: int = 50
    ):
        cp = await _ensure_cp()
        if run_id is not None:
            decisions = (await cp.db.list_assignment_decisions(run_id))[:limit]
        else:
            rows = await cp.db._read(
                "SELECT data FROM assignment_decisions ORDER BY decided_at DESC LIMIT ?",
                (limit,),
            )
            decisions = [AssignmentDecision.model_validate_json(r[0]) for r in rows]
        leases = await _list_active_leases(cp)
        policies = await cp.db.list_role_policies()
        proj_policy = await cp.db.get_project_provider_policy(project_id) if project_id else None
        return {
            "decisions": [d.model_dump(mode="json") for d in decisions],
            "active_leases": leases,
            "policies": [p.model_dump(mode="json") for p in policies],
            "project_policy": proj_policy.model_dump(mode="json") if proj_policy else None,
        }

    @app.post("/api/dynamic/assignments/evaluate")
    async def dynamic_evaluate_assignment(payload: dict[str, Any]):
        cp = await _ensure_cp()
        try:
            req = AssignmentRequest.model_validate(payload)
            decision = await cp.assign_role(req)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except NoQualifiedModelError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"decision": decision.model_dump(mode="json")}

    @app.post("/api/dynamic/assignments/reassign")
    async def dynamic_manual_reassign(payload: dict[str, Any]):
        cp = await _ensure_cp()
        task_id = payload.get("task_id")
        role = payload.get("role")
        if not task_id or not role:
            raise HTTPException(status_code=422, detail="task_id and role are required")
        target_provider_id = payload.get("target_provider_id") or payload.get("target_provider")
        target_model_id = payload.get("target_model_id") or payload.get("target_model")
        project_id = str(payload.get("project_id", "default"))
        run_id = str(payload.get("run_id", "manual"))
        if not target_provider_id or not target_model_id:
            try:
                req = AssignmentRequest(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=str(task_id),
                    role=str(role),
                    responsibility=str(payload.get("responsibility") or ""),
                )
                decision = await cp.assign_role(req)
            except NoQualifiedModelError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {"decision": decision.model_dump(mode="json"), "failover": None}

        from dagger.dynamic.resource_manager import ResourceConstraintError

        try:
            decision, failover = await cp.manual_reassign(
                task_id=str(task_id),
                role=str(role),
                target_provider_id=str(target_provider_id),
                target_model_id=str(target_model_id),
                project_id=project_id,
                run_id=run_id,
                reason=str(payload.get("reason", "Manual operator reassignment")),
                operator=str(payload.get("operator", "user")),
                responsibility=str(payload.get("responsibility") or ""),
            )
        except ResourceConstraintError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return {
            "decision": decision.model_dump(mode="json"),
            "failover": failover.model_dump(mode="json") if failover else None,
        }

    @app.get("/api/dynamic/policies")
    async def dynamic_get_policies(project_id: str | None = None):
        cp = await _ensure_cp()
        role_policies = await cp.db.list_role_policies()
        proj_policy = await cp.db.get_project_provider_policy(project_id) if project_id else None
        return {
            "role_policies": [p.model_dump(mode="json") for p in role_policies],
            "project_policy": proj_policy.model_dump(mode="json") if proj_policy else None,
            "scheduling_strategies": [
                "subscription_first",
                "local_first",
                "quality_first",
                "balanced",
                "cost_minimization",
                "latency_first",
            ],
        }

    @app.put("/api/dynamic/policies/role/{role}")
    async def dynamic_upsert_role_policy(role: str, payload: dict[str, Any]):
        cp = await _ensure_cp()
        existing = await cp.db.get_role_policy(role)
        data = existing.model_dump() if existing else {}
        data.update(payload)
        data["role"] = role
        try:
            policy = await cp.db.upsert_role_policy(RolePolicy.model_validate(data))
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"policy": policy.model_dump(mode="json")}

    @app.put("/api/dynamic/policies/project/{project_id}")
    async def dynamic_upsert_project_policy(
        project_id: str, payload: dict[str, Any], request: Request
    ):
        cp = await _ensure_cp()
        identity_store = getattr(request.app.state, "identity_store", None)
        principal = getattr(request.state, "principal", None)
        if project_id == "default":
            authorized = bool(
                principal is not None
                and principal.kind == "human"
                and principal.instance_owner
            )
        else:
            authorized = bool(
                identity_store is not None
                and await identity_store.authorize(principal, project_id, "governance")
            )
        if not authorized:
            raise HTTPException(
                status_code=403,
                detail="Project Owner or Administrator authority is required to change provider policy",
            )
        if payload.get("paid_consumption_authorized") is True:
            if project_id == "default":
                paid_authorized = bool(
                    principal is not None
                    and principal.kind == "human"
                    and principal.instance_owner
                )
            else:
                paid_authorized = bool(
                    identity_store is not None
                    and await identity_store.authorize(
                        principal, project_id, "financial_authorization"
                    )
                )
            if not paid_authorized:
                raise HTTPException(
                    status_code=403,
                    detail="Only the Project Owner may authorize metered consumption",
                )
        existing = await cp.db.get_project_provider_policy(project_id)
        data = existing.model_dump() if existing else {}
        data.update(payload)
        data["project_id"] = project_id
        raw_allowed_providers = data.get("allowed_providers") or []
        if not isinstance(raw_allowed_providers, list) or any(
            not isinstance(provider_id, str) or not provider_id.strip()
            for provider_id in raw_allowed_providers
        ):
            raise HTTPException(
                status_code=422, detail="allowed_providers must be a list of provider IDs"
            )
        requested_providers = set(raw_allowed_providers)
        if requested_providers:
            available_providers = {
                provider.provider_id: provider
                for provider in await cp.db.list_dynamic_providers()
            }
            invalid_providers = [
                provider_id
                for provider_id in requested_providers
                if provider_id not in available_providers
                or available_providers[provider_id].category
                not in {"subscription_cli", "local_inference"}
                or available_providers[provider_id].cost_tier
                not in {"flat_subscription", "local_free"}
            ]
            if invalid_providers:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unsupported or unavailable provider selections: {sorted(invalid_providers)}",
                )
        if data.get("execution_trust_confirmed") and not requested_providers:
            raise HTTPException(
                status_code=422,
                detail="Select at least one provider before confirming local execution trust",
            )
        if data.get("paid_reason"):
            data["paid_reason"] = redact_secrets(str(data["paid_reason"]))
        if data.get("paid_consumption_authorized"):
            tiers = list(data.get("allowed_cost_tiers") or ["flat_subscription", "local_free"])
            if "metered_api" not in tiers:
                tiers.append("metered_api")
            data["allowed_cost_tiers"] = tiers
        elif "paid_consumption_authorized" in payload and not data.get("paid_consumption_authorized"):
            tiers = list(data.get("allowed_cost_tiers") or ["flat_subscription", "local_free"])
            data["allowed_cost_tiers"] = [t for t in tiers if t != "metered_api"]
        try:
            policy = await cp.db.upsert_project_provider_policy(ProjectProviderPolicy.model_validate(data))
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await cp.governance.record_audit_event(
            action="project_policy_updated",
            actor=principal.principal_id,
            project_id=project_id,
            details={
                "paid_consumption_authorized": policy.paid_consumption_authorized,
                "allowed_providers": policy.allowed_providers,
                "execution_trust_confirmed": policy.execution_trust_confirmed,
            },
        )
        return {"policy": policy.model_dump(mode="json")}

    @app.get("/api/dynamic/analytics")
    async def dynamic_get_analytics(role: str | None = None, provider_id: str | None = None):
        cp = await _ensure_cp()
        summaries = await cp.analytics.get_historical_performance(role=role, provider_id=provider_id)
        comparisons = await cp.analytics.compare_models(role=role or "developer")
        return {
            "summaries": [s.model_dump(mode="json") for s in summaries],
            "comparisons": comparisons,
        }

    @app.get("/api/dynamic/failovers")
    async def dynamic_get_failovers(
        run_id: str | None = None, task_id: str | None = None, limit: int = 50
    ):
        cp = await _ensure_cp()
        events = await cp.failover.list_failover_history(run_id=run_id, task_id=task_id, limit=limit)
        leases = await _list_active_leases(cp)
        return {
            "events": [e.model_dump(mode="json") for e in events],
            "leases": leases,
        }

    @app.get("/api/dynamic/audit")
    async def dynamic_get_audit(project_id: str | None = None, limit: int = 100):
        cp = await _ensure_cp()
        events = await cp.governance.list_audit_events(project_id=project_id, limit=limit)
        return {"events": [e.model_dump(mode="json") for e in events]}


app = create_app(auto_local_owner=True)
