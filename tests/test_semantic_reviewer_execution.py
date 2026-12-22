"""Offline execution tests using the real dynamic assignment and accounting path."""

import asyncio
import json
from pathlib import Path

import pytest

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore
from dagger.dynamic.control_plane import DynamicControlPlane
from dagger.dynamic.models import (
    DiscoveredModel,
    ModelCapabilityProfile,
    ProjectProviderPolicy,
    ProviderDescriptor,
)
from dagger.project_ai import (
    DiscoveryModelResponse,
    ProjectAIExecutionError,
    execute_project_ai,
)
from dagger.project_schema import KnowledgeItem, ProjectPlanSnapshot, WorkItem
from dagger.semantic_reviewer import execute_semantic_review
from dagger.semantic_review_workflow import _commit_review, execute_authoritative_review


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("openai/gpt-5", "copilot-gpt-5", True),
        ("gpt-5-2025-08-07", "GPT_5", True),
        ("gemini-2.5-pro-latest", "google/gemini-2.5-pro", True),
        ("gemini-2.5-pro", "gemini-2.5-flash", False),
        ("gpt-5", "gpt-5-mini", False),
    ],
)
def test_known_model_aliases_do_not_establish_independence(first, second, same) -> None:
    from dagger.dynamic.assignment_engine import same_model_identifier

    assert same_model_identifier(first, second) is same


async def _add_provider(
    db: DatabaseManager, cp: DynamicControlPlane, provider_id: str
) -> None:
    model = f"{provider_id}-model"
    provider = ProviderDescriptor(
        provider_id=provider_id,
        display_name=provider_id,
        category="subscription_cli",
        cost_tier="flat_subscription",
        auth_status="authenticated",
        models=[
            DiscoveredModel(
                provider_id=provider_id,
                model_id=model,
                context_window=64000,
                supports_tools=False,
            )
        ],
    )
    await db.upsert_dynamic_provider(provider)
    await db.upsert_capability_profile(
        ModelCapabilityProfile(
            profile_key=ModelCapabilityProfile.make_key(provider_id, model),
            provider_id=provider_id,
            model_id=model,
            capabilities={
                key: 0.8
                for key in (
                    "general_reasoning",
                    "software_architecture",
                    "instruction_adherence",
                    "reliability",
                    "technical_documentation",
                )
            },
            confidence="verified",
            source="synthetic_test",
        )
    )
    await cp.resources.sync_pools_from_providers([provider])


@pytest.fixture
async def setup_review(tmp_path: Path):
    async with DatabaseManager(tmp_path / "review.db", seed_path=False) as db:
        cp = DynamicControlPlane(db)
        await cp.initialize()
        await _add_provider(db, cp, "planner")
        project, _, _ = await db.projects.create_project(
            "Synthetic", create_setup=False
        )

        async def fake_planner(**kwargs):
            assert kwargs["provider_id"] == "planner"
            return json.dumps(
                {
                    "assistant_message": "Synthetic plan",
                    "questions": [],
                    "recommended_next_action": "Review",
                }
            )

        planning = await execute_project_ai(
            dynamic_control_plane=cp,
            invoke_provider=fake_planner,
            project_id=project.project_id,
            operation="planning",
            role="project_manager",
            structured_context={"goal": "Synthetic planning"},
            response_schema=DiscoveryModelResponse,
        )
        req = await db.projects.upsert_knowledge_item(
            KnowledgeItem(
                project_id=project.project_id,
                ref_code="REQ-1",
                title="Search",
                kind="requirement",
                validation_status="approved",
                description="Search by name",
            )
        )
        work = WorkItem(
            project_id=project.project_id,
            ref_code="WI-1",
            title="Implement search",
            description="Search by name",
            related_requirements=[req.ref_code],
            test_requirements=["Verify matching names"],
        )
        plan = await db.projects.create_plan_bundle(
            project.project_id,
            ProjectPlanSnapshot(executive_summary="Search"),
            releases=[],
            sprints=[],
            work_items=[work],
            generation_provenance=planning.provenance,
        )
        review = await db.projects.create_semantic_review(
            project.project_id, plan.plan_version_id
        )
        yield db, cp, project, req, work, plan, review


