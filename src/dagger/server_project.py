"""FastAPI router for DAGGER Project Discovery, Backlog, Sprints, and Lifecycle Management."""

from __future__ import annotations

import inspect
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, cast

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, ValidationError

from dagger import paths
from dagger.agents.project_discovery import DISCOVERY_TOPICS, ProjectDiscoveryEngine
from dagger.agents.project_planner import MissingMVPCoverageError, ProjectPlannerEngine
from dagger.project_ai import (
    DiscoveryModelResponse,
    PlanningCorrectionResponse,
    PlanningModelResponse,
    ProjectAIExecutionError,
    ProjectAIResponseValidationError,
)
from dagger.project_schema import (
    ChangeRequest,
    DiscoveryAnswerInput,
    KnowledgeItem,
    ProjectAIGenerationProvenance,
    ProjectAIMode,
    ProjectPlanSnapshot,
    ReleaseRecord,
    SchedulingStrategy,
    SprintRecord,
    UserDecisionItem,
    WorkItem,
)
from dagger.project_db import DuplicateProjectWorkspaceError
from dagger.project_security import (
    detect_requirement_contradictions,
    redact_sensitive_text,
    sanitize_imported_content,
    validate_task_title_specificity,
    validate_work_item_graph,
)

_API_AUDIT_ACTOR = "authenticated_api_client"


class SemanticReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str


class SemanticCorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resume_uncertain: bool = False
    retry_failed: bool = False


