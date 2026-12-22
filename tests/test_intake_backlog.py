"""Tests for Conversational Intake, Backlog Readiness Agent, and Backlog -> Planning trigger."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dagger.agents.backlog_agent import BacklogAgent
from dagger.agents.intake_agent import IntakeAgent, normalize_attachments
from dagger.agents.project_manager import ProjectManager
from dagger.schema import (
    AgentContainer,
    BacklogReview,
    EndpointCapability,
    IntakeMessage,
    KanbanTask,
)
from dagger.server import create_app


class FakeRegistry:
    def __init__(self, runner) -> None:
        self.runner = runner

    async def run(self, container: AgentContainer, envelope, **kwargs: Any) -> object:
        text = await self.runner(container, envelope.prompt)
        return type("Result", (), {"output": text})()


class FakeOrchestrator:
    def __init__(self, runner) -> None:
        self.registry = FakeRegistry(runner)
        self.started: list[tuple[str, str, str | None]] = []

    async def start(self, run_id: str, goal: str, kanban_id: str | None = None) -> None:
        self.started.append((run_id, goal, kanban_id))

    async def resume(self, run_id: str, decision: str) -> None:
        pass

    async def get_state(self, run_id: str) -> dict:
        return {"run_id": run_id, "status": "running"}


@pytest.mark.asyncio
async def test_backlog_agent_guardrail_and_retry(tmp_path: Path) -> None:
    calls = 0

    async def flaky_executor(prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return "not json"
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "Looks good but has open question",
                "acceptance_criteria": ["tests pass"],
                "target_paths": ["src/app.py"],
                "questions": ["Which port?"],
                "missing_requirements": [],
            }
        )

    agent = BacklogAgent(flaky_executor, tmp_path, max_retries=1)
    task = KanbanTask(title="Add server", description="Build HTTP server")
    review = await agent.evaluate_task(task)
    assert calls == 2
    assert review.readiness == "needs_clarification"
    assert review.questions == ["Which port?"]
    assert review.review_attempts == 2

    async def always_bad(_prompt: str) -> str:
        return "still not json"

    err_agent = BacklogAgent(always_bad, tmp_path, max_retries=1)
    err_review = await err_agent.evaluate_task(task)
    assert err_review.readiness == "error"
    assert err_review.review_attempts == 2

    # Empty acceptance_criteria guardrail
    async def empty_ac_exec(_prompt: str) -> str:
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "No AC",
                "acceptance_criteria": [],
                "target_paths": ["src/app.py"],
                "questions": [],
                "missing_requirements": [],
            }
        )

    ac_review = await BacklogAgent(empty_ac_exec, tmp_path, max_retries=0).evaluate_task(task)
    assert ac_review.readiness == "needs_clarification"


@pytest.mark.asyncio
async def test_intake_attachments_and_agent_grillme(tmp_path: Path) -> None:
    (tmp_path / "spec.md").write_text("# Spec\nBuild feature X", encoding="utf-8")
    outside = tmp_path.parent / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    with pytest.raises(ValueError, match="path traversal"):
        normalize_attachments([{"name": "bad", "source": "repo_file", "repo_path": "../secret.txt"}], tmp_path)

    with pytest.raises(ValueError, match="path traversal"):
        normalize_attachments([{"name": "abs", "source": "repo_file", "repo_path": str(outside)}], tmp_path)

    # Symlink escaping project_root
    symlink_path = tmp_path / "escape.txt"
    symlink_path.symlink_to(outside)
    with pytest.raises(ValueError, match="escapes workspace root"):
        normalize_attachments([{"name": "esc", "source": "repo_file", "repo_path": "escape.txt"}], tmp_path)

    # Oversized single file and total bytes
    with pytest.raises(ValueError, match="max_file_bytes"):
        normalize_attachments(
            [{"name": "big.txt", "source": "upload", "content_text": "x" * 200_001}],
            tmp_path,
        )
    with pytest.raises(ValueError, match="max_total_bytes"):
        normalize_attachments(
            [
                {"name": "a.txt", "source": "upload", "content_text": "x" * 180_000},
                {"name": "b.txt", "source": "upload", "content_text": "x" * 180_000},
                {"name": "c.txt", "source": "upload", "content_text": "x" * 180_000},
            ],
            tmp_path,
        )

    atts = normalize_attachments(
        [
            {"name": "spec.md", "source": "repo_file", "repo_path": "spec.md"},
            {"name": "notes.txt", "source": "upload", "content_text": "extra notes"},
        ],
        tmp_path,
    )
    assert len(atts) == 2
    assert atts[0].byte_size > 0
    assert atts[1].byte_size == len(b"extra notes")

    seen_prompts: list[str] = []

    async def intake_exec(prompt: str, *, provider_id=None, model=None):
        seen_prompts.append(prompt)
        return (
            json.dumps(
                {
                    "reply": "Let's clarify scope.",
                    "proposed_tasks": [
                        {
                            "title": "Implement X",
                            "description": "Build X per spec.md",
                            "acceptance_criteria": ["X works"],
                            "target_paths": ["src/x.py"],
                            "ready_hint": True,
                        }
                    ],
                    "clarifications": [],
                    "open_questions": ["What is the timeout?"],
                    "readiness_score": 75,
                }
            ),
            provider_id or "claude",
            model or "claude-sonnet",
        )

    agent = IntakeAgent(intake_exec, tmp_path)
    res = await agent.respond(
        [IntakeMessage(thread_id="t1", role="user", content="Build X")],
        grill_mode=True,
        provider_id="claude",
        model="claude-sonnet",
        attachments=atts,
    )
    assert res.reply == "Let's clarify scope."
    assert len(res.proposed_tasks) == 1
    assert res.open_questions == ["What is the timeout?"]
    assert res.readiness_score == 75
    assert "Build feature X" in seen_prompts[0]
    assert "extra notes" in seen_prompts[0]

    # Multi-turn /grillme history propagation + plain-text fallback
    async def plain_exec(prompt: str, *, provider_id=None, model=None):
        seen_prompts.append(prompt)
        return "Plain text follow-up question?", provider_id or "claude", model

    plain_agent = IntakeAgent(plain_exec, tmp_path)
    res2 = await plain_agent.respond(
        [
            IntakeMessage(thread_id="t1", role="user", content="Build X"),
            IntakeMessage(thread_id="t1", role="assistant", content="Let's clarify scope."),
            IntakeMessage(thread_id="t1", role="user", content="Use SQLite."),
        ],
        grill_mode=True,
    )
    assert res2.reply == "Plain text follow-up question?"
    assert res2.proposed_tasks == []
    assert "Use SQLite." in seen_prompts[-1]
    assert "Let's clarify scope." in seen_prompts[-1]


@pytest.mark.asyncio
async def test_intake_passes_selection_mode_and_retains_assignment_provenance(tmp_path: Path) -> None:
    seen_options: dict[str, Any] = {}

    async def executor(prompt: str, **options: Any):
        seen_options.update(options)
        options["execution_metadata"].update(
            {
                "decision_id": "decision-1",
                "actual_provider": "codex",
                "actual_model": "gpt-5",
            }
        )
        return json.dumps({"reply": "What should happen when the list is empty?"}), "codex", "gpt-5"

    result = await IntakeAgent(executor, tmp_path).respond(
        [IntakeMessage(thread_id="thread-1", role="user", content="Build inventory")],
        selection_mode="PROVIDER_PREFERENCE",
        provider_id="codex",
        allow_fallback=True,
    )
    assert seen_options["selection_mode"] == "PROVIDER_PREFERENCE"
    assert seen_options["allow_fallback"] is True
    assert result.assignment_provenance["decision_id"] == "decision-1"
    assert result.provider_id == "codex"


def test_grillme_uses_dynamic_assignment_and_persists_provenance(
    tmp_path: Path, login_as_test_owner
) -> None:
    selected_requests: list[Any] = []

    async def runner(container: AgentContainer, prompt: str) -> str:
        return json.dumps({"reply": "What should happen when inventory is empty?"})

    app = create_app(
        tmp_path / "intake-dynamic.sqlite",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        login_as_test_owner(client, app)
        app.state.orchestrator = FakeOrchestrator(runner)
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="intake-codex",
                name="Codex",
                role="planner",
                provider="codex",
                model="gpt-5",
                active=True,
            ),
        )

        class _DynamicControlPlane:
            class governance:
                @staticmethod
                async def is_provider_authorized(project_id, provider_id, cost_tier):
                    return True, "authorized"

            @staticmethod
            async def assign_role(request):
                selected_requests.append(request)
                return SimpleNamespace(
                    decision_id="decision-intake-1",
                    role=request.role,
                    responsibility=request.responsibility,
                    selection_mode=request.selection_mode,
                    requested_provider=request.preferred_provider,
                    requested_model=request.requested_model,
                    selected_provider="codex",
                    selected_model="gpt-5",
                    model_developer="OpenAI",
                    model_version="unknown",
                    execution_config="subscription_cli",
                    resource_pool_id="pool:codex",
                    assignment_rationale="Selected the eligible Codex subscription model.",
                    fallback_candidates=[],
                )

        app.state.dynamic_control_plane = _DynamicControlPlane()
        thread = client.post(
            "/api/intake/threads",
            json={"title": "Dynamic discovery", "selection_mode": "AUTOMATIC"},
        ).json()
        response = client.post(
            f"/api/intake/threads/{thread['thread_id']}/messages",
            json={"content": "Track household equipment", "selection_mode": "AUTOMATIC"},
        )
        assert response.status_code == 200, response.text
        assert selected_requests[0].role == "intake"
        assert selected_requests[0].selection_mode == "AUTOMATIC"
        assistant = response.json()["assistant_message"]
        assert assistant["provider_id"] == "codex"
        assert assistant["model"] == "gpt-5"
        assert assistant["assignment_provenance"]["decision_id"] == "decision-intake-1"
        assert assistant["assignment_provenance"]["model_developer"] == "OpenAI"


@pytest.mark.asyncio
async def test_project_manager_decompose_includes_backlog_review() -> None:
    captured: list[str] = []

    async def planner(prompt: str) -> str:
        captured.append(prompt)
        return json.dumps(
            {
                "milestones": [
                    {
                        "milestone_id": "m1",
                        "title": "M1",
                        "description": "First",
                        "required_skills": [],
                        "depends_on": [],
                        "dod": {
                            "acceptance_criteria": ["c1"],
                            "expected_artifacts": [],
                            "verification_commands": ["true"],
                        },
                    },
                    {
                        "milestone_id": "m2",
                        "title": "M2",
                        "description": "Second",
                        "required_skills": [],
                        "depends_on": ["m1"],
                        "dod": {
                            "acceptance_criteria": ["c2"],
                            "expected_artifacts": [],
                            "verification_commands": ["true"],
                        },
                    },
                ]
            }
        )

    pm = ProjectManager(planner=planner)
    task = KanbanTask(
        title="Task",
        description="Original desc",
        backlog_review=BacklogReview(
            readiness="ready",
            refined_spec="Refined spec",
            acceptance_criteria=["AC1"],
            target_paths=["src/a.py"],
        ),
    )
    dag = await pm.decompose_goal(task)
    assert len(dag.milestones) == 2
    assert task.description == "Original desc"
    assert "Refined spec" in captured[0]


def test_server_intake_backlog_and_planning_trigger(
    tmp_path: Path, login_as_test_owner
) -> None:
    async def runner(container: AgentContainer, prompt: str) -> str:
        assert container.allowed_tools == ["read", "search"]
        if "Conversational Intake Agent" in prompt:
            return json.dumps(
                {
                    "reply": "Proposed 1 task.",
                    "proposed_tasks": [
                        {
                            "title": "Add endpoint",
                            "description": "Create /healthz",
                            "acceptance_criteria": ["returns 200"],
                            "target_paths": ["src/dagger/server.py"],
                            "ready_hint": True,
                        }
                    ],
                    "clarifications": [],
                    "open_questions": [],
                    "readiness_score": 90,
                }
            )
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "Ready for planning",
                "refined_spec": "Create /healthz returning 200",
                "acceptance_criteria": ["returns 200"],
                "target_paths": ["src/dagger/server.py"],
                "questions": [],
                "missing_requirements": [],
            }
        )

    orch = FakeOrchestrator(runner)
    app = create_app(
        tmp_path / "board.sqlite",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )

    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        login_as_test_owner(client, app)
        app.state.orchestrator = orch
        # Seed a healthy LLM container
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet",
                active=True,
            ),
        )
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet", healthy=True, is_llm=True),
        )

        # 1. Providers & threads
        prov = client.get("/api/intake/providers")
        assert prov.status_code == 200
        assert prov.json()["default_provider_id"] is not None
        providers = prov.json()["providers"]
        assert "claude" in [p["provider_id"] for p in providers]
        assert "tavily" not in [p["provider_id"] for p in providers]
        claude_entry = next(p for p in providers if p["provider_id"] == "claude")
        assert isinstance(claude_entry["models"][0], dict)
        assert "claude-sonnet" in [m["model_id"] for m in claude_entry["models"]]

        threads = client.get("/api/intake/threads")
        assert threads.status_code == 200
        thread_id = threads.json()["threads"][0]["thread_id"]

        # Thread POST / GET 404 / PATCH
        assert client.get("/api/intake/threads/missing-id").status_code == 404
        t_new = client.post("/api/intake/threads", json={"title": "Sprint 2", "grill_mode": False})
        assert t_new.status_code == 201
        t_patch = client.patch(f"/api/intake/threads/{t_new.json()['thread_id']}", json={"title": "Sprint 2B"})
        assert t_patch.status_code == 200
        assert t_patch.json()["title"] == "Sprint 2B"

        # Cross-provider routing parity (authorize metered_api for 'api' provider test)
        client.put("/api/dynamic/policies/project/default", json={"paid_consumption_authorized": True})
        for pid in ("agy", "claude", "codex", "gemini", "copilot", "groq", "api", "local"):
            r = client.post(
                f"/api/intake/threads/{thread_id}/messages",
                json={"content": f"ping {pid}", "provider_id": pid},
            )
            assert r.status_code == 200

        # Attachment-only message + path traversal 400
        bad_att = client.post(
            f"/api/intake/threads/{thread_id}/messages",
            json={"content": "", "attachments": [{"name": "bad", "source": "repo_file", "repo_path": "../etc/passwd"}]},
        )
        assert bad_att.status_code == 400
        att_only = client.post(
            f"/api/intake/threads/{thread_id}/messages",
            json={"content": "", "attachments": [{"name": "note.txt", "source": "upload", "content_text": "hello"}]},
        )
        assert att_only.status_code == 200

        # 2. Post intake message + commit task (idempotent)
        msg_res = client.post(
            f"/api/intake/threads/{thread_id}/messages",
            json={"content": "We need a healthz endpoint", "provider_id": "claude"},
        )
        assert msg_res.status_code == 200
        assistant_msg_id = msg_res.json()["assistant_message"]["message_id"]

        commit_res = client.post(
            f"/api/intake/threads/{thread_id}/commit-tasks",
            json={"message_id": assistant_msg_id, "auto_promote": True},
        )
        assert commit_res.status_code == 200
        created_id = commit_res.json()["tasks"][0]["task_id"]

        # Idempotent re-commit
        commit_again = client.post(
            f"/api/intake/threads/{thread_id}/commit-tasks",
            json={"message_id": assistant_msg_id, "auto_promote": True},
        )
        assert commit_again.status_code == 200
        assert commit_again.json()["tasks"][0]["task_id"] == created_id

        # 3. Manual Backlog -> Planning trigger + groom/clarify
        t2 = client.post(
            "/api/tasks",
            json={"title": "Manual task", "description": "Do thing", "auto_groom": False},
        ).json()
        assert client.post("/api/tasks/missing/groom").status_code == 404
        clarify_res = client.post(f"/api/tasks/{t2['task_id']}/clarify", json={"answer": "Use port 8000"})
        assert clarify_res.status_code == 200
        assert "Use port 8000" in clarify_res.json()["description"]

        patched = client.patch(f"/api/tasks/{t2['task_id']}", json={"status": "Planning"})
        assert patched.status_code == 200
        assert patched.json()["run_id"] is not None
        assert any(k == t2["task_id"] for _, _, k in orch.started)
        assert client.post(f"/api/tasks/{t2['task_id']}/groom").status_code == 409

        # Explicit proposal_ids: [] commits 0 tasks
        empty_commit = client.post(
            f"/api/intake/threads/{thread_id}/commit-tasks",
            json={"message_id": assistant_msg_id, "proposal_ids": []},
        )
        assert empty_commit.status_code == 200
        assert empty_commit.json()["tasks"] == []

        # Legacy Planning task with run_id=None
        legacy = KanbanTask(title="Legacy", description="Old planning card", status="Planning", run_id=None)
        client.portal.call(app.state.db.upsert_task, legacy)
        legacy_patch = client.patch(f"/api/tasks/{legacy.task_id}", json={"status": "Planning"})
        assert legacy_patch.status_code == 200
        assert legacy_patch.json()["run_id"] is not None
        assert any(k == legacy.task_id for _, _, k in orch.started)

        # Auto-promotion of committed task + system message in thread
        import time

        for _ in range(30):
            t_cur = next(t for t in client.get("/api/tasks").json() if t["task_id"] == created_id)
            if t_cur["status"] == "Planning":
                break
            time.sleep(0.05)
        t_cur = next(t for t in client.get("/api/tasks").json() if t["task_id"] == created_id)
        assert t_cur["status"] == "Planning"
        assert t_cur["backlog_review"]["auto_promoted"] is True
        assert t_cur["run_id"] is not None
        thread_msgs = client.get(f"/api/intake/threads/{thread_id}").json()["messages"]
        assert any(m["role"] == "system" and m.get("related_task_id") == created_id for m in thread_msgs)

        # needs_clarification -> clarify -> ready -> auto-promote
        clar_needed = False

        async def clar_runner(container: AgentContainer, prompt: str) -> str:
            nonlocal clar_needed
            if not clar_needed:
                clar_needed = True
                return json.dumps(
                    {
                        "readiness": "needs_clarification",
                        "summary": "Need port",
                        "acceptance_criteria": ["listens"],
                        "target_paths": ["src/dagger/server.py"],
                        "questions": ["Which port?"],
                        "missing_requirements": ["port"],
                    }
                )
            return json.dumps(
                {
                    "readiness": "ready",
                    "summary": "Ready now",
                    "refined_spec": "Listen on 9000",
                    "acceptance_criteria": ["listens on 9000"],
                    "target_paths": ["src/dagger/server.py"],
                    "questions": [],
                    "missing_requirements": [],
                }
            )

        orch.registry.runner = clar_runner
        t3 = client.post(
            "/api/tasks",
            json={"title": "Clarify me", "description": "Bind port", "intake_thread_id": thread_id},
        ).json()
        for _ in range(30):
            cur3 = next(t for t in client.get("/api/tasks").json() if t["task_id"] == t3["task_id"])
            if cur3["readiness"] == "needs_clarification":
                break
            time.sleep(0.05)
        assert next(t for t in client.get("/api/tasks").json() if t["task_id"] == t3["task_id"])["status"] == "Backlog"
        msgs3 = client.get(f"/api/intake/threads/{thread_id}").json()["messages"]
        assert any(
            m["role"] == "assistant"
            and m.get("related_task_id") == t3["task_id"]
            and "Which port?" in m.get("open_questions", [])
            for m in msgs3
        )
        client.post(f"/api/tasks/{t3['task_id']}/clarify", json={"answer": "Port 9000"})
        for _ in range(30):
            cur3 = next(t for t in client.get("/api/tasks").json() if t["task_id"] == t3["task_id"])
            if cur3["status"] == "Planning":
                break
            time.sleep(0.05)
        assert next(t for t in client.get("/api/tasks").json() if t["task_id"] == t3["task_id"])["status"] == "Planning"


def test_question_answer_schema_and_backward_compatibility() -> None:
    from pydantic import ValidationError
    from dagger.schema import QuestionAnswer

    qa = QuestionAnswer(
        question="Which DB?",
        answer="SQLite WAL",
        related_task_id="task-1",
        source_message_id="msg-1",
    )
    assert qa.question == "Which DB?"
    assert qa.answer == "SQLite WAL"

    with pytest.raises(ValidationError):
        QuestionAnswer(question="", answer="ok")
    with pytest.raises(ValidationError):
        QuestionAnswer(question="ok", answer="")

    legacy_msg = IntakeMessage.model_validate(
        {"thread_id": "t1", "role": "assistant", "content": "Hello"}
    )
    assert legacy_msg.open_questions == []
    assert legacy_msg.question_answers == []


@pytest.mark.asyncio
async def test_intake_agent_prompt_includes_concise_reply_and_question_answers(tmp_path: Path) -> None:
    from dagger.schema import QuestionAnswer

    captured_prompts: list[str] = []

    async def fake_exec(prompt: str, **_: object) -> tuple[str, str, str]:
        captured_prompts.append(prompt)
        return (
            json.dumps(
                {
                    "reply": "Got it, thanks.",
                    "proposed_tasks": [],
                    "clarifications": [],
                    "open_questions": [],
                    "readiness_score": 80,
                }
            ),
            "codex",
            "gpt-5",
        )

    agent = IntakeAgent(fake_exec, tmp_path)
    qa = QuestionAnswer(
        question="Which auth?",
        answer="OAuth2",
        related_task_id="task-42",
        source_message_id="msg-1",
    )
    msg = IntakeMessage(thread_id="t1", role="user", content="", question_answers=[qa])
    await agent.respond([msg], question_answers=[qa])

    assert len(captured_prompts) == 1
    prompt = captured_prompts[0]
    assert "concise 1-2 sentence summary" in prompt
    assert "Resolved Question -> Answer Pairs:" in prompt
    assert "Question: Which auth? (related_task_id: task-42)" in prompt
    assert prompt.count("Question: Which auth? (related_task_id: task-42)") == 1
    assert "Answer: OAuth2" in prompt


def test_server_question_answers_routing_and_backlog_clarification_header(tmp_path: Path) -> None:
    import time

    review_calls = 0
    created_task_id: str | None = None

    async def runner(container: AgentContainer, prompt: str) -> str:
        nonlocal review_calls
        assert container.allowed_tools == ["read", "search"]
        if "Conversational Intake Agent" in prompt:
            return json.dumps(
                {
                    "reply": "Thanks, forwarded your answers.",
                    "proposed_tasks": [],
                    "clarifications": [
                        {
                            "task_id": created_task_id or "ignored-or-deduped",
                            "answer_summary": "Should not duplicate",
                        }
                    ],
                    "open_questions": [],
                    "readiness_score": 95,
                }
            )
        review_calls += 1
        if review_calls == 1:
            return json.dumps(
                {
                    "readiness": "needs_clarification",
                    "summary": "Needs auth and rate limit details",
                    "refined_spec": "",
                    "acceptance_criteria": [],
                    "target_paths": [],
                    "questions": ["Which auth provider?", "What rate limit?"],
                    "missing_requirements": ["auth", "rate limit"],
                }
            )
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "Ready for planning",
                "refined_spec": "Implement OAuth2 with 100 req/min",
                "acceptance_criteria": ["OAuth2 works"],
                "target_paths": ["src/dagger/server.py"],
                "questions": [],
                "missing_requirements": [],
            }
        )

    orch = FakeOrchestrator(runner)
    app = create_app(
        tmp_path / "board.sqlite",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )

    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        app.state.orchestrator = orch
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet",
                active=True,
            ),
        )
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet", healthy=True, is_llm=True),
        )
        thread = client.post("/api/intake/threads", json={"title": "QA Routing"}).json()
        thread_id = thread["thread_id"]

        created = client.post(
            "/api/tasks",
            json={
                "title": "Add API Auth",
                "description": "Protect endpoints",
                "status": "Backlog",
                "auto_promote": True,
                "intake_thread_id": thread_id,
            },
        ).json()
        task_id = created["task_id"]
        created_task_id = task_id

        for _ in range(40):
            msgs = client.get(f"/api/intake/threads/{thread_id}").json()["messages"]
            if any(m["role"] == "assistant" and m.get("open_questions") for m in msgs):
                break
            time.sleep(0.05)

        msgs = client.get(f"/api/intake/threads/{thread_id}").json()["messages"]
        clar_msg = next(m for m in msgs if m["role"] == "assistant" and m.get("open_questions"))
        assert clar_msg["content"] == "Clarification needed for 'Add API Auth':"
        assert clar_msg["open_questions"] == ["Which auth provider?", "What rate limit?"]
        assert clar_msg["related_task_id"] == task_id

        empty_resp = client.post(
            f"/api/intake/threads/{thread_id}/messages",
            json={"content": "", "attachments": [], "question_answers": []},
        )
        assert empty_resp.status_code == 422

        resp = client.post(
            f"/api/intake/threads/{thread_id}/messages",
            json={
                "content": "",
                "question_answers": [
                    {
                        "question": "Which auth provider?",
                        "answer": "OAuth2",
                        "related_task_id": task_id,
                        "source_message_id": clar_msg["message_id"],
                    },
                    {
                        "question": "What rate limit?",
                        "answer": "100 req/min",
                        "related_task_id": task_id,
                        "source_message_id": clar_msg["message_id"],
                    },
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["user_message"]["question_answers"]) == 2
        assert len(body["updated_source_messages"]) == 1
        assert len(body["updated_source_messages"][0]["question_answers"]) == 2
        assert any(t["task_id"] == task_id for t in body["updated_tasks"])

        for _ in range(40):
            task_now = next(t for t in client.get("/api/tasks").json() if t["task_id"] == task_id)
            if task_now["status"] == "Planning":
                break
            time.sleep(0.05)

        task_now = next(t for t in client.get("/api/tasks").json() if t["task_id"] == task_id)
        assert task_now["status"] == "Planning"
        assert "Clarifications:" in task_now["description"]
        assert "Q: Which auth provider?\nA: OAuth2" in task_now["description"]
        assert "Q: What rate limit?\nA: 100 req/min" in task_now["description"]
        assert "Should not duplicate" not in task_now["description"]

        upsert_resp = client.post(
            f"/api/intake/threads/{thread_id}/messages",
            json={
                "content": "",
                "question_answers": [
                    {
                        "question": "Which auth provider?",
                        "answer": "OIDC",
                        "source_message_id": clar_msg["message_id"],
                    }
                ],
            },
        )
        assert upsert_resp.status_code == 200
        upsert_body = upsert_resp.json()
        assert len(upsert_body["updated_source_messages"]) == 1
        assert len(upsert_body["updated_source_messages"][0]["question_answers"]) == 2
        updated_auth = next(
            qa
            for qa in upsert_body["updated_source_messages"][0]["question_answers"]
            if qa["question"] == "Which auth provider?"
        )
        assert updated_auth["answer"] == "OIDC"

        reloaded = client.get(f"/api/intake/threads/{thread_id}").json()["messages"]
        reloaded_clar = next(m for m in reloaded if m["message_id"] == clar_msg["message_id"])
        assert len(reloaded_clar["question_answers"]) == 2
        reloaded_auth = next(
            qa for qa in reloaded_clar["question_answers"] if qa["question"] == "Which auth provider?"
        )
        assert reloaded_auth["answer"] == "OIDC"


def test_task_clarify_structured_question_answers_and_regroom_persistence(tmp_path: Path) -> None:
    import time

    review_calls = 0

    async def runner(container: AgentContainer, prompt: str) -> str:
        nonlocal review_calls
        review_calls += 1
        if review_calls == 1:
            return json.dumps(
                {
                    "readiness": "needs_clarification",
                    "summary": "Needs auth and DB details",
                    "refined_spec": "Initial spec",
                    "acceptance_criteria": ["AC1"],
                    "target_paths": ["src/dagger/server.py"],
                    "questions": ["Which auth?", "Which DB?"],
                    "missing_requirements": ["auth", "db"],
                }
            )
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "Ready after clarification",
                "refined_spec": "OAuth2 + SQLite WAL",
                "acceptance_criteria": ["AC1", "AC2"],
                "target_paths": ["src/dagger/server.py"],
                "questions": [],
                "missing_requirements": [],
            }
        )

    orch = FakeOrchestrator(runner)
    app = create_app(
        tmp_path / "dagger.sqlite3",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )

    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        app.state.orchestrator = orch
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet",
                active=True,
            ),
        )
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet", healthy=True, is_llm=True),
        )
        create_resp = client.post(
            "/api/tasks",
            json={
                "title": "Build auth",
                "description": "Original task description.",
                "auto_promote": True,
                "auto_groom": True,
            },
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["task_id"]

        # Wait for initial groom -> needs_clarification
        deadline = time.time() + 5.0
        while time.time() < deadline:
            t = next(item for item in client.get("/api/tasks").json() if item["task_id"] == task_id)
            if t["readiness"] == "needs_clarification":
                break
            time.sleep(0.05)
        assert (
            next(item for item in client.get("/api/tasks").json() if item["task_id"] == task_id)["readiness"]
            == "needs_clarification"
        )

        # Empty payload -> 422
        empty_resp = client.post(f"/api/tasks/{task_id}/clarify", json={})
        assert empty_resp.status_code == 422

        # Structured question_answers + note
        clar_resp = client.post(
            f"/api/tasks/{task_id}/clarify",
            json={
                "question_answers": [
                    {"question": "Which auth?", "answer": "OAuth2"},
                    {"question": "Which DB?", "answer": "SQLite"},
                ],
                "note": "Keep it simple",
            },
        )
        assert clar_resp.status_code == 200
        clar_task = clar_resp.json()
        assert clar_task["description"].startswith("Original task description.")
        assert "Clarifications:" in clar_task["description"]
        assert "Q: Which auth?\nA: OAuth2" in clar_task["description"]
        assert "Q: Which DB?\nA: SQLite" in clar_task["description"]
        assert "Note: Keep it simple" in clar_task["description"]
        assert len(clar_task["backlog_review"]["answered_questions"]) == 2

        # Wait for re-groom -> ready -> auto-promoted to Planning
        deadline = time.time() + 5.0
        while time.time() < deadline:
            t = next(item for item in client.get("/api/tasks").json() if item["task_id"] == task_id)
            if t["status"] == "Planning":
                break
            time.sleep(0.05)

        final_task = next(item for item in client.get("/api/tasks").json() if item["task_id"] == task_id)
        assert final_task["status"] == "Planning"
        assert final_task["readiness"] == "ready"
        assert final_task["backlog_review"]["auto_promoted"] is True
        # answered_questions must survive re-grooming
        assert len(final_task["backlog_review"]["answered_questions"]) == 2
        assert {qa["question"]: qa["answer"] for qa in final_task["backlog_review"]["answered_questions"]} == {
            "Which auth?": "OAuth2",
            "Which DB?": "SQLite",
        }


def test_patch_task_title_description_vs_auto_promote(tmp_path: Path) -> None:
    import time

    review_calls = 0

    async def runner(container: AgentContainer, prompt: str) -> str:
        nonlocal review_calls
        review_calls += 1
        return json.dumps(
            {
                "readiness": "ready",
                "summary": "Ready",
                "refined_spec": "Spec",
                "acceptance_criteria": ["AC1"],
                "target_paths": [],
                "questions": [],
                "missing_requirements": [],
            }
        )

    orch = FakeOrchestrator(runner)
    app = create_app(
        tmp_path / "dagger.sqlite3",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )

    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        app.state.orchestrator = orch
        client.portal.call(
            app.state.db.upsert_container,
            AgentContainer(
                container_id="c-claude",
                name="Claude",
                role="planner",
                provider="claude",
                model="claude-sonnet",
                active=True,
            ),
        )
        client.portal.call(
            app.state.db.upsert_capability,
            EndpointCapability(provider="claude", model_name="claude-sonnet", healthy=True, is_llm=True),
        )
        create_resp = client.post(
            "/api/tasks",
            json={
                "title": "Task A",
                "description": "Desc A",
                "auto_promote": False,
                "auto_groom": True,
            },
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["task_id"]

        deadline = time.time() + 5.0
        while time.time() < deadline:
            t = next(item for item in client.get("/api/tasks").json() if item["task_id"] == task_id)
            if t["readiness"] == "ready":
                break
            time.sleep(0.05)
        assert review_calls == 1

        # Toggling auto_promote alone should NOT reset readiness or re-groom
        patch_ap = client.patch(f"/api/tasks/{task_id}", json={"auto_promote": True})
        assert patch_ap.status_code == 200
        assert patch_ap.json()["readiness"] == "ready"
        time.sleep(0.1)
        assert review_calls == 1

        # Editing title/description in Backlog resets readiness and triggers re-groom
        patch_desc = client.patch(f"/api/tasks/{task_id}", json={"description": "Updated Desc A"})
        assert patch_desc.status_code == 200
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if review_calls >= 2:
                break
            time.sleep(0.05)
        assert review_calls >= 2


def test_backlog_review_backward_compatibility_and_clarify_upsert_and_status_guards(tmp_path: Path) -> None:
    from dagger.schema import BacklogReview, KanbanTask

    legacy_review = BacklogReview.model_validate(
        {
            "readiness": "needs_clarification",
            "summary": "Legacy row",
            "questions": ["Which auth?"],
        }
    )
    assert legacy_review.answered_questions == []

    app = create_app(
        tmp_path / "dagger.sqlite3",
        container_dir=tmp_path / "containers",
        project=tmp_path,
    )
    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        # 404 on missing task
        assert client.post("/api/tasks/missing-id/clarify", json={"answer": "hi"}).status_code == 404

        # Create Backlog task and test upsert without duplicates on re-answer
        t_id = client.post(
            "/api/tasks",
            json={"title": "Upsert test", "description": "Desc", "auto_groom": False},
        ).json()["task_id"]

        r1 = client.post(
            f"/api/tasks/{t_id}/clarify",
            json={"question_answers": [{"question": "Which auth?", "answer": "JWT"}]},
        )
        assert r1.status_code == 200
        assert len(r1.json()["backlog_review"]["answered_questions"]) == 1

        r2 = client.post(
            f"/api/tasks/{t_id}/clarify",
            json={"question_answers": [{"question": "Which auth?", "answer": "OAuth2"}]},
        )
        assert r2.status_code == 200
        aqs = r2.json()["backlog_review"]["answered_questions"]
        assert len(aqs) == 1
        assert aqs[0]["answer"] == "OAuth2"

        # 409 on Planning, Running, DoD Audit, Done
        for status in ("Planning", "Running", "DoD Audit", "Done"):
            client.portal.call(
                app.state.db.upsert_task,
                KanbanTask(task_id=f"t-{status}", title=status, description=status, status=status),
            )
            res = client.post(f"/api/tasks/t-{status}/clarify", json={"answer": "Clarify"})
            assert res.status_code == 409


def test_question_answer_backward_compat_and_pm_agent_fields() -> None:
    from dagger.schema import QuestionAnswer

    legacy = QuestionAnswer(question="Which auth?", answer="OAuth2")
    assert legacy.source == "user"
    assert legacy.evidence is None

    pm_qa = QuestionAnswer(
        question="Where is WAL set?",
        answer="In src/dagger/db.py",
        source="pm_agent",
        evidence="src/dagger/db.py:PRAGMA journal_mode=WAL",
    )
    assert pm_qa.source == "pm_agent"
    assert pm_qa.evidence == "src/dagger/db.py:PRAGMA journal_mode=WAL"


@pytest.mark.asyncio
async def test_project_manager_triage_questions_guardrails(tmp_path: Path) -> None:
    from dagger.agents.project_manager import ProjectManager
    from dagger.schema import KanbanTask

    task = KanbanTask(task_id="t-triage", title="Triage", description="Desc")
    questions = [
        "Valid repo question?",
        "Missing evidence?",
        "Low confidence?",
        "Omitted question?",
    ]

    async def planner(prompt: str) -> str:
        return json.dumps(
            {
                "decisions": [
                    {
                        "question": "Valid repo question?",
                        "answer": "Uses WAL mode",
                        "evidence": "src/dagger/db.py",
                        "confidence": "high",
                        "requires_human": False,
                    },
                    {
                        "question": "Missing evidence?",
                        "answer": "Some answer",
                        "evidence": "   ",
                        "confidence": "high",
                        "requires_human": False,
                    },
                    {
                        "question": "Low confidence?",
                        "answer": "Maybe 10s",
                        "evidence": "src/dagger/server.py",
                        "confidence": "medium",
                        "requires_human": False,
                    },
                ]
            }
        )

    pm = ProjectManager(planner=planner, workspace=tmp_path)
    result = await pm.triage_questions(task, questions)
    assert len(result.resolved_answers) == 1
    assert result.resolved_answers[0].question == "Valid repo question?"
    assert result.resolved_answers[0].source == "pm_agent"
    assert result.resolved_answers[0].evidence == "src/dagger/db.py"
    assert result.resolved_answers[0].answered_at is not None
    assert result.requires_human is True
    assert result.human_questions == [
        "Missing evidence?",
        "Low confidence?",
        "Omitted question?",
    ]

    async def failing_planner(prompt: str) -> str:
        raise RuntimeError("planner failed")

    pm_fail = ProjectManager(planner=failing_planner, workspace=tmp_path)
    fail_result = await pm_fail.triage_questions(task, questions)
    assert fail_result.resolved_answers == []
    assert fail_result.requires_human is True
    assert fail_result.human_questions == questions