def _review_response(prompt: str) -> dict:
    raw_context = prompt.split("Context JSON:\n", 1)[1].split(
        "\nResponse JSON Schema:", 1
    )[0]
    context = json.loads(raw_context)
    evidence = context["review_evidence"]
    req = evidence["requirements"][0]
    work = evidence["work_items"][0]
    dimensions = dict.fromkeys(
        (
            "intent_coverage",
            "implementation_sufficiency",
            "acceptance_criteria_quality",
            "verification_adequacy",
            "dependency_completeness",
            "edge_case_coverage",
            "constraint_compatibility",
            "contradiction_detection",
            "requirement_specificity",
            "scope_integrity",
        ),
        "SATISFIED",
    )
    return {
        "review_id": context["review_id"],
        "project_id": context["project_id"],
        "plan_version_id": context["plan_version_id"],
        "content_digest": context["content_digest"],
        "assessments": [
            {
                "requirement_ref": req["ref_code"],
                "semantic_coverage": "COVERED",
                "work_item_ids": [work["work_item_id"]],
                "evidence_refs": [
                    f"requirement:{req['ref_code']}",
                    f"work_item:{work['work_item_id']}",
                ],
                "rationale": "Work and verification address the requirement.",
                "deficiencies": [],
                "recommended_action": "",
                "severity": "INFO",
                "confidence": 0.8,
                "requires_user_decision": False,
                "dimensions": dimensions,
            }
        ],
    }


@pytest.mark.asyncio
async def test_reviewer_uses_real_assignment_and_returns_verified_provenance(
    setup_review,
) -> None:
    db, cp, project, req, work, plan, review = setup_review
    await _add_provider(db, cp, "reviewer")
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        assert kwargs["provider_id"] == "reviewer"
        assert kwargs["permitted_tools"] == []
        assert "Search by name" in kwargs["prompt"]
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
    )
    assert len(calls) == 1
    assert result.outcome == "PASSED" and result.independence == "DIFFERENT_PROVIDER"
    assert result.provenance.provider_id == "reviewer"
    assert result.provenance.execution_id != plan.generation_provenance.execution_id
    assert result.provenance.assignment_id
    assert result.usage_confidence == "estimated"
    assert (
        await db.projects.get_semantic_review(project.project_id, review.review_id)
    ).status == "PENDING"


@pytest.mark.asyncio
async def test_failover_never_returns_to_planning_model(setup_review) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer-a")
    await _add_provider(db, cp, "reviewer-b")
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs["provider_id"])
        if len(calls) == 1:
            raise RuntimeError("Synthetic outage")
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
    )
    assert len(calls) == 2 and len(set(calls)) == 2 and "planner" not in calls
    assert result.provenance.provider_id == calls[-1]


@pytest.mark.asyncio
async def test_no_independent_reviewer_never_invokes_planner(setup_review) -> None:
    _, cp, project, _, _, _, review = setup_review
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        raise AssertionError("Must not invoke the planner")

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.parametrize("change", ["invalid", "unrelated", "empty"])
@pytest.mark.asyncio
async def test_invalid_model_output_is_rejected(setup_review, change: str) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        response = _review_response(kwargs["prompt"])
        if change == "invalid":
            response["approve_plan"] = True
        elif change == "unrelated":
            response["assessments"][0]["work_item_ids"] = ["foreign-work"]
        else:
            response["assessments"][0]["work_item_ids"] = []
            response["assessments"][0]["evidence_refs"] = ["requirement:REQ-1"]
        return json.dumps(response)

    with pytest.raises(ProjectAIExecutionError, match="Structured response"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )


