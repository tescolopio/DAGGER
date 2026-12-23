from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore
from dagger.project_ai import (
    ContradictionProposal,
    DiscoveryModelResponse,
    DiscoveryQuestionProposal,
    KnowledgeProposal,
    PlanningModelResponse,
    ProjectAIExecution,
    ProjectAIExecutionError,
    ProjectAIResponseValidationError,
    parse_structured_output,
)
from dagger.project_schema import (
    DiscoveryQuestion,
    DiscoveryTurn,
    KnowledgeItem,
    ProjectPlanSnapshot,
    ProjectAIAttempt,
    ProjectAIGenerationProvenance,
)
from dagger.server_project import create_project_router
from dagger.schema import KanbanTask


def _provenance(operation: str, suffix: str) -> ProjectAIGenerationProvenance:
    return ProjectAIGenerationProvenance(
        mode="AI_DRIVEN",
        operation=operation,
        source="provider_model",
        execution_id=f"execution-{suffix}",
        provider_id="copilot",
        model="subscription-model",
        assignment_id=f"assignment-{suffix}",
        attempts=[
            ProjectAIAttempt(
                provider_id="copilot",
                model="subscription-model",
                status="succeeded",
                latency_ms=7,
            )
        ],
        estimated_input_tokens=100,
        estimated_output_tokens=40,
        usage_confidence="estimated",
    )


@pytest.fixture
async def project_client(tmp_path: Path):
    db = DatabaseManager(tmp_path / "project-ai.db", seed_path=False)
    await db.initialize()
    app = FastAPI()

    async def publish_event(_: dict) -> None:
        return None

    app.include_router(
        create_project_router(
            lambda: db,
            lambda: None,
            publish_event,
        )
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://localhost",
    ) as client:
        yield db, client
    await db.close()


