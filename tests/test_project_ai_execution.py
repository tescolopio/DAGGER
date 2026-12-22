from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from dagger.db import DatabaseManager
from dagger.dynamic.control_plane import DynamicControlPlane
from dagger.dynamic.models import (
    DiscoveredModel,
    ProjectProviderPolicy,
    ProviderDescriptor,
)
from dagger.project_ai import (
    DiscoveryModelResponse,
    ProjectAIExecutionError,
    ProjectAIProviderError,
    ProjectAIProviderResult,
    ProjectAIResponseValidationError,
    execute_project_ai,
)


def _provider(provider_id: str, *, cost_tier: str = "flat_subscription") -> ProviderDescriptor:
    category = "metered_api" if cost_tier == "metered_api" else "subscription_cli"
    return ProviderDescriptor(
        provider_id=provider_id,
        display_name=provider_id,
        category=category,
        cost_tier=cost_tier,
        auth_status="authenticated",
        models=[
            DiscoveredModel(
                provider_id=provider_id,
                model_id=f"{provider_id}-model",
                available=True,
                is_llm=True,
                context_window=64000,
                supports_tools=False,
                cost_tier=cost_tier,
            )
        ],
    )


async def _make_control_plane(
    tmp_path: Path,
    *,
    allowed_providers: list[str],
    providers: list[ProviderDescriptor],
    deployment_profile: str = "HIGH_ASSURANCE",
    execution_trust_confirmed: bool = False,
) -> tuple[DatabaseManager, DynamicControlPlane, str]:
    db = DatabaseManager(tmp_path / "dynamic-project-ai.db", seed_path=False)
    await db.initialize()
    cp = DynamicControlPlane(db)
    await cp.initialize()
    project, _, _ = await db.projects.create_project(
        "Synthetic project",
        ai_mode="AI_DRIVEN",
        deployment_profile=deployment_profile,
    )
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(
            project_id=project.project_id,
            allowed_providers=allowed_providers,
            execution_trust_confirmed=execution_trust_confirmed,
            allowed_cost_tiers=["flat_subscription", "local_free"],
            paid_consumption_authorized=False,
        )
    )
    for provider in providers:
        await db.upsert_dynamic_provider(provider)
    await cp.capabilities.ensure_profiles_for_providers(providers)
    await cp.resources.sync_pools_from_providers(providers)
    return db, cp, project.project_id


def _valid_response() -> str:
    return json.dumps(
        {
            "assistant_message": "Discovery is ready for the next answer.",
            "questions": [],
            "recommended_next_action": "Review the proposed requirements.",
        }
    )


