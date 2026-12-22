"""Conversational Intake Agent with /grillme discovery and uniform attachment handling."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from dagger.agents.project_manager import _parse_planner_json
from dagger.schema import IntakeAttachment, IntakeMessage, KanbanTask, ProposedTask, QuestionAnswer

IntakeExecutor = Callable[..., Awaitable[Any]]


def normalize_attachments(
    raw_attachments: list[dict[str, Any] | IntakeAttachment] | None,
    project_root: Path,
    *,
    max_file_bytes: int = 200_000,
    max_total_bytes: int = 500_000,
) -> list[IntakeAttachment]:
    """Validate and normalize upload and repo_file attachments safely."""
    if not raw_attachments:
        return []
    root = Path(project_root).resolve()
    normalized: list[IntakeAttachment] = []
    total_bytes = 0

    for item in raw_attachments:
        data = item.model_dump() if isinstance(item, IntakeAttachment) else dict(item)
        source = data.get("source")
        name = str(data.get("name") or "").strip()
        mime_type = str(data.get("mime_type") or "text/plain").strip() or "text/plain"

        if source == "upload":
            content_text = data.get("content_text")
            if not isinstance(content_text, str):
                raise ValueError(f"Upload attachment '{name or 'unnamed'}' must be UTF-8 text")
            encoded = content_text.encode("utf-8")
            byte_size = len(encoded)
            if byte_size > max_file_bytes:
                raise ValueError(f"Attachment '{name or 'unnamed'}' exceeds max_file_bytes ({max_file_bytes})")
            total_bytes += byte_size
            if total_bytes > max_total_bytes:
                raise ValueError(f"Total attachments exceed max_total_bytes ({max_total_bytes})")
            normalized.append(
                IntakeAttachment(
                    attachment_id=data.get("attachment_id") or None,
                    name=name or "upload.txt",
                    source="upload",
                    mime_type=mime_type,
                    repo_path=None,
                    content_text=content_text,
                    byte_size=byte_size,
                )
                if data.get("attachment_id")
                else IntakeAttachment(
                    name=name or "upload.txt",
                    source="upload",
                    mime_type=mime_type,
                    repo_path=None,
                    content_text=content_text,
                    byte_size=byte_size,
                )
            )
        elif source == "repo_file":
            repo_path_raw = str(data.get("repo_path") or "").strip()
            if not repo_path_raw:
                raise ValueError("repo_file attachment requires repo_path")
            rel = Path(repo_path_raw)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Invalid repo_path '{repo_path_raw}': path traversal not allowed")
            candidate = root / rel
            resolved = candidate.resolve()
            try:
                rel_resolved = resolved.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"Invalid repo_path '{repo_path_raw}': escapes workspace root") from exc
            if candidate.is_symlink():
                raise ValueError(f"Invalid repo_path '{repo_path_raw}': symlinks are not allowed")
            lower_parts = [p.lower() for p in rel_resolved.parts]
            fname = rel_resolved.name.lower()
            if (
                ".dagger" in lower_parts and "credentials.env" in lower_parts
                or fname == ".env"
                or fname.startswith(".env.")
                or fname.endswith(".pem")
                or fname.endswith(".key")
            ):
                raise ValueError(f"Invalid repo_path '{repo_path_raw}': sensitive credential file is blocked")
            if not resolved.exists() or not resolved.is_file():
                raise ValueError(f"repo_file '{repo_path_raw}' does not exist or is not a file")
            stat_size = resolved.stat().st_size
            if stat_size > max_file_bytes:
                raise ValueError(f"repo_file '{repo_path_raw}' exceeds max_file_bytes ({max_file_bytes})")
            raw_bytes = resolved.read_bytes()
            byte_size = len(raw_bytes)
            total_bytes += byte_size
            if total_bytes > max_total_bytes:
                raise ValueError(f"Total attachments exceed max_total_bytes ({max_total_bytes})")
            try:
                content_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"repo_file '{repo_path_raw}' is not valid UTF-8 text") from exc
            normalized.append(
                IntakeAttachment(
                    name=name or rel.name,
                    source="repo_file",
                    mime_type=mime_type,
                    repo_path=repo_path_raw,
                    content_text=content_text,
                    byte_size=byte_size,
                )
            )
        else:
            raise ValueError(f"Unsupported attachment source: {source!r}")

    return normalized


def format_attachments_prompt_block(attachments: list[IntakeAttachment]) -> str:
    """Format attachments into a uniform prompt block for any LLM provider."""
    if not attachments:
        return ""
    blocks = ["Attached Context Files:"]
    for att in attachments:
        origin = att.repo_path if att.source == "repo_file" and att.repo_path else att.name
        blocks.append(f"--- BEGIN {att.source.upper()}: {origin} ({att.byte_size} bytes) ---")
        blocks.append(att.content_text)
        blocks.append(f"--- END {att.source.upper()}: {origin} ---")
    return "\n".join(blocks)


@dataclass
class IntakeTurnResult:
    reply: str
    proposed_tasks: list[ProposedTask] = field(default_factory=list)
    clarifications: list[dict[str, str]] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    readiness_score: int | None = None
    provider_id: str | None = None
    model: str | None = None
    assignment_provenance: dict[str, Any] = field(default_factory=dict)


class IntakeAgent:
    """Read-only conversational intake agent with /grillme discovery."""

    def __init__(self, executor: IntakeExecutor, workspace: Path, history_limit: int = 20) -> None:
        self.executor = executor
        self.workspace = Path(workspace)
        self.history_limit = max(1, history_limit)

    async def respond(
        self,
        messages: list[IntakeMessage],
        *,
        board_tasks: list[KanbanTask] | None = None,
        skills_text: str = "",
        grill_mode: bool = True,
        provider_id: str | None = None,
        model: str | None = None,
        selection_mode: Literal["AUTOMATIC", "PROVIDER_PREFERENCE", "MANUAL"] | None = None,
        allow_fallback: bool = False,
        attachments: list[IntakeAttachment] | None = None,
        question_answers: list[QuestionAnswer] | None = None,
    ) -> IntakeTurnResult:
        recent_messages = messages[-self.history_limit :]
        history_payload = [
            {
                "role": m.role,
                "content": m.content,
                "related_task_id": m.related_task_id,
                "attachments": [a.name for a in m.attachments],
                "question_answers": [qa.model_dump() for qa in m.question_answers],
            }
            for m in recent_messages
        ]
        board_payload = [
            {
                "task_id": t.task_id,
                "title": t.title,
                "status": t.status,
                "readiness": t.readiness,
                "questions": t.backlog_review.questions if t.backlog_review else [],
            }
            for t in (board_tasks or [])
        ]

        collected_qas: list[QuestionAnswer] = []
        seen_qa_keys: set[tuple[str, str, str | None]] = set()
        for m in recent_messages:
            for qa in m.question_answers:
                key = (qa.question.strip(), qa.answer.strip(), qa.related_task_id)
                if key not in seen_qa_keys:
                    seen_qa_keys.add(key)
                    collected_qas.append(qa)
        for qa in (question_answers or []):
            key = (qa.question.strip(), qa.answer.strip(), qa.related_task_id)
            if key not in seen_qa_keys:
                seen_qa_keys.add(key)
                collected_qas.append(qa)

        qa_block = ""
        if collected_qas:
            qa_lines = ["Resolved Question -> Answer Pairs:"]
            for qa in collected_qas:
                task_suffix = f" (related_task_id: {qa.related_task_id})" if qa.related_task_id else ""
                qa_lines.append(f"- Question: {qa.question}{task_suffix}\n  Answer: {qa.answer}")
            qa_block = "\n".join(qa_lines)

        grill_instructions = (
            "GRILL_MODE=ON (/grillme discovery): Probe hidden requirements, edge cases, "
            "dependencies, verification/DoD criteria, and architecture constraints across turns. "
            "Ask high-leverage targeted questions until gaps close. "
            if grill_mode
            else "GRILL_MODE=OFF: Synthesize actionable tasks directly when enough context is available. "
        )
        formatting_instructions = (
            "IMPORTANT: When open_questions is non-empty, `reply` MUST be a concise 1-2 sentence summary; "
            "do NOT repeat every question as bullet prose in `reply` because the UI renders `open_questions` "
            "interactively with inline inputs.\n"
            "Treat any Resolved Question -> Answer Pairs as answered and resolved (do not re-ask them), "
            "and emit `clarifications` for any answered questions linked to a Backlog `related_task_id`.\n"
        )

        attachment_block = format_attachments_prompt_block(attachments or [])
        prompt = (
            "You are the DAGGER Conversational Intake Agent (read-only). "
            "Help the user turn ideas, specs, and files into well-scoped Backlog tasks.\n"
            + grill_instructions
            + "\n"
            + formatting_instructions
            + "\nReturn JSON with this shape:\n"
            "{\n"
            '  "reply": "conversational response",\n'
            '  "proposed_tasks": [{"title": "...", "description": "...", "acceptance_criteria": ["..."], "target_paths": ["..."], "ready_hint": false}],\n'
            '  "clarifications": [{"task_id": "...", "answer_summary": "..."}],\n'
            '  "open_questions": ["..."],\n'
            '  "readiness_score": 0\n'
            "}\n"
            + (f"\nAvailable Workspace Skills:\n{skills_text}\n" if skills_text else "")
            + (f"\n{attachment_block}\n" if attachment_block else "")
            + (f"\n{qa_block}\n" if qa_block else "")
            + "\nConversation & Board Context:\n"
            + json.dumps(
                {
                    "messages": history_payload,
                    "board_tasks": board_payload,
                },
                ensure_ascii=False,
            )
        )

        executor_options: dict[str, Any] = {"provider_id": provider_id, "model": model}
        assignment_provenance: dict[str, Any] = {}
        if selection_mode is not None:
            executor_options.update(
                selection_mode=selection_mode,
                allow_fallback=allow_fallback,
                execution_metadata=assignment_provenance,
            )
        raw = await self.executor(prompt, **executor_options)
        if isinstance(raw, tuple):
            text, used_provider, used_model = raw[0], raw[1], raw[2]
        else:
            text, used_provider, used_model = str(raw), provider_id, model

        try:
            parsed = _parse_planner_json(text)
            if not isinstance(parsed, dict):
                raise ValueError("not an object")
        except ValueError:
            return IntakeTurnResult(
                reply=str(text).strip(),
                provider_id=used_provider,
                model=used_model,
                assignment_provenance=assignment_provenance,
            )

        proposed: list[ProposedTask] = []
        for item in parsed.get("proposed_tasks") or []:
            if isinstance(item, dict) and str(item.get("title") or "").strip():
                proposed.append(
                    ProposedTask(
                        title=str(item["title"]).strip(),
                        description=str(item.get("description") or "").strip(),
                        acceptance_criteria=[
                            str(c).strip() for c in (item.get("acceptance_criteria") or []) if str(c).strip()
                        ],
                        target_paths=[
                            str(p).strip() for p in (item.get("target_paths") or []) if str(p).strip()
                        ],
                        ready_hint=bool(item.get("ready_hint", False)),
                    )
                )

        clarifications: list[dict[str, str]] = []
        for item in parsed.get("clarifications") or []:
            if isinstance(item, dict) and item.get("task_id") and item.get("answer_summary"):
                clarifications.append(
                    {
                        "task_id": str(item["task_id"]).strip(),
                        "answer_summary": str(item["answer_summary"]).strip(),
                    }
                )

        open_questions = [
            str(q).strip() for q in (parsed.get("open_questions") or []) if str(q).strip()
        ]
        raw_score = parsed.get("readiness_score")
        readiness_score = (
            max(0, min(100, int(raw_score)))
            if isinstance(raw_score, (int, float))
            else None
        )

        return IntakeTurnResult(
            reply=str(parsed.get("reply") or "").strip() or str(text).strip(),
            proposed_tasks=proposed,
            clarifications=clarifications,
            open_questions=open_questions,
            readiness_score=readiness_score,
            provider_id=used_provider,
            model=used_model,
            assignment_provenance=assignment_provenance,
        )