@pytest.mark.asyncio
async def test_material_change_during_review_rejects_result(setup_review) -> None:
    db, cp, project, _, work, _, review = setup_review
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        response = _review_response(kwargs["prompt"])
        await db.projects.upsert_work_item(
            work.model_copy(update={"description": "Changed while reviewing"})
        )
        return json.dumps(response)

    with pytest.raises(ProjectAIExecutionError, match="changed"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )


@pytest.mark.asyncio
async def test_project_policy_and_capability_restrict_reviewer(setup_review) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "blocked")
    await _add_provider(db, cp, "unqualified")
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(
            project_id=project.project_id,
            blocked_providers=["blocked"],
        )
    )
    key = ModelCapabilityProfile.make_key("unqualified", "unqualified-model")
    profile = await db.get_capability_profile(key)
    await db.upsert_capability_profile(
        profile.model_copy(update={"confidence": "unknown"})
    )
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.asyncio
async def test_same_provider_different_qualified_model_is_allowed(setup_review) -> None:
    db, cp, project, _, _, _, review = setup_review
    provider = await db.get_dynamic_provider("planner")
    model = DiscoveredModel(
        provider_id="planner", model_id="other-model", context_window=64000
    )
    await db.upsert_dynamic_provider(
        provider.model_copy(update={"models": [*provider.models, model]})
    )
    profile = await db.get_capability_profile(
        ModelCapabilityProfile.make_key("planner", "planner-model")
    )
    await db.upsert_capability_profile(
        profile.model_copy(
            update={
                "profile_key": ModelCapabilityProfile.make_key(
                    "planner", "other-model"
                ),
                "model_id": "other-model",
            }
        )
    )

    async def invoke(**kwargs):
        assert kwargs["model"] == "other-model"
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
    )
    assert result.independence == "DIFFERENT_MODEL"


@pytest.mark.asyncio
async def test_different_provider_is_preferred_over_same_provider_alternative(
    setup_review,
) -> None:
    db, cp, project, _, _, _, review = setup_review
    provider = await db.get_dynamic_provider("planner")
    model = DiscoveredModel(
        provider_id="planner", model_id="other-model", context_window=64000
    )
    await db.upsert_dynamic_provider(
        provider.model_copy(update={"models": [*provider.models, model]})
    )
    profile = await db.get_capability_profile(
        ModelCapabilityProfile.make_key("planner", "planner-model")
    )
    await db.upsert_capability_profile(
        profile.model_copy(
            update={
                "profile_key": ModelCapabilityProfile.make_key(
                    "planner", "other-model"
                ),
                "model_id": "other-model",
            }
        )
    )
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        assert kwargs["provider_id"] == "reviewer"
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
    )
    assert result.independence == "DIFFERENT_PROVIDER"


@pytest.mark.asyncio
async def test_failover_does_not_invoke_planner_when_no_alternative_remains(
    setup_review,
) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer")
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs["provider_id"])
        raise RuntimeError("Synthetic outage")

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == ["reviewer"]


@pytest.mark.asyncio
async def test_missing_planner_provenance_fails_before_invocation(setup_review) -> None:
    db, cp, project, _, _, plan, review = setup_review
    conn = await db._get_connection()
    await conn.execute(
        "UPDATE project_plan_versions SET data = ? WHERE plan_version_id = ?",
        (
            plan.model_copy(update={"generation_provenance": None}).model_dump_json(),
            plan.plan_version_id,
        ),
    )
    await conn.commit()
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError, match="planner provenance"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.asyncio
async def test_unrelated_backlog_is_not_in_reviewer_context(setup_review) -> None:
    db, cp, project, _, _, plan, _ = setup_review
    await db.projects.upsert_work_item(
        WorkItem(
            project_id=project.project_id,
            ref_code="WI-OTHER",
            title="Unrelated backlog marker",
        )
    )
    review = await db.projects.create_semantic_review(
        project.project_id, plan.plan_version_id
    )
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        assert "Unrelated backlog marker" not in kwargs["prompt"]
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
    )
    assert result.status == "SUCCEEDED"


