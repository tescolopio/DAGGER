"""Per-task Backlog Readiness Agent."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from dagger.agents.project_manager import _parse_planner_json
from dagger.schema import BacklogReadiness, BacklogReview, KanbanTask

Executor = Callable[[str], Awaitable[Any]]


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if isinstance(item, str) and item.strip()]


class BacklogAgent:
    """Read-only agent that evaluates whether a Backlog task meets Definition of Ready."""

    def __init__(self, executor: Executor, workspace: Path, max_retries: int = 1) -> None:
        self.executor = executor
        self.workspace = Path(workspace)
        self.max_retries = max(0, max_retries)

    async def evaluate_task(
        self,
        task: KanbanTask,
        *,
        existing_tasks: list[KanbanTask] | None = None,
        skills_text: str = "",
    ) -> BacklogReview:
        """Evaluate Definition of Ready for a single KanbanTask."""
        prior_attempts = task.backlog_review.review_attempts if task.backlog_review else 0
        other_tasks = [
            {"task_id": t.task_id, "title": t.title, "status": t.status}
            for t in (existing_tasks or [])
            if t.task_id != task.task_id
        ][:20]

        prompt = (
            "You are the DAGGER Backlog Readiness Agent (read-only). "
            "Evaluate whether the following Backlog task meets the Definition of Ready against the workspace:\n"
            "1. Clear objective and bounded scope.\n"
            "2. Grounded repository paths (target_paths).\n"
            "3. Concrete, verifiable acceptance_criteria sufficient to decompose into >=2 milestones.\n"
            "4. No unresolved blocking ambiguities.\n\n"
            "Return ONLY valid JSON with this exact shape:\n"
            "{\n"
            '  "readiness": "ready" | "needs_clarification",\n'
            '  "summary": "short evaluation summary",\n'
            '  "refined_spec": "optional refined specification or null",\n'
            '  "acceptance_criteria": ["verifiable criterion 1", "..."],\n'
            '  "target_paths": ["relative/path/1", "..."],\n'
            '  "questions": ["clarifying question if not ready"],\n'
            '  "missing_requirements": ["missing detail if any"]\n'
            "}\n"
            + (f"\nAvailable Workspace Skills:\n{skills_text}\n" if skills_text else "")
            + "\nTask Payload:\n"
            + json.dumps(
                {
                    "task_id": task.task_id,
                    "title": task.title,
                    "description": task.description,
                    "existing_board_tasks": other_tasks,
                },
                ensure_ascii=False,
            )
        )

        last_error: Exception | None = None
        parsed: dict[str, Any] | None = None
        attempts_used = 0
        for attempt in range(self.max_retries + 1):
            attempts_used += 1
            raw = await self.executor(prompt)
            text = raw[0] if isinstance(raw, tuple) else raw
            try:
                value = _parse_planner_json(text)
                if not isinstance(value, dict):
                    raise ValueError("backlog review must be a JSON object")
                parsed = value
                break
            except ValueError as exc:
                last_error = exc
                if attempt < self.max_retries:
                    prompt += "\n\nPrevious response was invalid JSON. Return ONLY a valid JSON object."

        now = datetime.now(timezone.utc)
        if parsed is None:
            return BacklogReview(
                readiness="error",
                summary=f"Backlog evaluation failed: {last_error or 'invalid JSON'}",
                reviewed_at=now,
                review_attempts=prior_attempts + attempts_used,
            )

        raw_readiness = str(parsed.get("readiness", "needs_clarification")).strip()
        readiness: BacklogReadiness = (
            raw_readiness
            if raw_readiness in ("ready", "needs_clarification")
            else "needs_clarification"
        )
        acceptance_criteria = _as_str_list(parsed.get("acceptance_criteria"))
        target_paths = _as_str_list(parsed.get("target_paths"))
        questions = _as_str_list(parsed.get("questions"))
        missing_requirements = _as_str_list(parsed.get("missing_requirements"))
        summary = str(parsed.get("summary") or "").strip()
        refined_spec_raw = parsed.get("refined_spec")
        refined_spec = str(refined_spec_raw).strip() if isinstance(refined_spec_raw, str) and refined_spec_raw.strip() else None

        # Deterministic guardrail: never mark ready if questions remain or acceptance_criteria is empty.
        if readiness == "ready" and (questions or not acceptance_criteria):
            readiness = "needs_clarification"

        return BacklogReview(
            readiness=readiness,
            summary=summary,
            refined_spec=refined_spec,
            acceptance_criteria=acceptance_criteria,
            target_paths=target_paths,
            questions=questions,
            missing_requirements=missing_requirements,
            auto_promoted=False,
            reviewed_at=now,
            review_attempts=prior_attempts + attempts_used,
        )