@pytest.mark.asyncio
async def test_personal_local_project_requires_explicit_provider_trust(tmp_path: Path) -> None:
    provider = _provider("copilot")
    db, cp, project_id = await _make_control_plane(
        tmp_path,
        allowed_providers=["copilot"],
        providers=[provider],
        deployment_profile="PERSONAL_LOCAL",
    )
    invoked: list[str] = []

    async def invoke_provider(**kwargs) -> str:
        invoked.append(kwargs["provider_id"])
        return _valid_response()

    try:
        with pytest.raises(ProjectAIExecutionError, match="confirm local execution trust"):
            await execute_project_ai(
                dynamic_control_plane=cp,
                invoke_provider=invoke_provider,
                project_id=project_id,
                operation="discovery",
                role="researcher",
                structured_context={"goal": "Synthetic"},
                response_schema=DiscoveryModelResponse,
            )
        assert invoked == []

        policy = await db.get_project_provider_policy(project_id)
        assert policy is not None
        await db.upsert_project_provider_policy(
            policy.model_copy(update={"execution_trust_confirmed": True})
        )
        result = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="discovery",
            role="researcher",
            structured_context={"goal": "Synthetic"},
            response_schema=DiscoveryModelResponse,
        )
        assert result.provenance.provider_id == "copilot"
        assert invoked == ["copilot"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_dynamic_assignment_invokes_only_the_project_authorized_provider(
    tmp_path: Path,
) -> None:
    providers = [
        _provider("codex"),
        _provider("copilot"),
        _provider("groq", cost_tier="metered_api"),
    ]
    db, cp, project_id = await _make_control_plane(
        tmp_path,
        allowed_providers=["copilot", "groq"],
        providers=providers,
    )
    invoked: list[tuple[str, str, str, list[str]]] = []

    async def invoke_provider(**kwargs) -> str:
        invoked.append(
            (
                kwargs["project_id"],
                kwargs["provider_id"],
                kwargs["model"],
                kwargs["permitted_tools"],
            )
        )
        return _valid_response()

    try:
        execution = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="discovery",
            role="researcher",
            structured_context={"goal": "Synthetic offline discovery"},
            response_schema=DiscoveryModelResponse,
            permitted_tools=[],
            assignment_constraints={"max_attempts": 2},
        )
        assert execution.provenance.provider_id == "copilot"
        assert execution.provenance.model == "copilot-model"
        assert invoked == [(project_id, "copilot", "copilot-model", [])]
        decisions = await db.list_assignment_decisions(run_id=execution.provenance.execution_id)
        assert len(decisions) == 1
        assert decisions[0].selected_provider == invoked[0][1]
        assert execution.provenance.usage_confidence == "estimated"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_provider_failover_reuses_identical_context_and_never_uses_metered_api(
    tmp_path: Path,
) -> None:
    providers = [
        _provider("codex"),
        _provider("copilot"),
        _provider("groq", cost_tier="metered_api"),
    ]
    db, cp, project_id = await _make_control_plane(
        tmp_path,
        allowed_providers=["codex", "copilot", "groq"],
        providers=providers,
    )
    prompts: list[str] = []
    provider_calls: list[str] = []

    async def invoke_provider(**kwargs) -> str:
        prompts.append(kwargs["prompt"])
        provider_calls.append(kwargs["provider_id"])
        if len(provider_calls) == 1:
            raise RuntimeError("synthetic subscription outage")
        return _valid_response()

    try:
        execution = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="planning",
            role="project_manager",
            structured_context={
                "requirements": ["Keep the household inventory available offline."],
                "previous_answers": ["No internet connection is available in the storage area."],
            },
            response_schema=DiscoveryModelResponse,
            permitted_tools=[],
            assignment_constraints={"max_attempts": 2},
        )
        assert len(provider_calls) == 2
        assert provider_calls[0] != provider_calls[1]
        assert prompts[0] == prompts[1]
        assert "No internet connection is available in the storage area." in prompts[0]
        assert all(provider != "groq" for provider in provider_calls)
        assert [attempt.status for attempt in execution.provenance.attempts] == [
            "failed",
            "succeeded",
        ]
        events = await db.list_failover_events(run_id=execution.provenance.execution_id)
        assert len(events) == 1
        assert events[0].from_provider == provider_calls[0]
        assert events[0].to_provider == provider_calls[1]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_invalid_provider_output_fails_without_template_success(tmp_path: Path) -> None:
    provider = _provider("copilot")
    db, cp, project_id = await _make_control_plane(
        tmp_path,
        allowed_providers=["copilot"],
        providers=[provider],
    )

    async def invoke_provider(**_: object) -> str:
        return '{"assistant_message":"bad","questions":[],"unexpected":"template"}'

    try:
        with pytest.raises(ProjectAIExecutionError, match="No eligible authorized|Structured response") as error:
            await execute_project_ai(
                dynamic_control_plane=cp,
                invoke_provider=invoke_provider,
                project_id=project_id,
                operation="discovery",
                role="researcher",
                structured_context={"goal": "Synthetic project"},
                response_schema=DiscoveryModelResponse,
                assignment_constraints={"max_attempts": 1},
            )
        assert await db.list_failover_events(error.value.provenance.execution_id) == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_invalid_structured_output_gets_one_sanitized_repair_attempt(tmp_path: Path) -> None:
    provider = _provider("copilot")
    db, cp, project_id = await _make_control_plane(
        tmp_path, allowed_providers=["copilot"], providers=[provider]
    )
    prompts = []

    async def invoke_provider(**kwargs) -> str:
        prompts.append(kwargs["prompt"])
        if len(prompts) == 1:
            return '{"assistant_message":"private-value","questions":[],"secret-field":"private-value"}'
        return _valid_response()

    try:
        result = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="discovery",
            role="researcher",
            structured_context={"goal": "Synthetic project"},
            response_schema=DiscoveryModelResponse,
            assignment_constraints={"max_attempts": 2},
        )
        assert len(prompts) == 2
        assert "private-value" not in prompts[1]
        assert "secret-field" not in prompts[1]
        assert "extra_forbidden" in prompts[1]
        assert [attempt.status for attempt in result.provenance.attempts] == ["failed", "succeeded"]
        assert any(
            error.category == "extra_forbidden" and error.path == "*"
            for error in result.provenance.attempts[0].validation_errors
        )
        assert await db.list_failover_events(run_id=result.provenance.execution_id) == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_semantically_invalid_response_is_repaired_within_attempt_limit(tmp_path: Path) -> None:
    provider = _provider("copilot")
    db, cp, project_id = await _make_control_plane(
        tmp_path, allowed_providers=["copilot"], providers=[provider]
    )
    prompts = []
    schemas = []
    validations = 0

    class Correction(BaseModel):
        next_action: str

    async def invoke_provider(**kwargs):
        prompts.append(kwargs["prompt"])
        schemas.append(kwargs["response_schema"])
        if len(prompts) == 1:
            return _valid_response()
        return '{"next_action":"Add the missing reservation task."}'

    async def validate_response(_response):
        nonlocal validations
        validations += 1
        if validations == 1:
            raise ProjectAIResponseValidationError(
                "related_requirements",
                "missing_mvp_coverage",
                missing_requirements=[
                    {
                        "ref_code": "REQ-014",
                        "title": "Prevent reservation overlaps",
                        "description": "Use API_KEY=synthetic-secret while testing.",
                    }
                ],
            )

    try:
        result = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="planning",
            role="project_manager",
            structured_context={"goal": "Synthetic project"},
            response_schema=DiscoveryModelResponse,
            validate_response=validate_response,
            correction_schema=Correction,
            build_correction_context=lambda _value: {"existing_work_item_keys": ["existing-task"]},
            merge_correction=lambda value, correction, _failure: value.model_copy(
                update={"recommended_next_action": correction.next_action}
            ),
            assignment_constraints={"max_attempts": 2},
        )
        assert len(prompts) == validations == 2
        assert schemas == [DiscoveryModelResponse, Correction]
        assert result.response.recommended_next_action == "Add the missing reservation task."
        assert "missing_mvp_coverage" in prompts[1]
        assert "REQ-014" in prompts[1]
        assert "Prevent reservation overlaps" in prompts[1]
        assert "synthetic-secret" not in prompts[1]
        assert "synthetic-secret" not in result.provenance.model_dump_json()
        assert result.provenance.attempts[0].validation_errors[0].path == "related_requirements"
        assert result.provenance.attempts[0].validation_errors[0].requirement_refs == ["REQ-014"]
        assert [item.status for item in result.provenance.attempts] == ["failed", "succeeded"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_native_schema_server_error_uses_bounded_json_object_fallback(tmp_path: Path) -> None:
    provider = _provider("ollama").model_copy(
        update={"category": "local_inference", "cost_tier": "local_free", "auth_status": "not_required"}
    )
    db, cp, project_id = await _make_control_plane(
        tmp_path, allowed_providers=["ollama"], providers=[provider]
    )
    modes = []

    async def invoke_provider(**kwargs):
        modes.append(kwargs["structured_output_mode"])
        if len(modes) == 1:
            raise ProjectAIProviderError("native_json_schema", "provider_http_5xx")
        return ProjectAIProviderResult(text=_valid_response(), generation_method="native_json_object")

    try:
        result = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="discovery",
            role="researcher",
            structured_context={"goal": "Synthetic project"},
            response_schema=DiscoveryModelResponse,
            assignment_constraints={"max_attempts": 2},
        )
        assert modes == ["auto", "json_object"]
        assert result.provenance.attempts[0].error_category == "provider_http_5xx"
        assert result.provenance.attempts[1].generation_method == "native_json_object"
        assert [item.status for item in result.provenance.attempts] == ["failed", "succeeded"]
        assert await db.list_failover_events(run_id=result.provenance.execution_id) == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_provider_can_select_verified_json_object_mode(tmp_path: Path) -> None:
    provider = _provider("ollama").model_copy(
        update={
            "category": "local_inference",
            "cost_tier": "local_free",
            "auth_status": "not_required",
            "metadata": {"structured_output_mode": "json_object"},
        }
    )
    db, cp, project_id = await _make_control_plane(
        tmp_path, allowed_providers=["ollama"], providers=[provider]
    )
    modes = []

    async def invoke_provider(**kwargs):
        modes.append(kwargs["structured_output_mode"])
        return ProjectAIProviderResult(text=_valid_response(), generation_method="native_json_object")

    try:
        await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=invoke_provider,
            project_id=project_id,
            operation="discovery",
            role="researcher",
            structured_context={"goal": "Synthetic project"},
            response_schema=DiscoveryModelResponse,
            assignment_constraints={"max_attempts": 1},
        )
        assert modes == ["json_object"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_unauthenticated_subscription_provider_is_never_invoked(tmp_path: Path) -> None:
    provider = _provider("copilot").model_copy(update={"auth_status": "unauthenticated"})
    db, cp, project_id = await _make_control_plane(
        tmp_path,
        allowed_providers=["copilot"],
        providers=[provider],
    )
    invoked = False

    async def invoke_provider(**_: object) -> str:
        nonlocal invoked
        invoked = True
        return _valid_response()

    try:
        with pytest.raises(ProjectAIExecutionError, match="auth_status=unauthenticated"):
            await execute_project_ai(
                dynamic_control_plane=cp,
                invoke_provider=invoke_provider,
                project_id=project_id,
                operation="discovery",
                role="researcher",
                structured_context={"goal": "Synthetic project"},
                response_schema=DiscoveryModelResponse,
                assignment_constraints={"max_attempts": 1},
            )
        assert not invoked
    finally:
        await db.close()