@pytest.mark.asyncio
async def test_existing_but_unlinked_work_is_rejected(setup_review) -> None:
    db, cp, project, _, work, plan, _ = setup_review
    await db.projects.upsert_work_item(
        work.model_copy(update={"related_requirements": ["REQ-OTHER"]})
    )
    review = await db.projects.create_semantic_review(
        project.project_id, plan.plan_version_id
    )
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    with pytest.raises(ProjectAIExecutionError, match="Structured response"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )


@pytest.mark.asyncio
async def test_planner_execution_identifier_cannot_be_reused(
    setup_review, monkeypatch
) -> None:
    db, cp, project, _, _, plan, review = setup_review
    await _add_provider(db, cp, "reviewer")
    monkeypatch.setattr(
        "dagger.project_ai.uuid4", lambda: plan.generation_provenance.execution_id
    )
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError, match="cannot review itself"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.asyncio
async def test_unattributed_planner_provenance_is_rejected(setup_review) -> None:
    db, cp, project, _, _, plan, review = setup_review
    fake = plan.generation_provenance.model_copy(update={"assignment_id": "unrecorded"})
    conn = await db._get_connection()
    await conn.execute(
        "UPDATE project_plan_versions SET data = ? WHERE plan_version_id = ?",
        (
            plan.model_copy(update={"generation_provenance": fake}).model_dump_json(),
            plan.plan_version_id,
        ),
    )
    await conn.commit()
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError, match="Unverified planning"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.asyncio
async def test_failover_respects_policy_changes(setup_review) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer-a")
    await _add_provider(db, cp, "reviewer-b")
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs["provider_id"])
        await db.upsert_project_provider_policy(
            ProjectProviderPolicy(
                project_id=project.project_id,
                blocked_providers=["reviewer-a", "reviewer-b"],
            )
        )
        raise RuntimeError("Synthetic outage")

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert len(calls) == 1 and calls[0] != "planner"


@pytest.mark.asyncio
async def test_provider_qualified_alias_of_planner_model_is_rejected(
    setup_review,
) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer")
    provider = await db.get_dynamic_provider("reviewer")
    alias = DiscoveredModel(
        provider_id="reviewer", model_id="vendor/planner-model", context_window=64000
    )
    await db.upsert_dynamic_provider(provider.model_copy(update={"models": [alias]}))
    profile = await db.get_capability_profile(
        ModelCapabilityProfile.make_key("reviewer", "reviewer-model")
    )
    await db.upsert_capability_profile(
        profile.model_copy(
            update={
                "profile_key": ModelCapabilityProfile.make_key(
                    "reviewer", alias.model_id
                ),
                "model_id": alias.model_id,
            }
        )
    )
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.asyncio
async def test_metered_provider_is_excluded_even_if_project_authorizes_it(
    setup_review,
) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "metered")
    provider = await db.get_dynamic_provider("metered")
    await db.upsert_dynamic_provider(
        provider.model_copy(
            update={
                "category": "metered_api",
                "cost_tier": "metered_api",
            }
        )
    )
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(
            project_id=project.project_id,
            allowed_cost_tiers=["flat_subscription", "metered_api"],
            paid_consumption_authorized=True,
        )
    )
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


@pytest.mark.asyncio
async def test_cancelled_work_cannot_support_positive_coverage(setup_review) -> None:
    db, cp, project, _, work, plan, review = setup_review
    await db.projects.upsert_work_item(work.model_copy(update={"status": "Cancelled"}))
    assert (await db.projects.get_semantic_review(project.project_id, review.review_id)).status == "INVALIDATED"
    review = await db.projects.create_semantic_review(project.project_id, plan.plan_version_id)
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    with pytest.raises(ProjectAIExecutionError, match="Structured response"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )


@pytest.mark.asyncio
async def test_change_after_response_validation_is_rejected(
    setup_review, monkeypatch
) -> None:
    db, cp, project, _, work, _, review = setup_review
    await _add_provider(db, cp, "reviewer")
    commit_usage = cp.resources.commit_usage

    async def commit_and_change(*args, **kwargs):
        result = await commit_usage(*args, **kwargs)
        await db.projects.upsert_work_item(
            work.model_copy(update={"description": "Changed after validation"})
        )
        return result

    monkeypatch.setattr(cp.resources, "commit_usage", commit_and_change)

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    with pytest.raises(ProjectAIExecutionError, match="changed"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )


@pytest.mark.asyncio
async def test_foreign_record_data_fails_closed_before_invocation(setup_review) -> None:
    db, cp, project, _, work, _, review = setup_review
    conn = await db._get_connection()
    foreign = work.model_copy(update={"project_id": "foreign-project"})
    await conn.execute(
        "UPDATE project_work_items SET data = ? WHERE work_item_id = ?",
        (foreign.model_dump_json(), work.work_item_id),
    )
    await conn.commit()
    calls = []

    async def invoke(**kwargs):
        calls.append(kwargs)
        return "{}"

    with pytest.raises(ProjectAIExecutionError, match="stale or invalid"):
        await execute_semantic_review(
            dynamic_control_plane=cp,
            invoke_provider=invoke,
            project_id=project.project_id,
            review_id=review.review_id,
        )
    assert calls == []


def test_server_binds_reviewer_without_public_completion_route(tmp_path: Path) -> None:
    from dagger.server import create_app

    app = create_app(db_path=tmp_path / "server.db", project=tmp_path)
    assert callable(app.state.execute_semantic_review)
    paths = app.openapi()["paths"]
    assert "/api/projects/{project_id}/plans/{plan_version_id}/semantic-reviews" in paths
    assert not any("semantic-reviews" in path and "complete" in path for path in paths)


@pytest.mark.asyncio
async def test_authoritative_review_commits_once_and_cancellation_invalidates(setup_review) -> None:
    db, cp, project, _, work, plan, review = setup_review
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    completed = await execute_authoritative_review(
        dynamic_control_plane=cp, invoke_provider=invoke,
        project_id=project.project_id, review_id=review.review_id,
    )
    assert completed.status == "COMPLETED" and completed.outcome == "PASSED"
    assert completed.authoritative and completed.assessment_digest
    assert completed.required_assurance == "IR-2"
    assert completed.achieved_assurance == "IR-0"
    assert completed.reviewer_model_identity_confidence == "unknown"
    assert completed.provider_isolation_status == "unverified"
    assert len(await db.projects.get_requirement_coverage_matrix(project.project_id, review.review_id)) == 1
    assert not (await db.projects.get_plan_version(plan.plan_version_id)).development_authorized
    conn = await db._get_connection()
    assert (await (await conn.execute(
        "SELECT COUNT(*) FROM semantic_review_executions WHERE review_id = ?", (review.review_id,)
    )).fetchone())[0] == 1
    with pytest.raises(ProjectAIExecutionError):
        await execute_authoritative_review(
            dynamic_control_plane=cp, invoke_provider=invoke,
            project_id=project.project_id, review_id=review.review_id,
        )
    await db.projects.upsert_work_item(work.model_copy(update={"status": "Cancelled"}))
    assert (await db.projects.get_semantic_review(project.project_id, review.review_id)).status == "INVALIDATED"
    assert not await db.projects.evaluate_review_freshness(project.project_id, review.review_id)