def create_project_router(
    get_db: Callable[[], Any],
    get_control_plane: Callable[[], Any],
    publish_event: Callable[[dict[str, Any]], Awaitable[None]],
    execute_project_ai: Callable[..., Awaitable[Any]] | None = None,
    schedule_semantic_review: Callable[[str, str], None] | None = None,
    cancel_semantic_review_task: Callable[[str], None] | None = None,
    execute_semantic_correction: Callable[..., Awaitable[Any]] | None = None,
) -> APIRouter:
    router = APIRouter(tags=["projects"])
    discovery = ProjectDiscoveryEngine()

    async def _require_project(project_id: str):
        db = get_db()
        proj = await db.projects.get_project(project_id)
        if proj is None:
            raise HTTPException(status_code=404, detail=f"Project {project_id} not found")
        return db, proj

    async def _require_planning_readiness(db: Any, project: Any):
        questions = await db.projects.list_discovery_questions(project.project_id)
        knowledge = await db.projects.list_knowledge_items(project.project_id)
        decisions = await db.projects.list_decisions(project.project_id, status="pending")
        readiness = discovery.compute_readiness(project, questions, knowledge, decisions)
        if not readiness.ready_for_planning:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Resolve discovery blockers before planning or approving a plan",
                    "blockers": readiness.blockers,
                },
            )
        return readiness

    async def _discovery_context(
        db: Any,
        project: Any,
        questions: list[Any],
        knowledge: list[Any],
        *,
        user_message: Any = None,
        attachments: Any = None,
    ) -> tuple[dict[str, Any], list[str], str]:
        warnings: list[str] = []
        if user_message is not None and not isinstance(user_message, str):
            raise HTTPException(status_code=422, detail="user_message must be a string")
        if isinstance(user_message, str) and len(user_message) > 12000:
            raise HTTPException(status_code=422, detail="user_message must be at most 12000 characters")
        safe_message = ""
        safe_message_body = ""
        if user_message:
            redacted, was_redacted = redact_sensitive_text(user_message)
            if was_redacted:
                warnings.append("Sensitive tokens in user message were redacted.")
            sanitized = sanitize_imported_content(redacted, source_label="user_message")
            safe_message = sanitized["sanitized_text"]
            safe_message_body = sanitized["sanitized_body"]
            warnings.extend(sanitized["warnings"])

        if attachments is None:
            attachments = []
        if not isinstance(attachments, list) or len(attachments) > 10:
            raise HTTPException(status_code=422, detail="attachments must be a list of at most 10 items")
        attachment_context: list[dict[str, Any]] = []
        for attachment in attachments:
            if not isinstance(attachment, dict):
                raise HTTPException(status_code=422, detail="Each attachment must be an object")
            content = attachment.get("content_text")
            if not isinstance(content, str):
                continue
            imported = discovery.import_requirements_document(
                content[:20000],
                filename=str(attachment.get("name") or "attachment")[:200],
            )
            attachment_context.append(
                {
                    "name": imported["filename"],
                    "sanitized_text": imported["sanitized_text"][:12000],
                    "candidate_requirements": imported["candidates"][:30],
                    "warnings": imported["warnings"],
                }
            )
            warnings.extend(imported["warnings"])

        turns = await db.projects.list_discovery_turns(project.project_id)
        decisions = await db.projects.list_decisions(project.project_id)
        readiness = discovery.compute_readiness(project, questions, knowledge, decisions)
        answered_dimensions = {
            question.dimension
            for question in questions
            if question.disposition is not None
        }
        remaining_areas = sorted(
            {
                spec.topic
                for spec in DISCOVERY_TOPICS
                if spec.dimension not in answered_dimensions
            }
        )
        repo_summary: dict[str, Any] | None = None
        if project.workspace_path:
            inspected = discovery.inspect_existing_repo(project.workspace_path)
            repo_summary = {
                "signals": inspected.get("signals", []),
                "scanned_files": inspected.get("scanned_files", [])[:100],
                "documents": inspected.get("documents", []),
                "warnings": inspected.get("warnings", []),
            }

        return (
            {
                "project": {
                    "project_id": project.project_id,
                    "name": project.name,
                    "description": project.description,
                    "experience_level": project.experience_level,
                    "setup_mode": project.setup_mode,
                },
                "user_message": safe_message,
                "previous_turns": [
                    {
                        "turn_index": turn.turn_index,
                        "user_message": turn.user_message,
                        "assistant_summary": turn.assistant_summary,
                        "questions_and_answers": [
                            {
                                "prompt": question.prompt,
                                "answer": question.answer_value,
                                "answer_notes": question.answer_notes,
                                "disposition": question.disposition,
                                "importance": question.importance,
                                "dimension": question.dimension,
                            }
                            for question in turn.questions
                        ],
                    }
                    for turn in turns
                ],
                "readiness": readiness.model_dump(mode="json"),
                "unresolved_questions": [
                    question.model_dump(mode="json")
                    for question in questions
                    if question.disposition not in {"answered", "recommended_accepted"}
                ],
                "confirmed_requirements": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.validation_status == "approved" and item.provenance != "rejected"
                ],
                "proposed_knowledge": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.validation_status == "needs_review"
                ],
                "constraints": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.kind in {"constraint", "nfr"}
                    and item.validation_status != "rejected"
                ],
                "outstanding_assumptions": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.kind == "assumption"
                    and item.validation_status != "rejected"
                ],
                "existing_decisions": [decision.model_dump(mode="json") for decision in decisions],
                "unresolved_contradictions": detect_requirement_contradictions(
                    [item.model_dump(mode="json") for item in knowledge]
                ),
                "attachments": attachment_context,
                "repository_summary": repo_summary,
                "remaining_discovery_coverage": remaining_areas,
                "response_constraints": {
                    "contradiction_references": (
                        "Only reference existing knowledge ref_code values in the supplied context; "
                        "do not invent references. Return no contradiction when references are unknown."
                    ),
                    "questions": (
                        "Prioritize unresolved blocking questions, findings, and decisions. "
                        "Ask focused follow-up questions without repeating earlier prompts verbatim. "
                        "Explain when the user must edit an earlier answer or review a finding; "
                        "do not claim a blocker has been resolved without persisted evidence."
                    ),
                },
            },
            warnings,
            safe_message_body,
        )

    def _provider_failure_detail(exc: Exception) -> str:
        """Say why each attempt failed. Attempt reasons are fixed, redacted strings."""
        if not isinstance(exc, ProjectAIExecutionError):
            return ""
        attempts = exc.provenance.attempts if exc.provenance else []
        if attempts:
            return " " + "; ".join(f"{item.provider_id}: {item.reason}" for item in attempts) + "."
        return f" {str(exc).rstrip('.')}."

    async def _record_ai_failure(db: Any, project_id: str, operation: str, exc: Exception) -> None:
        provenance = getattr(exc, "provenance", None)
        await db.projects.record_audit_event(
            project_id,
            "dagger_project_ai",
            "PROJECT_AI_EXECUTION_FAILED",
            f"{operation} model execution failed",
            {
                "operation": operation,
                "error": str(exc),
                "provenance": provenance.model_dump(mode="json") if provenance else None,
            },
        )

    # ------------------------------------------------------------------
    # Projects & Setup
    # ------------------------------------------------------------------

    @router.get("/api/projects")
    async def list_projects(request: Request):
        db = get_db()
        projects = await db.projects.list_projects()
        identity_store = getattr(request.app.state, "identity_store", None)
        principal = getattr(request.state, "principal", None)
        if identity_store is None or principal is None:
            return projects
        allowed_ids = set(await identity_store.project_ids_for(principal))
        return [project for project in projects if project.project_id in allowed_ids]

    @router.post("/api/projects", status_code=201)
    async def create_project(payload: dict[str, Any], request: Request):
        db = get_db()
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        setup_mode = str(payload.get("setup_mode") or "guided_discovery")
        description = str(payload.get("description") or "")
        workspace_path = str(payload.get("workspace_path") or "")
        if workspace_path:
            selected_workspace = Path(workspace_path).expanduser().resolve()
            if not selected_workspace.is_dir():
                raise HTTPException(
                    status_code=422,
                    detail=f"Selected workspace directory does not exist: {selected_workspace}",
                )
            try:
                workspace_path = str(paths.resolve_project(selected_workspace))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        experience_level = str(payload.get("experience_level") or "intermediate")
        scheduling_strategy = str(payload.get("scheduling_strategy") or "milestone_based")
        ai_mode = payload.get("ai_mode")
        if ai_mode is None:
            ai_mode = "MANUAL" if setup_mode == "manual_planning" else "AI_DRIVEN"
        if ai_mode not in {"AI_DRIVEN", "ASSISTED_TEMPLATE", "MANUAL"}:
            raise HTTPException(status_code=422, detail="Invalid ai_mode")
        if scheduling_strategy not in {
            "milestone_based",
            "time_based",
            "resource_capacity_based",
            "continuous_delivery",
            "manual_progression",
        }:
            raise HTTPException(status_code=422, detail="Invalid scheduling_strategy")

        try:
            project, setup_session, setup_task = await db.projects.create_project(
                name=name,
                description=description,
                workspace_path=workspace_path,
                setup_mode=setup_mode,
                ai_mode=cast(ProjectAIMode, ai_mode),
                experience_level=experience_level,
                scheduling_strategy=cast(SchedulingStrategy, scheduling_strategy),
                deployment_profile=getattr(
                    request.app.state, "deployment_profile", "PERSONAL_LOCAL"
                ),
                create_setup=True,
            )
        except DuplicateProjectWorkspaceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        identity_store = getattr(request.app.state, "identity_store", None)
        principal = getattr(request.state, "principal", None)
        if identity_store is not None and principal is not None:
            try:
                await identity_store.attach_new_project_owner(project.project_id, principal)
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc

        requirements_text = payload.get("requirements_text") or payload.get("requirements_doc")
        if setup_mode == "import_existing" and workspace_path:
            repo_info = discovery.inspect_existing_repo(workspace_path)
            if setup_session is not None:
                repo_info.pop("documents", None)
                await db.projects.record_audit_event(
                    project.project_id, "system", "REPO_INSPECTED", "Read-only repository inspection", repo_info
                )
        elif setup_mode == "import_requirements" and requirements_text:
            imp = discovery.import_requirements_document(
                str(requirements_text),
                filename=str(payload.get("requirements_filename") or "requirements.md"),
            )
            for idx, cand in enumerate(imp.get("candidates") or [], start=1):
                ki = KnowledgeItem(
                    project_id=project.project_id,
                    ref_code=f"REQ-{idx:03d}",
                    kind=cand.get("kind", "requirement"),
                    title=cand["title"],
                    description=cand["description"],
                    provenance=cand.get("provenance", "user_explicit"),
                    validation_status="draft",
                )
                await db.projects.upsert_knowledge_item(ki)
        elif (
            setup_mode == "guided_discovery"
            and setup_session is not None
            and ai_mode == "ASSISTED_TEMPLATE"
        ):
            turn, extracted, _ = discovery.generate_next_turn(
                project, [], [], session_id=setup_session.session_id, user_message=description or None
            )
            turn = turn.model_copy(
                update={
                    "generation_provenance": ProjectAIGenerationProvenance(
                        mode="ASSISTED_TEMPLATE",
                        operation="discovery",
                        source="deterministic_template",
                    )
                }
            )
            await db.projects.save_discovery_turn(turn)
            for ki in extracted:
                await db.projects.upsert_knowledge_item(ki)

        await publish_event({"type": "project_updated", "project_id": project.project_id})
        if setup_task is not None:
            await publish_event({"type": "task_updated", "task_id": setup_task.task_id})
        return {"project": project, "setup_session": setup_session, "setup_task": setup_task}

    @router.get("/api/projects/{project_id}")
    async def get_project(project_id: str):
        _, proj = await _require_project(project_id)
        return proj

    @router.get("/api/projects/{project_id}/overview")
    async def get_project_overview(project_id: str):
        db, proj = await _require_project(project_id)
        overview = await db.projects.get_overview(project_id)
        questions = await db.projects.list_discovery_questions(project_id)
        knowledge = await db.projects.list_knowledge_items(project_id)
        decisions = await db.projects.list_decisions(project_id, status="pending")
        readiness = discovery.compute_readiness(proj, questions, knowledge, decisions)
        if overview is not None:
            overview = overview.model_copy(update={"readiness": readiness})
        return overview

    @router.post("/api/projects/{project_id}/setup/reopen")
    async def reopen_setup(project_id: str, payload: dict[str, Any] | None = None):
        db, _ = await _require_project(project_id)
        if await db.projects.get_active_setup(project_id) is not None:
            raise HTTPException(status_code=409, detail="Active setup session already exists")
        try:
            session = await db.projects.create_or_reopen_setup(project_id, reopen=True)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        reason = str((payload or {}).get("reason") or "Reopened by user")
        await db.projects.record_audit_event(project_id, "user", "SETUP_REOPENED", reason)
        await publish_event({"type": "project_updated", "project_id": project_id})
        return session

    @router.patch("/api/projects/{project_id}/setup")
    async def update_setup_status(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        status = str(payload.get("status") or "").strip()
        if not status:
            raise HTTPException(status_code=422, detail="status is required")
        try:
            session = await db.projects.update_setup_status(project_id, status)  # type: ignore[arg-type]
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await publish_event({"type": "project_updated", "project_id": project_id})
        return session

    # ------------------------------------------------------------------
    # Discovery & Readiness
    # ------------------------------------------------------------------

    @router.get("/api/projects/{project_id}/discovery")
    async def get_discovery(project_id: str):
        db, proj = await _require_project(project_id)
        setup = await db.projects.get_active_setup(project_id)
        turns = await db.projects.list_discovery_turns(project_id)
        questions = await db.projects.list_discovery_questions(project_id)
        knowledge = await db.projects.list_knowledge_items(project_id)
        decisions = await db.projects.list_decisions(project_id, status="pending")
        readiness = discovery.compute_readiness(proj, questions, knowledge, decisions)
        return {
            "project": proj,
            "setup_session": setup,
            "turns": turns,
            "questions": questions,
            "readiness": readiness,
        }

    @router.post("/api/projects/{project_id}/discovery/turns")
    async def start_discovery_turn(project_id: str, payload: dict[str, Any] | None = None):
        db, proj = await _require_project(project_id)
        if proj.ai_mode == "MANUAL":
            raise HTTPException(
                status_code=409,
                detail="Manual mode does not generate discovery questions; add project knowledge directly.",
            )
        setup = await db.projects.get_active_setup(project_id)
        session_id = setup.session_id if setup else f"session-{project_id}"
        questions = await db.projects.list_discovery_questions(project_id)
        existing_turns = await db.projects.list_discovery_turns(project_id)
        next_turn_index = max(
            max((question.turn_index for question in questions), default=0),
            max((turn.turn_index for turn in existing_turns), default=0),
        ) + 1
        knowledge = await db.projects.list_knowledge_items(project_id)
        body = payload or {}
        if proj.ai_mode == "ASSISTED_TEMPLATE":
            turn, extracted, warnings = discovery.generate_next_turn(
                proj,
                questions,
                knowledge,
                session_id=session_id,
                user_message=body.get("user_message"),
                attachments=body.get("attachments"),
                dynamic_control_plane=get_control_plane(),
                next_turn_index=next_turn_index,
            )
            turn = turn.model_copy(
                update={
                    "generation_provenance": ProjectAIGenerationProvenance(
                        mode="ASSISTED_TEMPLATE",
                        operation="discovery",
                        source="deterministic_template",
                    )
                }
            )
            turn = await db.projects.save_discovery_turn(turn)
            for item in extracted:
                await db.projects.upsert_knowledge_item(item)
            outstanding_blockers: list[str] = []
        else:
            if execute_project_ai is None:
                exc = ProjectAIExecutionError("Project AI executor is unavailable")
                await _record_ai_failure(db, project_id, "discovery", exc)
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            context, warnings, safe_message_body = await _discovery_context(
                db,
                proj,
                questions,
                knowledge,
                user_message=body.get("user_message"),
                attachments=body.get("attachments"),
            )
            existing_prompts = {question.prompt.strip().casefold() for question in questions}
            known_refs = {item.ref_code for item in knowledge if item.validation_status != "rejected"}

            async def validate_discovery_response(value: BaseModel) -> None:
                proposal = DiscoveryModelResponse.model_validate(value)
                prompts = [question.prompt.strip().casefold() for question in proposal.questions]
                if len(prompts) != len(set(prompts)) or existing_prompts.intersection(prompts):
                    raise ProjectAIResponseValidationError("questions", "duplicate_questions")
                if any(
                    not set(item.references).issubset(known_refs)
                    for item in proposal.identified_contradictions
                ):
                    raise ProjectAIResponseValidationError("identified_contradictions", "unknown_reference")
                if any(item.kind != "assumption" for item in proposal.proposed_assumptions):
                    raise ProjectAIResponseValidationError("proposed_assumptions", "invalid_assumption")

            try:
                execution = await execute_project_ai(
                    project_id=project_id,
                    operation="discovery",
                    role="researcher",
                    structured_context=context,
                    response_schema=DiscoveryModelResponse,
                    validate_response=validate_discovery_response,
                    permitted_tools=[],
                    assignment_constraints={"max_attempts": 2, "data_classification": "internal"},
                )
                response = DiscoveryModelResponse.model_validate(execution.response)
                provenance = ProjectAIGenerationProvenance.model_validate(execution.provenance)
                if (
                    provenance.mode != "AI_DRIVEN"
                    or provenance.operation != "discovery"
                    or provenance.source != "provider_model"
                    or not provenance.execution_id
                    or not provenance.provider_id
                    or not provenance.model
                    or not provenance.assignment_id
                ):
                    raise ValueError("AI discovery response lacks successful provider provenance")
            except Exception as exc:
                await _record_ai_failure(db, project_id, "discovery", exc)
                raise HTTPException(
                    status_code=503,
                    detail="AI-driven discovery failed; no template fallback was used." + _provider_failure_detail(exc),
                ) from exc

            new_prompts = [question.prompt.strip().casefold() for question in response.questions]
            if len(new_prompts) != len(set(new_prompts)) or existing_prompts.intersection(new_prompts):
                await _record_ai_failure(
                    db, project_id, "discovery",
                    ProjectAIExecutionError("Duplicate discovery questions", provenance),
                )
                raise HTTPException(
                    status_code=502,
                    detail="AI discovery returned duplicate questions; no results were saved.",
                )
            for contradiction in response.identified_contradictions:
                if not set(contradiction.references).issubset(known_refs):
                    await _record_ai_failure(
                        db, project_id, "discovery",
                        ProjectAIExecutionError("Unknown contradiction references", provenance),
                    )
                    raise HTTPException(
                        status_code=502,
                        detail="AI discovery returned a contradiction with unknown requirement references.",
                    )

            for proposal in response.proposed_assumptions:
                if proposal.kind != "assumption":
                    await _record_ai_failure(
                        db, project_id, "discovery",
                        ProjectAIExecutionError("Invalid assumption kind", provenance),
                    )
                    raise HTTPException(
                        status_code=502,
                        detail="AI discovery returned a non-assumption in proposed_assumptions.",
                    )
            has_proposals = bool(
                response.extracted_requirements
                or response.proposed_assumptions
                or response.identified_contradictions
            )
            first_ref = await db.projects.next_ref_code(project_id, "REQ") if has_proposals else None
            decisions = await db.projects.list_decisions(project_id)
            turn, extracted, engine_warnings = discovery.generate_next_turn(
                proj,
                session_id=session_id,
                existing_questions=questions,
                knowledge_items=knowledge,
                model_response=response,
                first_knowledge_ref_code=first_ref,
                generation_provenance=provenance,
                decisions=decisions,
                next_turn_index=next_turn_index,
            )
            turn = turn.model_copy(update={"user_message": safe_message_body})
            warnings.extend(engine_warnings)
            turn = await db.projects.save_discovery_turn(turn)
            for item in extracted:
                await db.projects.upsert_knowledge_item(item)
            outstanding_blockers = response.outstanding_blockers
            await db.projects.record_audit_event(
                project_id,
                "dagger_project_ai",
                "PROJECT_AI_EXECUTED",
                "AI-driven discovery completed",
                {
                    "operation": "discovery",
                    "turn_id": turn.turn_id,
                    "knowledge_ids": [item.knowledge_id for item in extracted],
                    "provenance": provenance.model_dump(mode="json"),
                },
            )
        await publish_event({"type": "project_updated", "project_id": project_id})
        return {
            "turn": turn,
            "extracted_knowledge": extracted,
            "warnings": warnings,
            "outstanding_blockers": outstanding_blockers,
        }

    @router.post("/api/projects/{project_id}/discovery/answers")
    async def submit_discovery_answers(project_id: str, payload: dict[str, Any]):
        db, proj = await _require_project(project_id)
        raw_answers = payload.get("answers") or []
        answers = [DiscoveryAnswerInput.model_validate(a) for a in raw_answers]
        questions = await db.projects.list_discovery_questions(project_id)
        knowledge = await db.projects.list_knowledge_items(project_id)
        result = discovery.process_answers(proj, questions, knowledge, answers)
        sanitized_answers = [
            DiscoveryAnswerInput(
                question_id=question.question_id,
                disposition=question.disposition or "answered",
                answer_value=question.answer_value,
                answer_notes=question.answer_notes,
                delegated_to=question.delegated_to,
            )
            for question in result["updated_questions"]
        ]
        await db.projects.submit_discovery_answers(project_id, sanitized_answers)
        for ki in result["upserted_knowledge"]:
            await db.projects.upsert_knowledge_item(ki)
        updated_q = await db.projects.list_discovery_questions(project_id)
        updated_k = await db.projects.list_knowledge_items(project_id)
        decisions = await db.projects.list_decisions(project_id, status="pending")
        readiness = discovery.compute_readiness(proj, updated_q, updated_k, decisions)
        await publish_event({"type": "project_updated", "project_id": project_id})
        return {
            "questions": result["updated_questions"],
            "knowledge_items": result["upserted_knowledge"],
            "invalidations": result["invalidations"],
            "contradictions": result["contradictions"],
            "readiness": readiness,
            "warnings": result["warnings"],
        }

    @router.patch("/api/projects/{project_id}/discovery/questions/{question_id}")
    async def edit_discovery_answer(project_id: str, question_id: str, payload: dict[str, Any]):
        db, proj = await _require_project(project_id)
        ans = DiscoveryAnswerInput.model_validate({**payload, "question_id": question_id})
        questions = await db.projects.list_discovery_questions(project_id)
        knowledge = await db.projects.list_knowledge_items(project_id)
        result = discovery.process_answers(proj, questions, knowledge, [ans])
        if not result["updated_questions"]:
            raise HTTPException(status_code=404, detail="DiscoveryQuestion not found")
        question = result["updated_questions"][0]
        sanitized_answer = DiscoveryAnswerInput(
            question_id=question.question_id,
            disposition=question.disposition or "answered",
            answer_value=question.answer_value,
            answer_notes=question.answer_notes,
            delegated_to=question.delegated_to,
        )
        inv_q_ids = [
            qid for inv in result["invalidations"] for qid in inv.affected_question_ids
        ]
        edited, invalidated = await db.projects.edit_discovery_answer(
            project_id, question_id, sanitized_answer, invalidate_question_ids=inv_q_ids
        )
        for ki in result["upserted_knowledge"]:
            await db.projects.upsert_knowledge_item(ki)
        updated_q = await db.projects.list_discovery_questions(project_id)
        updated_k = await db.projects.list_knowledge_items(project_id)
        decisions = await db.projects.list_decisions(project_id, status="pending")
        readiness = discovery.compute_readiness(proj, updated_q, updated_k, decisions)
        return {
            "question": edited,
            "invalidated_questions": invalidated,
            "invalidations": result["invalidations"],
            "readiness": readiness,
        }

    @router.get("/api/projects/{project_id}/readiness")
    async def get_readiness(project_id: str):
        db, proj = await _require_project(project_id)
        questions = await db.projects.list_discovery_questions(project_id)
        knowledge = await db.projects.list_knowledge_items(project_id)
        decisions = await db.projects.list_decisions(project_id, status="pending")
        return discovery.compute_readiness(proj, questions, knowledge, decisions)

    @router.post("/api/projects/{project_id}/readiness/approve-assumptions")
    async def approve_assumptions(project_id: str, payload: dict[str, Any]):
        db, proj = await _require_project(project_id)
        item_ids = set(payload.get("item_ids") or payload.get("knowledge_ids") or [])
        items = await db.projects.list_knowledge_items(project_id)
        updated: list[KnowledgeItem] = []
        for item in items:
            if not item_ids or item.knowledge_id in item_ids:
                if item.provenance in ("working_assumption", "ai_recommendation"):
                    upd = item.model_copy(
                        update={
                            "provenance": "user_approved_recommendation",
                            "validation_status": "approved",
                        }
                    )
                    updated.append(await db.projects.upsert_knowledge_item(upd))
        await db.projects.record_audit_event(
            project_id, "user", "ASSUMPTIONS_APPROVED", f"Approved {len(updated)} assumptions"
        )
        questions = await db.projects.list_discovery_questions(project_id)
        updated_items = await db.projects.list_knowledge_items(project_id)
        decisions = await db.projects.list_decisions(project_id, status="pending")
        return discovery.compute_readiness(proj, questions, updated_items, decisions)

    # ------------------------------------------------------------------
    # Knowledge Model
    # ------------------------------------------------------------------

    @router.get("/api/projects/{project_id}/knowledge")
    async def list_knowledge(project_id: str, kind: str | None = Query(None)):
        db, _ = await _require_project(project_id)
        return await db.projects.list_knowledge_items(project_id, kind=kind)

    @router.post("/api/projects/{project_id}/knowledge", status_code=201)
    async def create_knowledge(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        if "knowledge_id" in payload or "project_id" in payload:
            raise HTTPException(
                status_code=422, detail="KnowledgeItem identity is assigned by the server"
            )
        ref_code = payload.get("ref_code") or await db.projects.next_ref_code(project_id, "REQ")
        try:
            item = KnowledgeItem.model_validate(
                {**payload, "project_id": project_id, "ref_code": ref_code}
            )
            return await db.projects.upsert_knowledge_item(item)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.patch("/api/projects/{project_id}/knowledge/{item_id}")
    async def update_knowledge(project_id: str, item_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        items = await db.projects.list_knowledge_items(project_id)
        existing = next((i for i in items if i.knowledge_id == item_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail="KnowledgeItem not found")
        if set(payload) & {"knowledge_id", "project_id"}:
            raise HTTPException(status_code=422, detail="KnowledgeItem identity cannot be changed")
        try:
            merged = KnowledgeItem.model_validate({**existing.model_dump(), **payload})
            return await db.projects.upsert_knowledge_item(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/projects/{project_id}/knowledge/contradictions")
    async def check_contradictions(project_id: str):
        db, _ = await _require_project(project_id)
        items = await db.projects.list_knowledge_items(project_id)
        return {"contradictions": detect_requirement_contradictions([i.model_dump() for i in items])}

    # ------------------------------------------------------------------
    # Planning & Immutable Versions (3-Gate Governance)
    # ------------------------------------------------------------------

    @router.post("/api/projects/{project_id}/plans/generate")
    async def generate_plan(project_id: str, payload: dict[str, Any] | None = None):
        db, proj = await _require_project(project_id)
        if proj.ai_mode == "MANUAL":
            raise HTTPException(
                status_code=409,
                detail="Manual mode does not generate plans; manage knowledge, backlog items, releases, and sprints directly.",
            )
        questions = await db.projects.list_discovery_questions(project_id)
        knowledge = await db.projects.list_knowledge_items(project_id)
        readiness = await _require_planning_readiness(db, proj)
        planner = ProjectPlannerEngine()
        strategy = str((payload or {}).get("strategy") or proj.scheduling_strategy)
        allowed_strategies = {
            "milestone_based",
            "time_based",
            "resource_capacity_based",
            "continuous_delivery",
            "manual_progression",
        }
        if strategy not in allowed_strategies:
            raise HTTPException(status_code=422, detail="Invalid scheduling strategy")

        if proj.ai_mode == "ASSISTED_TEMPLATE":
            snapshot, releases, sprints, work_items = planner.generate_plan_snapshot(
                proj,
                knowledge,
                questions,
                readiness,
                dynamic_control_plane=get_control_plane(),
                strategy=strategy,  # type: ignore[arg-type]
            )
            provenance = ProjectAIGenerationProvenance(
                mode="ASSISTED_TEMPLATE",
                operation="planning",
                source="deterministic_template",
            )
        else:
            if execute_project_ai is None:
                exc = ProjectAIExecutionError("Project AI executor is unavailable")
                await _record_ai_failure(db, project_id, "planning", exc)
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            turns = await db.projects.list_discovery_turns(project_id)
            decisions = await db.projects.list_decisions(project_id)
            repo_summary: dict[str, Any] | None = None
            if proj.workspace_path:
                inspected = discovery.inspect_existing_repo(proj.workspace_path)
                repo_summary = {
                    "signals": inspected.get("signals", []),
                    "scanned_files": inspected.get("scanned_files", [])[:100],
                    "documents": inspected.get("documents", []),
                    "warnings": inspected.get("warnings", []),
                }
            context = {
                "project": {
                    "project_id": proj.project_id,
                    "name": proj.name,
                    "description": proj.description,
                    "experience_level": proj.experience_level,
                    "setup_mode": proj.setup_mode,
                    "scheduling_strategy": strategy,
                },
                "readiness": readiness.model_dump(mode="json"),
                "approved_requirements": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.validation_status == "approved" and item.provenance != "rejected"
                    and item.kind in {"requirement", "nfr", "acceptance_criterion"}
                ],
                "approved_project_knowledge": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.validation_status == "approved" and item.provenance != "rejected"
                ],
                "unapproved_recommendations_and_assumptions": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.validation_status == "needs_review"
                    or item.provenance in {"working_assumption", "ai_recommendation"}
                ],
                "constraints": [
                    item.model_dump(mode="json")
                    for item in knowledge
                    if item.kind in {"constraint", "nfr"}
                    and item.validation_status != "rejected"
                ],
                "previous_conversation": [
                    {
                        "turn_index": turn.turn_index,
                        "assistant_summary": turn.assistant_summary,
                        "questions_and_answers": [
                            {
                                "prompt": question.prompt,
                                "answer": question.answer_value,
                                "answer_notes": question.answer_notes,
                                "disposition": question.disposition,
                            }
                            for question in turn.questions
                        ],
                    }
                    for turn in turns
                ],
                "existing_decisions": [decision.model_dump(mode="json") for decision in decisions],
                "unresolved_contradictions": detect_requirement_contradictions(
                    [item.model_dump(mode="json") for item in knowledge]
                ),
                "repository_summary": repo_summary,
                "planning_constraints": {
                    "use_approved_requirements_for_traceability": True,
                    "valid_requirement_references": [
                        item.ref_code
                        for item in knowledge
                        if item.validation_status == "approved" and item.provenance != "rejected"
                    ],
                    "reference_instruction": (
                        "Every related_requirements entry must exactly match a value in "
                        "valid_requirement_references. Do not invent references."
                    ),
                    "all_generated_records_are_drafts": True,
                    "metered_apis_and_paid_consumption_disabled": True,
                    "development_execution_authorized": False,
                },
            }

            async def validate_plan_response(value: BaseModel) -> None:
                proposal = PlanningModelResponse.model_validate(value)
                first_ref = await db.projects.next_ref_code(project_id, "WI")
                try:
                    planner.materialize_ai_plan(
                        proj, proposal, knowledge, questions,
                        strategy=strategy,  # type: ignore[arg-type]
                        first_work_item_ref=first_ref,
                        dynamic_control_plane=get_control_plane(),
                    )
                except MissingMVPCoverageError as exc:
                    missing_refs = set(exc.uncovered_refs)
                    raise ProjectAIResponseValidationError(
                        "related_requirements",
                        "missing_mvp_coverage",
                        missing_requirements=[
                            {
                                "ref_code": item.ref_code,
                                "title": item.title,
                                "description": item.description,
                            }
                            for item in knowledge
                            if item.ref_code in missing_refs
                            and item.validation_status == "approved"
                            and item.provenance != "rejected"
                        ],
                    ) from None
                except ValueError as exc:
                    if "references an unapproved requirement" in str(exc):
                        raise ProjectAIResponseValidationError(
                            "related_requirements", "unapproved_reference"
                        ) from None
                    raise ProjectAIResponseValidationError(
                        "plan", "invalid_plan_relationship"
                    ) from None

            def build_plan_correction_context(value: BaseModel) -> dict[str, Any]:
                proposal = PlanningModelResponse.model_validate(value)
                return {
                    "existing_work_item_keys": [item.key for item in proposal.work_items],
                    "sprints": [
                        {"key": sprint.key, "release_key": sprint.release_key}
                        for sprint in proposal.sprints
                    ],
                }

            def merge_plan_correction(
                candidate: BaseModel,
                correction: BaseModel,
                failure: ProjectAIResponseValidationError,
            ) -> PlanningModelResponse:
                proposal = PlanningModelResponse.model_validate(candidate).model_copy(deep=True)
                patch = PlanningCorrectionResponse.model_validate(correction)
                missing = {item["ref_code"] for item in failure.missing_requirements}
                keys = {item.key for item in proposal.work_items}
                sprints = {sprint.key: sprint for sprint in proposal.sprints}
                for item in patch.work_items:
                    references = set(item.related_requirements)
                    if (
                        item.key in keys
                        or item.sprint_key not in sprints
                        or not references
                        or not references.issubset(missing)
                    ):
                        raise ProjectAIResponseValidationError(
                            "work_items", "invalid_correction"
                        )
                    keys.add(item.key)
                    proposal.work_items.append(item)
                    sprints[item.sprint_key].work_item_keys.append(item.key)
                return proposal

            try:
                execution = await execute_project_ai(
                    project_id=project_id,
                    operation="planning",
                    role="project_manager",
                    structured_context=context,
                    response_schema=PlanningModelResponse,
                    validate_response=validate_plan_response,
                    correction_schema=PlanningCorrectionResponse,
                    build_correction_context=build_plan_correction_context,
                    merge_correction=merge_plan_correction,
                    permitted_tools=[],
                    assignment_constraints={"max_attempts": 2, "data_classification": "internal"},
                )
                response = PlanningModelResponse.model_validate(execution.response)
                provenance = ProjectAIGenerationProvenance.model_validate(execution.provenance)
                if (
                    provenance.mode != "AI_DRIVEN"
                    or provenance.operation != "planning"
                    or provenance.source != "provider_model"
                    or not provenance.execution_id
                    or not provenance.provider_id
                    or not provenance.model
                    or not provenance.assignment_id
                ):
                    raise ValueError("AI plan response lacks successful provider provenance")
                first_ref = await db.projects.next_ref_code(project_id, "WI")
                snapshot, releases, sprints, work_items = planner.materialize_ai_plan(
                    proj,
                    response,
                    knowledge,
                    questions,
                    strategy=strategy,  # type: ignore[arg-type]
                    first_work_item_ref=first_ref,
                    dynamic_control_plane=get_control_plane(),
                )
            except Exception as exc:
                await _record_ai_failure(db, project_id, "planning", exc)
                detail = "AI-driven planning failed; no template fallback was used." + _provider_failure_detail(exc)
                if (
                    isinstance(exc, ProjectAIExecutionError)
                    and exc.provenance is not None
                    and exc.provenance.attempts
                ):
                    approved_refs = {
                        item.ref_code for item in knowledge
                        if item.validation_status == "approved" and item.provenance != "rejected"
                    }
                    missing_refs = sorted({
                        ref
                        for error in exc.provenance.attempts[-1].validation_errors
                        if error.category == "missing_mvp_coverage"
                        for ref in error.requirement_refs
                        if ref in approved_refs
                    })
                    if missing_refs:
                        detail += f" Missing approved requirement coverage: {', '.join(missing_refs)}."
                raise HTTPException(
                    status_code=503,
                    detail=detail,
                ) from exc

        try:
            plan = await db.projects.create_plan_bundle(
                project_id,
                snapshot,
                releases=releases,
                sprints=sprints,
                work_items=work_items,
                generation_provenance=provenance,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if proj.ai_mode == "AI_DRIVEN":
            await db.projects.record_audit_event(
                project_id,
                "dagger_project_ai",
                "PROJECT_AI_EXECUTED",
                "AI-driven project planning completed",
                {
                    "operation": "planning",
                    "plan_version_id": plan.plan_version_id,
                    "work_item_count": len(work_items),
                    "provenance": provenance.model_dump(mode="json"),
                },
            )
        await publish_event({"type": "project_updated", "project_id": project_id})
        return plan

    async def _require_review(db: Any, project_id: str, review_id: str):
        try:
            return await db.projects.get_semantic_review(project_id, review_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Semantic review not found") from exc

    @router.get("/api/projects/{project_id}/semantic-reviews")
    async def list_semantic_reviews(project_id: str, plan_version_id: str | None = None):
        db, _ = await _require_project(project_id)
        return {"reviews": await db.projects.list_semantic_reviews(project_id, plan_version_id)}

    @router.post("/api/projects/{project_id}/plans/{plan_version_id}/semantic-reviews", status_code=202)
    async def request_semantic_review(
        project_id: str, plan_version_id: str, request: SemanticReviewRequest,
    ):
        db, _ = await _require_project(project_id)
        if schedule_semantic_review is None or get_control_plane() is None:
            raise HTTPException(status_code=503, detail="Semantic review execution is unavailable")
        try:
            review = await db.projects.request_semantic_review(
                project_id, plan_version_id, request.idempotency_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if review.status in ("PENDING", "IN_PROGRESS"):
            schedule_semantic_review(project_id, review.review_id)
        return {"review": review}

    @router.post(
        "/api/projects/{project_id}/semantic-reviews/{review_id}/corrections",
        status_code=202,
    )
    async def create_corrective_plan(
        project_id: str,
        review_id: str,
        request: Request,
        payload: SemanticCorrectionRequest | None = None,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        db, _ = await _require_project(project_id)
        if execute_semantic_correction is None:
            raise HTTPException(status_code=503, detail="Corrective planning is unavailable")
        if schedule_semantic_review is None or get_control_plane() is None:
            raise HTTPException(status_code=503, detail="Automatic semantic re-review is unavailable")
        resume_uncertain = bool(payload and payload.resume_uncertain)
        retry_failed = bool(payload and payload.retry_failed)
        if resume_uncertain or retry_failed:
            identity_store = getattr(request.app.state, "identity_store", None)
            principal = getattr(request.state, "principal", None)
            if identity_store is None or not await identity_store.authorize(
                principal, project_id, "governance"
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Project Owner or Administrator authority is required to resume or retry correction work",
                )
        parameters = inspect.signature(execute_semantic_correction).parameters
        accepts_kwargs = any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        correction_kwargs: dict[str, Any] = {}
        if "request_id" in parameters or accepts_kwargs:
            correction_kwargs["request_id"] = idempotency_key or review_id
        if "resume_uncertain" in parameters or accepts_kwargs:
            correction_kwargs["resume_uncertain"] = resume_uncertain
        if "retry_failed" in parameters or accepts_kwargs:
            correction_kwargs["retry_failed"] = retry_failed
        try:
            plan = await execute_semantic_correction(
                project_id, review_id, **correction_kwargs
            )
        except (ProjectAIExecutionError, ProjectAIResponseValidationError, ValueError) as exc:
            correction = await db.projects.get_semantic_correction_execution(
                project_id, review_id
            )
            if correction is not None and correction.status in {
                "PENDING", "IN_PROGRESS", "RECOVERABLE"
            }:
                return {
                    "plan": None,
                    "source_review_id": review_id,
                    "correction": correction.model_dump(
                        mode="json", exclude={"recovery_payload"}
                    ),
                    "re_review_required": correction.resulting_re_review_id is not None,
                    "approval_eligible": False,
                }
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        correction = await db.projects.get_semantic_correction_execution(
            project_id, review_id
        )
        if correction is None or correction.resulting_re_review_id is None:
            raise HTTPException(
                status_code=500, detail="Corrective plan was saved without its required re-review"
            )
        re_review = await db.projects.get_semantic_review(
            project_id, correction.resulting_re_review_id
        )
        if re_review.status in {"PENDING", "IN_PROGRESS"}:
            schedule_semantic_review(project_id, re_review.review_id)
        return {
            "plan": plan,
            "correction": correction.model_dump(
                mode="json", exclude={"recovery_payload"}
            ),
            "source_review_id": review_id,
            "review_id": re_review.review_id,
            "review_status": re_review.status,
            "re_review_required": re_review.status in {"PENDING", "IN_PROGRESS"},
            "approval_eligible": False,
        }

    @router.get("/api/projects/{project_id}/semantic-reviews/{review_id}")
    async def get_semantic_review(project_id: str, review_id: str, request: Request):
        db, _ = await _require_project(project_id)
        await _require_review(db, project_id, review_id)
        fresh = await db.projects.evaluate_review_freshness(project_id, review_id)
        review = await _require_review(db, project_id, review_id)
        blocking_reasons = await db.projects.plan_approval_blocking_reasons(
            project_id, review.plan_version_id, review_id
        )
        identity_store = getattr(request.app.state, "identity_store", None)
        principal = getattr(request.state, "principal", None)
        if identity_store is None or not await identity_store.authorize(
            principal, project_id, "governance"
        ):
            blocking_reasons.append("Project Owner or Administrator authority is required for approval.")
        return {
            "review": review,
            "findings": await db.projects.list_review_findings(project_id, review_id),
            "coverage": await db.projects.get_requirement_coverage_matrix(project_id, review_id),
            "evidence": await db.projects.get_current_review_evidence(project_id, review_id),
            "fresh": fresh,
            "approval_eligible": not blocking_reasons,
            "approval_eligibility": {
                "eligible": not blocking_reasons,
                "blocking_reasons": blocking_reasons,
            },
            "correction_execution": (
                correction.model_dump(
                    mode="json", exclude={"recovery_payload"}
                )
                if (correction := await db.projects.get_semantic_correction_execution(
                    project_id, review_id
                ))
                else None
            ),
        }

    @router.get("/api/projects/{project_id}/semantic-reviews/{review_id}/evidence")
    async def get_semantic_review_evidence(project_id: str, review_id: str):
        db, _ = await _require_project(project_id)
        await _require_review(db, project_id, review_id)
        return {"evidence": await db.projects.get_current_review_evidence(project_id, review_id)}

    @router.get("/api/projects/{project_id}/semantic-reviews/{review_id}/findings/{finding_id}")
    async def get_semantic_review_finding(project_id: str, review_id: str, finding_id: str):
        db, _ = await _require_project(project_id)
        await _require_review(db, project_id, review_id)
        findings = await db.projects.list_review_findings(project_id, review_id)
        finding = next((item for item in findings if item.finding_id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Semantic review finding not found")
        return {"finding": finding}

    @router.post("/api/projects/{project_id}/semantic-reviews/{review_id}/cancel")
    async def cancel_semantic_review(project_id: str, review_id: str):
        db, _ = await _require_project(project_id)
        await _require_review(db, project_id, review_id)
        try:
            review = await db.projects.cancel_semantic_review(
                project_id, review_id, "Cancelled by authenticated API client",
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if cancel_semantic_review_task is not None:
            cancel_semantic_review_task(review_id)
        return {"review": review}

    @router.get("/api/projects/{project_id}/plans")
    async def list_plans(project_id: str):
        db, _ = await _require_project(project_id)
        return await db.projects.list_plan_versions(project_id)

    @router.patch("/api/projects/{project_id}/plans/{plan_version_id}")
    async def update_plan_draft(project_id: str, plan_version_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        snapshot = ProjectPlanSnapshot.model_validate(payload.get("snapshot") or payload)
        try:
            return await db.projects.update_plan_draft(project_id, plan_version_id, snapshot)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/plans/{plan_version_id}/approve")
    async def approve_plan(
        project_id: str, plan_version_id: str, request: Request,
        payload: dict[str, Any] | None = None,
    ):
        db, proj = await _require_project(project_id)
        await _require_planning_readiness(db, proj)
        body = payload or {}
        try:
            return await db.projects.approve_plan_version(
                project_id,
                plan_version_id,
                getattr(getattr(request.state, "principal", None), "principal_id", _API_AUDIT_ACTOR),
                expenditure_approved=bool(body.get("expenditure_approved", False)),
                lease_fence_token=body.get("lease_fence_token"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/plans/{plan_version_id}/publish")
    async def publish_plan(
        project_id: str, plan_version_id: str, request: Request,
        payload: dict[str, Any] | None = None,
    ):
        db, _ = await _require_project(project_id)
        body = payload or {}
        work_items = [WorkItem.model_validate(w) for w in (body.get("work_items") or [])]
        sprints = [SprintRecord.model_validate(s) for s in (body.get("sprints") or [])]
        releases = [ReleaseRecord.model_validate(r) for r in (body.get("releases") or [])]
        try:
            return await db.projects.publish_plan_version(
                project_id,
                plan_version_id,
                getattr(getattr(request.state, "principal", None), "principal_id", _API_AUDIT_ACTOR),
                idempotency_key=body.get("idempotency_key"),
                lease_fence_token=body.get("lease_fence_token"),
                work_items=work_items,
                sprints=sprints,
                releases=releases,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/plans/{plan_version_id}/authorize")
    async def authorize_dev(
        project_id: str, plan_version_id: str, request: Request,
        payload: dict[str, Any] | None = None,
    ):
        db, _ = await _require_project(project_id)
        body = payload or {}
        try:
            return await db.projects.authorize_development(
                project_id,
                plan_version_id,
                getattr(getattr(request.state, "principal", None), "principal_id", _API_AUDIT_ACTOR),
                lease_fence_token=body.get("lease_fence_token"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/plans/{plan_version_id}/approve-and-start")
    async def approve_publish_authorize(project_id: str, plan_version_id: str):
        await _require_project(project_id)
        raise HTTPException(
            status_code=409,
            detail=(
                "Combined approval, backlog publication, and development authorization are disabled. "
                "Complete each governance operation separately."
            ),
        )

    @router.get("/api/projects/{project_id}/plans/{plan_version_id}/export")
    async def export_plan(project_id: str, plan_version_id: str):
        db, proj = await _require_project(project_id)
        plan = await db.projects.get_plan_version(plan_version_id)
        if plan is None or plan.project_id != project_id:
            raise HTTPException(status_code=404, detail="PlanVersion not found")
        md = f"# {proj.name} — Plan v{plan.version_number}\n\n{plan.snapshot.executive_summary}\n"
        return {"format": "markdown", "content": md, "plan_version": plan}

    # ------------------------------------------------------------------
    # Backlog Hierarchy & Sprints
    # ------------------------------------------------------------------

    @router.get("/api/projects/{project_id}/backlog/tree")
    async def get_backlog_tree(project_id: str):
        db, _ = await _require_project(project_id)
        return await db.projects.get_backlog_tree(project_id)

    @router.get("/api/projects/{project_id}/work-items")
    async def list_work_items(
        project_id: str,
        item_type: str | None = Query(None),
        sprint_id: str | None = Query(None),
        status: str | None = Query(None),
    ):
        db, _ = await _require_project(project_id)
        items = await db.projects.list_work_items(project_id)
        if item_type:
            items = [i for i in items if i.item_type == item_type]
        if sprint_id:
            items = [i for i in items if i.sprint_id == sprint_id]
        if status:
            items = [i for i in items if i.status == status]
        return items

    @router.post("/api/projects/{project_id}/work-items", status_code=201)
    async def create_work_item(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        if "work_item_id" in payload or "project_id" in payload:
            raise HTTPException(status_code=422, detail="WorkItem identity is assigned by the server")
        title = str(payload.get("title") or "").strip()
        ok_title, title_reason = validate_task_title_specificity(title)
        if not ok_title:
            raise HTTPException(status_code=422, detail=title_reason)
        ref_code = payload.get("ref_code") or await db.projects.next_ref_code(project_id, "WI")
        item = WorkItem.model_validate({**payload, "project_id": project_id, "ref_code": ref_code})
        existing = await db.projects.list_work_items(project_id)
        graph_check = validate_work_item_graph([*[i.model_dump() for i in existing], item.model_dump()])
        if not graph_check["valid"]:
            raise HTTPException(status_code=422, detail=f"Invalid work item graph: {graph_check}")
        return await db.projects.upsert_work_item(item)

    @router.patch("/api/projects/{project_id}/work-items/{work_item_id}")
    async def update_work_item(project_id: str, work_item_id: str, payload: dict[str, Any]):
        db, project = await _require_project(project_id)
        item = await db.projects.get_work_item(work_item_id)
        if item is None or item.project_id != project_id:
            raise HTTPException(status_code=404, detail="WorkItem not found")
        if set(payload) & {"work_item_id", "project_id"}:
            raise HTTPException(status_code=422, detail="WorkItem identity cannot be changed")
        try:
            upd = WorkItem.model_validate(
                {**item.model_dump(), **payload, "updated_at": datetime.now(timezone.utc)}
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        existing = await db.projects.list_work_items(project_id)
        graph_check = validate_work_item_graph(
            [
                (upd if current.work_item_id == work_item_id else current).model_dump()
                for current in existing
            ]
        )
        if not graph_check["valid"]:
            raise HTTPException(status_code=422, detail=f"Invalid work item graph: {graph_check}")
        if upd.status in {"In Progress", "Done"}:
            if not project.development_authorized:
                raise HTTPException(
                    status_code=403,
                    detail="Project development must be authorized before executing work",
                )
            items_by_id = {current.work_item_id: current for current in existing}
            for dependency_id in upd.dependencies:
                dependency = items_by_id.get(dependency_id)
                if dependency is None or dependency.status != "Done":
                    raise HTTPException(
                        status_code=409,
                        detail=f"WorkItem dependency {dependency_id} is incomplete or missing",
                    )
            if upd.sprint_id:
                sprint = await db.projects.get_sprint(upd.sprint_id)
                if (
                    sprint is None
                    or sprint.project_id != project_id
                    or not sprint.approved
                    or sprint.status != "Active"
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="WorkItem execution requires an approved active sprint",
                    )
        return await db.projects.upsert_work_item(upd)

    @router.get("/api/projects/{project_id}/sprints")
    async def list_sprints(project_id: str):
        db, _ = await _require_project(project_id)
        return await db.projects.list_sprints(project_id)

    def _sprint_metadata(payload: dict[str, Any]) -> dict[str, Any]:
        allowed = {"name", "goal", "sequence_number", "release_id", "scheduling_strategy",
                   "capacity_points", "estimated_cost_usd", "usage_basis"}
        if set(payload) - allowed:
            raise HTTPException(status_code=422, detail="Use sprint actions for lifecycle and membership changes")
        return payload

    @router.post("/api/projects/{project_id}/sprints", status_code=201)
    async def create_sprint(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        existing = await db.projects.list_sprints(project_id)
        seq = payload.get("sequence_number", len(existing))
        sprint = SprintRecord.model_validate({**_sprint_metadata(payload), "project_id": project_id, "sequence_number": seq})
        return await db.projects.upsert_sprint(sprint)

    @router.patch("/api/projects/{project_id}/sprints/{sprint_id}")
    async def update_sprint(project_id: str, sprint_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        sprint = await db.projects.get_sprint(sprint_id)
        if sprint is None or sprint.project_id != project_id:
            raise HTTPException(status_code=404, detail="Sprint not found")
        if sprint.approved or sprint.status != "Draft":
            raise HTTPException(status_code=409, detail="Approved or active sprint commitments cannot be changed")
        upd = SprintRecord.model_validate({
            **sprint.model_dump(), **_sprint_metadata(payload), "updated_at": datetime.now(timezone.utc)
        })
        return await db.projects.upsert_sprint(upd)

    @router.post("/api/projects/{project_id}/sprints/reorder")
    async def reorder_sprints(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        try:
            return await db.projects.reorder_sprints(
                project_id, list(payload.get("sprint_ids") or [])
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/work-items/{work_item_id}/move-sprint")
    async def move_work_item_sprint(project_id: str, work_item_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        target_sprint_id = payload.get("sprint_id")
        if target_sprint_id is not None and not isinstance(target_sprint_id, str):
            raise HTTPException(status_code=422, detail="sprint_id must be a string or null")
        try:
            return await db.projects.move_work_item_sprint(
                project_id, work_item_id, target_sprint_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/sprints/{sprint_id}/split")
    async def split_sprint(project_id: str, sprint_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        move_ids = payload.get("work_item_ids") or []
        if not isinstance(move_ids, list) or not all(isinstance(item_id, str) for item_id in move_ids):
            raise HTTPException(status_code=422, detail="work_item_ids must be a list of strings")
        try:
            original, created = await db.projects.split_sprint(
                project_id,
                sprint_id,
                str(payload.get("new_name") or "Split sprint"),
                move_ids,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"original": original, "created": created}

    @router.post("/api/projects/{project_id}/sprints/merge")
    async def merge_sprints(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        try:
            return await db.projects.merge_draft_sprints(
                project_id, str(payload["source_sprint_id"]), str(payload["target_sprint_id"])
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/sprints/{sprint_id}/transition")
    async def transition_sprint(project_id: str, sprint_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        action = str(payload.get("action") or "").strip().lower()
        sprint = await db.projects.get_sprint(sprint_id)
        if sprint is None or sprint.project_id != project_id:
            raise HTTPException(status_code=404, detail="Sprint not found")
        if action == "approve":
            return await db.projects.upsert_sprint(sprint.model_copy(update={"approved": True}))
        action_map = {
            "plan": "Planned",
            "ready": "Ready",
            "start": "Active",
            "resume": "Active",
            "pause": "Paused",
            "review": "Review",
            "complete": "Completed",
            "cancel": "Cancelled",
        }
        target = action_map.get(action)
        if not target:
            raise HTTPException(status_code=422, detail=f"Unknown sprint transition: {action}")
        try:
            return await db.projects.transition_sprint(project_id, sprint_id, target)  # type: ignore[arg-type]
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Centralized User Decisions Inbox
    # ------------------------------------------------------------------

    @router.get("/api/decisions")
    async def list_decisions(project_id: str | None = Query(None), status: str | None = Query(None)):
        db = get_db()
        return await db.projects.list_decisions(project_id=project_id, status=status)

    @router.post("/api/projects/{project_id}/decisions", status_code=201)
    async def create_decision(project_id: str, payload: dict[str, Any]):
        from dagger.agents.project_planner import ProjectPlannerEngine

        db, _ = await _require_project(project_id)
        dec = UserDecisionItem.model_validate({**payload, "project_id": project_id})
        existing_decisions = await db.projects.list_decisions(project_id=project_id)
        knowledge_items = await db.projects.list_knowledge_items(project_id)
        dup = ProjectPlannerEngine().check_duplicate_decision(
            existing_decisions, knowledge_items, f"{dec.title} {dec.description}"
        )
        if dup is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Duplicate decision already exists ({dup.get('title')})",
            )
        return await db.projects.create_decision(dec)

    @router.post("/api/decisions/{decision_id}/resolve")
    async def resolve_decision(decision_id: str, payload: dict[str, Any]):
        db = get_db()
        action = str(payload.get("action") or "answer").lower()
        status_map = {
            "answer": "resolved",
            "accept": "resolved",
            "accept_recommendation": "resolved",
            "delegate": "resolved",
            "defer": "deferred",
            "reopen": "pending",
            "explain": "pending",
        }
        try:
            return await db.projects.resolve_decision(
                decision_id,
                status=status_map.get(action, "resolved"),
                selected_option_id=payload.get("selected_option_id"),
                resolution_notes=str(
                    payload.get("resolution_notes") or payload.get("answer_text") or ""
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Change Requests & Audit
    # ------------------------------------------------------------------

    @router.get("/api/projects/{project_id}/change-requests")
    async def list_change_requests(project_id: str):
        db, _ = await _require_project(project_id)
        return await db.projects.list_change_requests(project_id)

    @router.post("/api/projects/{project_id}/change-requests", status_code=201)
    async def create_change_request(project_id: str, payload: dict[str, Any]):
        db, _ = await _require_project(project_id)
        proposed_changes = dict(payload.get("proposed_changes") or {})
        if "cr_type" in payload:
            proposed_changes["cr_type"] = payload["cr_type"]
        cr = ChangeRequest.model_validate(
            {
                "project_id": project_id,
                "title": payload.get("title"),
                "description": payload.get("description") or "",
                "requested_by": payload.get("requested_by") or "user",
                "proposed_changes": proposed_changes,
            }
        )
        return await db.projects.create_change_request(cr)

    @router.post("/api/projects/{project_id}/change-requests/{cr_id}/assess")
    async def assess_change_request(project_id: str, cr_id: str):
        from dagger.agents.project_planner import ProjectPlannerEngine

        db, proj = await _require_project(project_id)
        cr = await db.projects.get_change_request(cr_id)
        if cr is None or cr.project_id != project_id:
            raise HTTPException(status_code=404, detail="ChangeRequest not found")
        knowledge = await db.projects.list_knowledge_items(project_id)
        work_items = await db.projects.list_work_items(project_id)
        sprints = await db.projects.list_sprints(project_id)
        impact = ProjectPlannerEngine().assess_change_request(proj, cr, knowledge, work_items, sprints)
        upd = cr.model_copy(update={"status": "assessed", "impact": impact})
        return await db.projects.update_change_request(upd)

    @router.post("/api/projects/{project_id}/change-requests/{cr_id}/approve")
    async def approve_change_request(project_id: str, cr_id: str):
        db, _ = await _require_project(project_id)
        cr = await db.projects.get_change_request(cr_id)
        if cr is None or cr.project_id != project_id:
            raise HTTPException(status_code=404, detail="ChangeRequest not found")
        upd = cr.model_copy(update={"status": "approved", "approved_at": datetime.now(timezone.utc)})
        return await db.projects.update_change_request(upd)

    @router.post("/api/projects/{project_id}/change-requests/{cr_id}/apply")
    async def apply_change_request(project_id: str, cr_id: str, payload: dict[str, Any] | None = None):
        db, _ = await _require_project(project_id)
        try:
            res = await db.projects.apply_change_request(project_id, cr_id, _API_AUDIT_ACTOR)
            return res["change_request"] if isinstance(res, dict) and "change_request" in res else res
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/projects/{project_id}/change-requests/{cr_id}/defer")
    async def defer_change_request(project_id: str, cr_id: str):
        db, _ = await _require_project(project_id)
        cr = await db.projects.get_change_request(cr_id)
        if cr is None or cr.project_id != project_id:
            raise HTTPException(status_code=404, detail="ChangeRequest not found")
        upd = cr.model_copy(update={"status": "rejected"})
        return await db.projects.update_change_request(upd)

    @router.get("/api/projects/{project_id}/activity")
    async def list_activity(project_id: str, limit: int = Query(100, ge=1, le=500)):
        db, _ = await _require_project(project_id)
        return await db.projects.list_audit_events(project_id, limit=limit)

    return router