async def _create_project(client: AsyncClient, *, ai_mode: str = "AI_DRIVEN") -> dict:
    response = await client.post(
        "/api/projects",
        json={
            "name": "Offline Inventory",
            "description": "A household inventory that works without internet.",
            "setup_mode": "guided_discovery",
            "ai_mode": ai_mode,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_ai_discovery_persists_model_questions_and_unapproved_requirements(
    project_client,
) -> None:
    db, _ = project_client
    calls: list[dict] = []

    async def execute(**kwargs):
        calls.append(kwargs)
        turn = len(calls)
        response = DiscoveryModelResponse(
            assistant_message="I understand the offline inventory goal.",
            questions=[
                DiscoveryQuestionProposal(
                    prompt=(
                        "Which inventory actions must remain available while the device is offline?"
                        if turn == 1
                        else "How should offline changes be reconciled between household devices?"
                    ),
                    importance="blocking",
                    dimension="offline_workflow",
                    rationale="This determines the offline synchronization boundary.",
                )
            ],
            extracted_requirements=(
                [
                    KnowledgeProposal(
                        kind="requirement",
                        title="Maintain local stock records",
                        description="Users can update household stock without network access.",
                        acceptance_criteria=["Updates persist while offline."],
                    )
                ]
                if turn == 1
                else []
            ),
            proposed_assumptions=[],
            identified_contradictions=[],
            outstanding_blockers=["Choose a conflict-resolution rule"] if turn == 1 else [],
            recommended_next_action="Answer the question about offline behavior.",
        )
        return ProjectAIExecution(
            response=response,
            provenance=_provenance("discovery", str(turn)),
        )

    app = FastAPI()

    async def publish_event(_: dict) -> None:
        return None

    app.include_router(
        create_project_router(lambda: db, lambda: None, publish_event, execute)
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as ai_client:
        project = await _create_project(ai_client)
        project_id = project["project"]["project_id"]
        first = await ai_client.post(
            f"/api/projects/{project_id}/discovery/turns",
            json={
                "user_message": "Prioritize offline updates for pantry items.",
                "attachments": [
                    {
                        "name": "requirements.md",
                        "content_text": "The app must retain a local inventory when disconnected.",
                    }
                ],
            },
        )
        assert first.status_code == 200, first.text
        first_json = first.json()
        assert first_json["turn"]["questions"][0]["prompt"].startswith("Which inventory actions")
        assert first_json["turn"]["generation_provenance"]["provider_id"] == "copilot"
        assert first_json["extracted_knowledge"][0]["validation_status"] == "needs_review"
        assert first_json["extracted_knowledge"][0]["provenance"] == "ai_recommendation"
        assert calls[0]["structured_context"]["project"]["description"].startswith("A household")
        assert "Prioritize offline" in calls[0]["structured_context"]["user_message"]
        assert calls[0]["structured_context"]["attachments"][0]["name"] == "requirements.md"

        answer = await ai_client.post(
            f"/api/projects/{project_id}/discovery/answers",
            json={
                "answers": [
                    {
                        "question_id": first_json["turn"]["questions"][0]["question_id"],
                        "disposition": "answered",
                        "answer_value": "Stock edits must be available offline.",
                    }
                ]
            },
        )
        assert answer.status_code == 200, answer.text
        second = await ai_client.post(
            f"/api/projects/{project_id}/discovery/turns",
            json={},
        )
        assert second.status_code == 200, second.text
        assert second.json()["turn"]["questions"][0]["prompt"].startswith("How should offline changes")
        previous = calls[1]["structured_context"]["previous_turns"][0]["questions_and_answers"][0]
        assert previous["answer"] == "Stock edits must be available offline."
        stored_knowledge = await db.projects.list_knowledge_items(project_id)
        ai_items = [item for item in stored_knowledge if item.provenance == "ai_recommendation"]
        assert len(ai_items) == 1
        assert all(item.validation_status != "approved" for item in ai_items)


async def test_ai_discovery_follow_up_persists_user_message_and_unresolved_context(
    project_client,
) -> None:
    db, _ = project_client
    calls: list[dict] = []

    async def execute(**kwargs):
        calls.append(kwargs)
        index = len(calls)
        return ProjectAIExecution(
            response=DiscoveryModelResponse(
                assistant_message="Let's clarify the remaining inventory decisions.",
                questions=[
                    DiscoveryQuestionProposal(
                        prompt=f"Which storage approach should we use for follow-up {index}?",
                        importance="blocking",
                        dimension="technical_feasibility",
                        rationale="The storage choice affects the plan.",
                    )
                ],
                recommended_next_action="Answer the question before planning.",
            ),
            provenance=_provenance("discovery", str(index)),
        )

    async def publish_event(_: dict) -> None:
        return None

    app = FastAPI()
    app.include_router(create_project_router(lambda: db, lambda: None, publish_event, execute))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        project = await _create_project(client)
        project_id = project["project"]["project_id"]
        session_id = project["setup_session"]["session_id"]
        unknown = DiscoveryQuestion(
            project_id=project_id,
            session_id=session_id,
            prompt="What storage hardware is available?",
            importance="blocking",
            disposition="unknown",
            answer_value="I don't know",
        )
        await db.projects.save_discovery_turn(
            DiscoveryTurn(project_id=project_id, session_id=session_id, questions=[unknown])
        )
        req = KnowledgeItem(
            project_id=project_id, ref_code="REQ-001", kind="requirement",
            title="Track inventory locally", validation_status="approved",
        )
        finding = KnowledgeItem(
            project_id=project_id, ref_code="REQ-002", kind="risk",
            title="Potential storage conflict", validation_status="needs_review",
            contradicts=["REQ-001"],
        )
        await db.projects.upsert_knowledge_item(req)
        await db.projects.upsert_knowledge_item(finding)

        first = await client.post(
            f"/api/projects/{project_id}/discovery/turns",
            json={"user_message": "Help me resolve the storage question and conflict."},
        )
        assert first.status_code == 200, first.text
        context = calls[0]["structured_context"]
        assert context["readiness"]["ready_for_planning"] is False
        assert context["unresolved_questions"][0]["question_id"] == unknown.question_id
        assert context["unresolved_questions"][0]["disposition"] == "unknown"
        assert context["unresolved_contradictions"][0]["item_a"] == "REQ-002"
        assert first.json()["turn"]["user_message"] == "Help me resolve the storage question and conflict."
        assert first.json()["turn"]["generation_provenance"]["source"] == "provider_model"
        stored = await db.projects.list_knowledge_items(project_id)
        assert next(item for item in stored if item.ref_code == "REQ-002").validation_status == "needs_review"

        second = await client.post(
            f"/api/projects/{project_id}/discovery/turns",
            json={"user_message": "What choices do I have?"},
        )
        assert second.status_code == 200, second.text
        history = calls[1]["structured_context"]["previous_turns"]
        assert history[-1]["user_message"] == "Help me resolve the storage question and conflict."
        discovery = await client.get(f"/api/projects/{project_id}/discovery")
        assert discovery.json()["turns"][-1]["user_message"] == "What choices do I have?"


async def test_ai_discovery_follow_up_redacts_user_message_before_persistence(project_client) -> None:
    db, _ = project_client
    calls: list[dict] = []

    async def execute(**kwargs):
        calls.append(kwargs)
        return ProjectAIExecution(
            response=DiscoveryModelResponse(
                assistant_message="Let's discuss storage.",
                questions=[],
                recommended_next_action="Review the storage requirement.",
            ),
            provenance=_provenance("discovery", "redacted"),
        )

    async def publish_event(_: dict) -> None:
        return None

    app = FastAPI()
    app.include_router(create_project_router(lambda: db, lambda: None, publish_event, execute))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        project = await _create_project(client)
        project_id = project["project"]["project_id"]
        fake_secret = "sk-ant-1234567890abcdef1234567890"
        response = await client.post(
            f"/api/projects/{project_id}/discovery/turns",
            json={"user_message": f"Please help; token {fake_secret}"},
        )
        assert response.status_code == 200, response.text
        assert fake_secret not in calls[0]["structured_context"]["user_message"]
        assert fake_secret not in response.json()["turn"]["user_message"]
        assert "[REDACTED]" in response.json()["turn"]["user_message"]
        assert fake_secret not in str((await client.get(f"/api/projects/{project_id}/discovery")).json())
        assert response.json()["warnings"]


async def test_ai_discovery_rejects_invalid_follow_up_before_execution(project_client) -> None:
    db, _ = project_client
    calls = 0

    async def execute(**kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("Invalid input must not invoke a provider")

    async def publish_event(_: dict) -> None:
        return None

    app = FastAPI()
    app.include_router(create_project_router(lambda: db, lambda: None, publish_event, execute))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        project = await _create_project(client)
        url = f"/api/projects/{project['project']['project_id']}/discovery/turns"
        for message in (123, "x" * 12001):
            response = await client.post(url, json={"user_message": message})
            assert response.status_code == 422
        assert calls == 0


async def test_ai_follow_up_turns_with_no_questions_have_distinct_indices(project_client) -> None:
    db, _ = project_client
    calls = 0

    async def execute(**kwargs):
        nonlocal calls
        calls += 1
        return ProjectAIExecution(
            response=DiscoveryModelResponse(
                assistant_message=f"Response {calls}.",
                questions=[] if calls < 3 else [
                    DiscoveryQuestionProposal(
                        prompt="Which storage option do you prefer?",
                        dimension="technical_feasibility",
                        rationale="A storage choice is needed.",
                    )
                ],
                recommended_next_action="Continue the discussion.",
            ),
            provenance=_provenance("discovery", str(calls)),
        )

    async def publish_event(_: dict) -> None:
        return None

    app = FastAPI()
    app.include_router(create_project_router(lambda: db, lambda: None, publish_event, execute))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        project = await _create_project(client)
        project_id = project["project"]["project_id"]
        turns = []
        for message in ("First", "Second", "Third"):
            response = await client.post(
                f"/api/projects/{project_id}/discovery/turns", json={"user_message": message},
            )
            assert response.status_code == 200, response.text
            turns.append(response.json()["turn"])
        assert [turn["turn_index"] for turn in turns] == [1, 2, 3]
        answered = await client.post(
            f"/api/projects/{project_id}/discovery/answers",
            json={"answers": [{"question_id": turns[-1]["questions"][0]["question_id"], "answer_value": "SQLite"}]},
        )
        assert answered.status_code == 200
        history = (await client.get(f"/api/projects/{project_id}/discovery")).json()["turns"]
        assert [turn["user_message"] for turn in history] == ["First", "Second", "Third"]
        assert history[-1]["questions"][0]["answer_value"] == "SQLite"


async def test_ai_planning_persists_validated_model_proposal_atomically(project_client) -> None:
    db, client = project_client
    calls: list[dict] = []

    async def execute(**kwargs):
        calls.append(kwargs)
        proposal = PlanningModelResponse(
                executive_summary="Offline-first pantry inventory plan.",
                objectives=["Track household food stock"],
                mvp_scope=["REQ-001: Track pantry items locally"],
                tech_stack=["Rust", "SQLite"],
                architecture_overview="A local-first domain service with durable SQLite storage.",
                components=[
                    {"name": "Inventory Core", "responsibility": "Manage pantry item state offline."}
                ],
                data_model=[{"entity": "PantryItem", "purpose": "Store item and quantity data."}],
                testing_strategy="Verify create, update, and offline persistence behavior.",
                deployment_strategy="Package as a local desktop application.",
                definition_of_done=["All acceptance criteria pass."],
                releases=[
                    {
                        "key": "mvp",
                        "name": "Pantry MVP",
                        "version": "0.1.0",
                        "objective": "Track pantry inventory offline.",
                        "is_mvp": True,
                    }
                ],
                work_items=[
                    {
                        "key": "inventory-story",
                        "title": "Track household pantry item quantities",
                        "description": "Create and update item quantities without a network connection.",
                        "item_type": "user_story",
                        "priority": "High",
                        "complexity": "M",
                        "related_requirements": ["REQ-001"],
                        "release_key": "mvp",
                        "sprint_key": "offline-sprint",
                        "acceptance_criteria": ["Stock edits remain available offline."],
                        "definition_of_done": ["Unit and integration tests pass."],
                        "test_requirements": ["Test updates with network disabled."],
                    }
                ],
                sprints=[
                    {
                        "key": "offline-sprint",
                        "name": "Offline inventory foundation",
                        "sequence_number": 1,
                        "goal": "Deliver local item persistence.",
                        "release_key": "mvp",
                        "work_item_keys": ["inventory-story"],
                        "capacity_points": 8,
                    }
                ],
            )
        incomplete = proposal.model_copy(deep=True)
        incomplete.work_items[0].related_requirements = ["REQ-001"]
        with pytest.raises(ProjectAIResponseValidationError) as error:
            await kwargs["validate_response"](incomplete)
        assert error.value.missing_requirements == [{
            "ref_code": "REQ-002",
            "title": "Restore a saved inventory",
            "description": "Users can restore saved inventory data.",
        }]
        patch = kwargs["correction_schema"].model_validate({
            "work_items": [{
                "key": "restore-task",
                "title": "Restore saved pantry inventory",
                "description": "Restore saved inventory data.",
                "item_type": "task",
                "related_requirements": ["REQ-002"],
                "release_key": "mvp",
                "sprint_key": "offline-sprint",
                "acceptance_criteria": ["Saved data can be restored."],
                "definition_of_done": ["Restore tests pass."],
                "test_requirements": ["Test a saved inventory restore."],
            }]
        })
        replacement = patch.model_copy(deep=True)
        replacement.work_items[0].key = "inventory-story"
        with pytest.raises(ProjectAIResponseValidationError):
            kwargs["merge_correction"](incomplete, replacement, error.value)
        unrelated = patch.model_copy(deep=True)
        unrelated.work_items[0].related_requirements = ["REQ-001"]
        with pytest.raises(ProjectAIResponseValidationError):
            kwargs["merge_correction"](incomplete, unrelated, error.value)
        proposal = kwargs["merge_correction"](incomplete, patch, error.value)
        assert proposal.work_items[0] == incomplete.work_items[0]
        await kwargs["validate_response"](proposal)
        return ProjectAIExecution(
            response=proposal, provenance=_provenance("planning", "plan"),
        )

    project = await _create_project(client)
    project_id = project["project"]["project_id"]
    setup = project["setup_session"]
    question = DiscoveryQuestion(
        project_id=project_id,
        session_id=setup["session_id"],
        turn_index=1,
        prompt="Should pantry updates work offline?",
        importance="blocking",
        disposition="answered",
        answer_value="Yes, the app must work offline.",
    )
    await db.projects.save_discovery_turn(
        DiscoveryTurn(
            project_id=project_id,
            session_id=setup["session_id"],
            turn_index=1,
            questions=[question],
        )
    )
    await db.projects.upsert_knowledge_item(
        KnowledgeItem(
            project_id=project_id,
            ref_code="REQ-001",
            kind="requirement",
            title="Track pantry items locally",
            description="Household stock updates must persist without internet.",
            validation_status="approved",
            provenance="user_explicit",
        )
    )
    await db.projects.upsert_knowledge_item(
        KnowledgeItem(
            project_id=project_id,
            ref_code="REQ-002",
            kind="requirement",
            title="Restore a saved inventory",
            description="Users can restore saved inventory data.",
            validation_status="approved",
            provenance="user_explicit",
        )
    )

    response = await client.post(
        f"/api/projects/{project_id}/plans/generate",
        json={},
    )
    assert response.status_code == 503  # This router does not have an executor.
    assert await db.projects.list_plan_versions(project_id) == []

    app = FastAPI()

    async def publish_event(_: dict) -> None:
        return None

    app.include_router(
        create_project_router(lambda: db, lambda: None, publish_event, execute)
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as ai_client:
        response = await ai_client.post(
            f"/api/projects/{project_id}/plans/generate",
            json={},
        )
        assert response.status_code == 200, response.text
        plan_id = response.json()["plan_version_id"]
        approval = await ai_client.post(
            f"/api/projects/{project_id}/plans/{plan_id}/approve", json={}
        )
        assert approval.status_code == 409
        assert "project owner or administrator" in approval.json()["detail"].lower()
        combined = await ai_client.post(
            f"/api/projects/{project_id}/plans/{plan_id}/approve-and-start", json={}
        )
        assert combined.status_code == 409
        assert not (await db.projects.get_project(project_id)).development_authorized
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["snapshot"]["executive_summary"] == "Offline-first pantry inventory plan."
    assert plan["snapshot"]["tech_stack"] == ["Rust", "SQLite"]
    assert plan["snapshot"]["components"][0]["name"] == "Inventory Core"
    assert plan["generation_provenance"]["source"] == "provider_model"
    work_items = await db.projects.list_work_items(project_id)
    sprints = await db.projects.list_sprints(project_id)
    releases = await db.projects.list_releases(project_id)
    assert len(work_items) == 2
    assert len(sprints) == len(releases) == 1
    assert [item.related_requirements for item in work_items] == [["REQ-001"], ["REQ-002"]]
    assert set(sprints[0].work_item_ids) == {item.work_item_id for item in work_items}
    assert calls[0]["structured_context"]["approved_requirements"][0]["ref_code"] == "REQ-001"

    async def failing_execute(**_kwargs):
        provenance = _provenance("planning", "failed").model_copy(update={
            "attempts": [
                ProjectAIAttempt(
                    provider_id="copilot", model="subscription-model", status="failed",
                    validation_errors=[{
                        "path": "related_requirements", "category": "missing_mvp_coverage",
                        "requirement_refs": ["REQ-002"],
                    }],
                )
            ]
        })
        raise ProjectAIExecutionError("Structured response validation failed", provenance)

    failed_app = FastAPI()
    failed_app.include_router(
        create_project_router(lambda: db, lambda: None, publish_event, failing_execute)
    )
    async with AsyncClient(transport=ASGITransport(app=failed_app), base_url="http://localhost") as ai_client:
        failed = await ai_client.post(f"/api/projects/{project_id}/plans/generate", json={})
    assert failed.status_code == 503
    assert "REQ-002" in failed.json()["detail"]
    assert len(await db.projects.list_plan_versions(project_id)) == 1


async def test_ai_fails_closed_template_requires_opt_in_and_manual_allows_direct_work(
    project_client,
) -> None:
    db, client = project_client
    ai_project = await _create_project(client)
    ai_project_id = ai_project["project"]["project_id"]
    blocked_ai_turn = await client.post(
        f"/api/projects/{ai_project_id}/discovery/turns",
        json={},
    )
    assert blocked_ai_turn.status_code == 503
    assert await db.projects.list_discovery_turns(ai_project_id) == []

    template_project = await _create_project(client, ai_mode="ASSISTED_TEMPLATE")
    template_id = template_project["project"]["project_id"]
    template_turns = await db.projects.list_discovery_turns(template_id)
    assert template_turns
    assert template_turns[0].generation_provenance.source == "deterministic_template"

    project = await _create_project(client, ai_mode="MANUAL")
    project_id = project["project"]["project_id"]
    generated = await client.post(f"/api/projects/{project_id}/discovery/turns", json={})
    assert generated.status_code == 409
    planned = await client.post(f"/api/projects/{project_id}/plans/generate", json={})
    assert planned.status_code == 409
    item = await client.post(
        f"/api/projects/{project_id}/work-items",
        json={
            "ref_code": "WI-MANUAL-1",
            "title": "Add pantry inventory export",
            "description": "Export the manually curated pantry inventory.",
            "item_type": "task",
        },
    )
    assert item.status_code == 201, item.text
    assert item.json()["project_id"] == project_id


def test_invalid_model_output_is_rejected_by_strict_response_schema() -> None:
    with pytest.raises(ValueError, match="required structured schema"):
        parse_structured_output(
            '{"assistant_message":"ok","questions":[],"unexpected":"template"}',
            DiscoveryModelResponse,
        )


async def test_previously_approved_ai_plan_cannot_publish_or_authorize_without_review(
    project_client,
) -> None:
    db, _ = project_client
    project, _, _ = await db.projects.create_project("Legacy AI plan", create_setup=False)
    identities = LocalIdentityStore(db)
    owner = await identities.enroll_first_owner(
        "ai-test-owner", "AI Test Owner", "ai-test-owner-passphrase"
    )
    await identities.attach_new_project_owner(project.project_id, owner)
    plan = await db.projects.create_plan_version(
        project.project_id,
        ProjectPlanSnapshot(executive_summary="Unreviewed AI plan"),
        generation_provenance=_provenance("planning", "legacy"),
    )
    approved = plan.model_copy(update={"status": "approved", "immutable": True})
    conn = await db.projects._conn()
    async with db._lock:
        await conn.execute(
            "UPDATE project_plan_versions SET status = ?, data = ? WHERE plan_version_id = ?",
            ("approved", approved.model_dump_json(), plan.plan_version_id),
        )
        await conn.commit()
    with pytest.raises(ValueError, match="independent semantic review"):
        await db.projects.publish_plan_version(
            project.project_id, plan.plan_version_id, owner.principal_id
        )
    with pytest.raises(ValueError, match="independent semantic review"):
        await db.projects.authorize_development(
            project.project_id, plan.plan_version_id, owner.principal_id
        )
    assert not (await db.projects.get_project(project.project_id)).development_authorized
    legacy_project = project.model_copy(update={
        "development_authorized": True,
        "active_plan_version_id": plan.plan_version_id,
    })
    async with db._lock:
        await conn.execute(
            "UPDATE projects SET data = ? WHERE project_id = ?",
            (legacy_project.model_dump_json(), project.project_id),
        )
        await conn.commit()
    task = KanbanTask(
        title="Previously authorized work", project_id=project.project_id,
        development_authorized=True,
    )
    await db.upsert_task(task)
    authorized, reason = await db.projects.is_task_development_authorized(task.task_id)
    assert not authorized
    assert "independent semantic review" in reason


async def test_unknown_contradiction_reference_is_rejected_and_audited(project_client) -> None:
    db, _ = project_client

    async def execute(**_kwargs):
        return ProjectAIExecution(
            response=DiscoveryModelResponse(
                assistant_message="A possible conflict was found.",
                questions=[],
                identified_contradictions=[
                    ContradictionProposal(
                        references=["REQ-001", "REQ-999"],
                        description="A synthetic contradiction.",
                    )
                ],
                recommended_next_action="Review the conflict.",
            ),
            provenance=_provenance("discovery", "semantic"),
        )

    app = FastAPI()

    async def publish_event(_: dict) -> None:
        return None

    app.include_router(create_project_router(lambda: db, lambda: None, publish_event, execute))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        project = await _create_project(client)
        project_id = project["project"]["project_id"]
        response = await client.post(f"/api/projects/{project_id}/discovery/turns", json={})

    assert response.status_code == 502
    assert await db.projects.list_discovery_turns(project_id) == []
    events = await db.projects.list_audit_events(project_id)
    failures = [event for event in events if event.event_type == "PROJECT_AI_EXECUTION_FAILED"]
    assert len(failures) == 1
    assert failures[0].details["error"] == "Unknown contradiction references"
    assert failures[0].details["provenance"]["provider_id"] == "copilot"