@pytest.mark.asyncio
async def test_personal_local_review_can_be_approved_without_claiming_identity_or_isolation(
    setup_review,
) -> None:
    db, cp, project, _, _, plan, review = setup_review
    await _add_provider(db, cp, "reviewer")
    await db.upsert_project_provider_policy(
        ProjectProviderPolicy(
            project_id=project.project_id,
            allowed_providers=["reviewer"],
            execution_trust_confirmed=True,
        )
    )
    personal_project = project.model_copy(update={"deployment_profile": "PERSONAL_LOCAL"})
    conn = await db._get_connection()
    await conn.execute(
        "UPDATE projects SET data = ? WHERE project_id = ?",
        (personal_project.model_dump_json(), project.project_id),
    )
    await conn.commit()

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    completed = await execute_authoritative_review(
        dynamic_control_plane=cp,
        invoke_provider=invoke,
        project_id=project.project_id,
        review_id=review.review_id,
    )

    assert completed.achieved_assurance == "IR-2"
    assert completed.reviewer_model_identity_confidence == "unknown"
    assert completed.provider_isolation_status == "unverified"
    owner_store = LocalIdentityStore(db)
    owner = await owner_store.enroll_first_owner(
        "personal-local-owner", "Personal Local Owner", "personal-local-passphrase"
    )
    await owner_store.attach_new_project_owner(project.project_id, owner)

    approved = await db.projects.approve_plan_version(
        project.project_id, plan.plan_version_id, owner.principal_id
    )
    assert approved.status == "approved"
    assert not approved.development_authorized

    published = await db.projects.publish_plan_version(
        project.project_id, plan.plan_version_id, owner.principal_id
    )
    assert published["plan_version"].status == "published"
    assert not published["plan_version"].development_authorized

    authorized = await db.projects.authorize_development(
        project.project_id, plan.plan_version_id, owner.principal_id
    )
    assert authorized.development_authorized


@pytest.mark.asyncio
async def test_assurance_policy_change_invalidates_existing_review(setup_review) -> None:
    db, _, project, _, _, _, review = setup_review
    assert review.required_assurance == "IR-2"
    identities = LocalIdentityStore(db)
    owner = await identities.enroll_first_owner(
        "review-policy-owner", "Review Policy Owner", "review-policy-passphrase"
    )
    await identities.attach_new_project_owner(project.project_id, owner)

    updated = await db.projects.update_reviewer_assurance(
        project.project_id, "IR-3", owner.principal_id
    )

    assert updated.assurance_policy_revision == 2
    current = await db.projects.get_semantic_review(project.project_id, review.review_id)
    assert current.status == "INVALIDATED"


@pytest.mark.asyncio
async def test_substituted_response_cannot_complete_review(setup_review) -> None:
    db, cp, project, _, _, plan, review = setup_review
    await _add_provider(db, cp, "reviewer")
    await db.projects.start_semantic_review(project.project_id, review.review_id)
    lease = await db.acquire_authoritative_lease(
        f"semantic-review:{project.project_id}:{plan.plan_version_id}", "test-owner", ttl_seconds=120,
    )

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp, invoke_provider=invoke,
        project_id=project.project_id, review_id=review.review_id,
    )
    result.assessments.assessments[0].rationale = "Substituted response"
    with pytest.raises(ProjectAIExecutionError, match="execution audit"):
        await _commit_review(db, lease, result)
    assert await db.projects.get_requirement_coverage_matrix(project.project_id, review.review_id) == []
    assert await db.projects.list_review_findings(project.project_id, review.review_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["cancel_review", "cancel_work", "expired_lease", "newer_review"])
async def test_provisional_result_cannot_overwrite_changed_authority(setup_review, change) -> None:
    db, cp, project, _, work, plan, review = setup_review
    await _add_provider(db, cp, "reviewer")
    await db.projects.start_semantic_review(project.project_id, review.review_id)
    lease = await db.acquire_authoritative_lease(
        f"semantic-review:{project.project_id}:{plan.plan_version_id}", "test-owner", ttl_seconds=120,
    )

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    result = await execute_semantic_review(
        dynamic_control_plane=cp, invoke_provider=invoke,
        project_id=project.project_id, review_id=review.review_id,
    )
    if change == "cancel_review":
        await db.projects.cancel_semantic_review(project.project_id, review.review_id, "Cancelled")
    elif change == "cancel_work":
        await db.projects.upsert_work_item(work.model_copy(update={"status": "Cancelled"}))
    elif change == "expired_lease":
        conn = await db._get_connection()
        await conn.execute(
            "UPDATE authoritative_leases SET expires_at = ? WHERE lease_key = ?",
            ("2000-01-01T00:00:00+00:00", lease.lease_key),
        )
        await conn.commit()
    else:
        await db.projects.create_semantic_review(project.project_id, plan.plan_version_id)
    with pytest.raises(ProjectAIExecutionError):
        await _commit_review(db, lease, result)
    assert await db.projects.get_requirement_coverage_matrix(project.project_id, review.review_id) == []
    assert await db.projects.list_review_findings(project.project_id, review.review_id) == []
    conn = await db._get_connection()
    row = await (await conn.execute(
        "SELECT COUNT(*) FROM semantic_review_executions WHERE review_id = ?", (review.review_id,),
    )).fetchone()
    assert row[0] == 0


@pytest.mark.asyncio
async def test_concurrent_authoritative_execution_has_one_owner(setup_review) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer")
    started, release = asyncio.Event(), asyncio.Event()

    async def invoke(**kwargs):
        started.set()
        await release.wait()
        return json.dumps(_review_response(kwargs["prompt"]))

    task = asyncio.create_task(execute_authoritative_review(
        dynamic_control_plane=cp, invoke_provider=invoke,
        project_id=project.project_id, review_id=review.review_id,
    ))
    await started.wait()
    try:
        with pytest.raises(ProjectAIExecutionError, match="already active"):
            await execute_authoritative_review(
                dynamic_control_plane=cp, invoke_provider=invoke,
                project_id=project.project_id, review_id=review.review_id,
            )
    finally:
        release.set()
    assert (await task).status == "COMPLETED"


@pytest.mark.asyncio
async def test_authoritative_negative_review_persists_findings(setup_review) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer")

    async def invoke(**kwargs):
        response = _review_response(kwargs["prompt"])
        assessment = response["assessments"][0]
        assessment["semantic_coverage"] = "INSUFFICIENT_COVERAGE"
        assessment["severity"] = "HIGH"
        assessment["dimensions"]["verification_adequacy"] = "DEFICIENT"
        assessment["deficiencies"] = [{
            "category": "verification", "severity": "HIGH",
            "description": "Failure cases are not verified", "rationale": "No error test",
            "corrective_action": "Add error tests", "evidence_refs": assessment["evidence_refs"],
            "blocking": True, "requires_user_decision": False,
        }]
        return json.dumps(response)

    completed = await execute_authoritative_review(
        dynamic_control_plane=cp, invoke_provider=invoke,
        project_id=project.project_id, review_id=review.review_id,
    )
    assert completed.outcome == "CORRECTIONS_REQUIRED"
    findings = await db.projects.list_review_findings(project.project_id, review.review_id)
    assert len(findings) == 1 and findings[0].blocking
    matrix = await db.projects.get_requirement_coverage_matrix(project.project_id, review.review_id)
    assert matrix[0].semantic_coverage == "INSUFFICIENT_COVERAGE"


@pytest.mark.asyncio
async def test_authoritative_completion_rolls_back_partial_records(setup_review, monkeypatch) -> None:
    db, cp, project, _, _, _, review = setup_review
    await _add_provider(db, cp, "reviewer")
    audit = db.projects._review_audit

    async def fail_completion(conn, project_id, event_type, details):
        if event_type == "SEMANTIC_REVIEW_COMPLETED":
            raise RuntimeError("Synthetic audit failure")
        return await audit(conn, project_id, event_type, details)

    monkeypatch.setattr(db.projects, "_review_audit", fail_completion)

    async def invoke(**kwargs):
        return json.dumps(_review_response(kwargs["prompt"]))

    with pytest.raises(RuntimeError, match="audit failure"):
        await execute_authoritative_review(
            dynamic_control_plane=cp, invoke_provider=invoke,
            project_id=project.project_id, review_id=review.review_id,
        )
    assert await db.projects.get_requirement_coverage_matrix(project.project_id, review.review_id) == []
    assert await db.projects.list_review_findings(project.project_id, review.review_id) == []
    assert (await db.projects.get_semantic_review(project.project_id, review.review_id)).status == "FAILED"
