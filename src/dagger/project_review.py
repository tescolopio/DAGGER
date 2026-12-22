"""Internal, revision-bound storage for project semantic review evidence."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

import aiosqlite
from pydantic import ValidationError

from .dynamic.models import AssignmentDecision
from .project_schema import (
    KnowledgeItem,
    PlanVersion,
    ProjectAuditEvent,
    ProjectRecord,
    RequirementCoverageRecord,
    ReviewOutcome,
    ReviewRevisionEvidence,
    SemanticReview,
    SemanticReviewFinding,
    SprintRecord,
    UserDecisionItem,
    WorkItem,
)
from .project_security import redact_payload


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class SemanticReviewStoreMixin:
    """Review persistence; callers must not use this as an authorization gate."""

    async def _review_evidence(
        self, conn: aiosqlite.Connection, project_id: str, plan_id: str
    ) -> dict[str, Any]:
        async with conn.execute(
            "SELECT data FROM project_plan_versions WHERE project_id = ? AND plan_version_id = ?",
            (project_id, plan_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise ValueError("PlanVersion not found")
        plan = PlanVersion.model_validate_json(row[0])
        async with conn.execute(
            "SELECT data FROM projects WHERE project_id = ?", (project_id,)
        ) as cursor:
            project_row = await cursor.fetchone()
        if project_row is None:
            raise ValueError("Project not found")
        project = ProjectRecord.model_validate_json(project_row[0])
        if plan.work_item_ids is None or plan.sprint_ids is None:
            raise ValueError(
                "Legacy plan has no authoritative work-item and sprint membership"
            )
        async with conn.execute(
            "SELECT plan_version_id, version_number FROM project_plan_versions WHERE project_id = ? ORDER BY version_number, plan_version_id",
            (project_id,),
        ) as cursor:
            generations = [
                {"plan_version_id": row[0], "version_number": row[1]}
                for row in await cursor.fetchall()
            ]
        async with conn.execute(
            "SELECT data FROM project_knowledge_items WHERE project_id = ?",
            (project_id,),
        ) as cursor:
            knowledge = [
                KnowledgeItem.model_validate_json(r[0]) for r in await cursor.fetchall()
            ]
        async with conn.execute(
            "SELECT data FROM project_work_items WHERE project_id = ?", (project_id,)
        ) as cursor:
            items = [
                WorkItem.model_validate_json(r[0]) for r in await cursor.fetchall()
            ]
        async with conn.execute(
            "SELECT data FROM project_sprints WHERE project_id = ?", (project_id,)
        ) as cursor:
            sprints = [
                SprintRecord.model_validate_json(r[0]) for r in await cursor.fetchall()
            ]
        async with conn.execute(
            "SELECT data FROM user_decision_items WHERE project_id = ?", (project_id,)
        ) as cursor:
            decisions = [
                UserDecisionItem.model_validate_json(r[0])
                for r in await cursor.fetchall()
            ]
        if plan.project_id != project_id or any(
            record.project_id != project_id
            for record in [*knowledge, *items, *sprints, *decisions]
        ):
            raise ValueError("Review evidence contains a cross-project record")
        if not set(plan.work_item_ids).issubset({item.work_item_id for item in items}):
            raise ValueError(
                "A plan work item is missing or belongs to another project"
            )
        if not set(plan.sprint_ids).issubset({sprint.sprint_id for sprint in sprints}):
            raise ValueError("A plan sprint is missing or belongs to another project")

        def knowledge_content(item: KnowledgeItem) -> dict[str, Any]:
            return {
                "knowledge_id": item.knowledge_id,
                "ref_code": item.ref_code,
                "kind": item.kind,
                "title": item.title,
                "description": item.description,
                "revision": item.revision,
                "mvp": item.mvp,
                "acceptance_criteria": item.acceptance_criteria,
                "dependencies": sorted(item.dependencies),
                "related_decisions": sorted(item.related_decisions),
                "contradicts": sorted(item.contradicts),
            }

        approved = [
            item
            for item in knowledge
            if item.validation_status == "approved" and item.provenance != "rejected"
        ]
        requirements = sorted(
            (
                knowledge_content(item)
                for item in approved
                if item.kind in ("requirement", "nfr")
            ),
            key=lambda item: item["knowledge_id"],
        )
        context = sorted(
            (
                knowledge_content(item)
                for item in approved
                if item.kind
                in (
                    "constraint",
                    "scope_boundary",
                    "architecture_decision",
                    "decision",
                    "objective",
                    "assumption",
                    "acceptance_criterion",
                    "release_objective",
                )
            ),
            key=lambda item: item["knowledge_id"],
        )
        work_items = []
        for item in sorted(items, key=lambda value: value.work_item_id):
            work_items.append(
                {
                    "work_item_id": item.work_item_id,
                    "ref_code": item.ref_code,
                    "in_plan": item.work_item_id in plan.work_item_ids,
                    "coverage_eligible": item.status != "Cancelled" and item.item_type != "user_decision",
                    "title": item.title,
                    "description": item.description,
                    "item_type": item.item_type,
                    "parent_id": item.parent_id,
                    "child_ids": sorted(item.child_ids),
                    "related_requirements": sorted(item.related_requirements),
                    "dependencies": sorted(item.dependencies),
                    "blocking_ids": sorted(item.blocking_ids),
                    "acceptance_criteria": item.acceptance_criteria,
                    "definition_of_done": item.definition_of_done,
                    "test_requirements": item.test_requirements,
                    "review_requirements": item.review_requirements,
                    "sprint_id": item.sprint_id,
                    "release_id": item.release_id,
                }
            )
        material_sprints = [
            {
                "sprint_id": sprint.sprint_id,
                "in_plan": sprint.sprint_id in plan.sprint_ids,
                "name": sprint.name,
                "sequence_number": sprint.sequence_number,
                "goal": sprint.goal,
                "release_id": sprint.release_id,
                "work_item_ids": sorted(sprint.work_item_ids),
                "capacity_points": sprint.capacity_points,
            }
            for sprint in sorted(sprints, key=lambda value: value.sprint_id)
        ]
        resolved_decisions = [
            {
                "decision_id": decision.decision_id,
                "title": decision.title,
                "description": decision.description,
                "category": decision.category,
                "selected_option_id": decision.selected_option_id,
                "resolution_notes": decision.resolution_notes,
                "options": [
                    option.model_dump(mode="json") for option in decision.options
                ],
            }
            for decision in sorted(decisions, key=lambda value: value.decision_id)
            if decision.status == "resolved"
            and decision.category in ("architecture", "scope", "security")
        ]
        content = {
            "fingerprint_version": 2,
            "project_id": project_id,
            "assurance_policy": {
                "required_reviewer_independence": project.required_reviewer_independence,
                "revision": project.assurance_policy_revision,
            },
            "plan_version_id": plan_id,
            "plan_version": plan.version_number,
            "plan_revision": plan.revision,
            "plan_generations": generations,
            "plan": plan.snapshot.model_dump(mode="json"),
            "requirements": requirements,
            "context": context,
            "work_items": work_items,
            "sprints": material_sprints,
            "decisions": resolved_decisions,
        }
        _, sensitive = redact_payload(content)
        if sensitive:
            raise ValueError(
                "Review evidence contains sensitive material; redact source content before review"
            )
        return content

    async def _review_audit(
        self,
        conn: aiosqlite.Connection,
        project_id: str,
        event_type: str,
        details: dict[str, Any],
    ) -> None:
        clean, _ = redact_payload(details)
        event = ProjectAuditEvent(
            project_id=project_id,
            actor="semantic_review",
            event_type=event_type,
            summary=event_type.replace("_", " ").lower(),
            details=clean,
        )
        await conn.execute(
            "INSERT INTO project_audit_events (event_id, project_id, created_at, data) VALUES (?, ?, ?, ?)",
            (
                event.event_id,
                project_id,
                event.created_at.isoformat(),
                event.model_dump_json(),
            ),
        )

    async def _get_review(
        self, conn: aiosqlite.Connection, project_id: str, review_id: str
    ) -> SemanticReview:
        async with conn.execute(
            "SELECT data FROM semantic_reviews WHERE project_id = ? AND review_id = ?",
            (project_id, review_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise ValueError("Semantic review not found")
        return SemanticReview.model_validate_json(row[0])

    async def _save_review(
        self, conn: aiosqlite.Connection, review: SemanticReview
    ) -> None:
        await conn.execute(
            "UPDATE semantic_reviews SET status = ?, data = ? WHERE project_id = ? AND review_id = ?",
            (
                review.status,
                review.model_dump_json(),
                review.project_id,
                review.review_id,
            ),
        )

    async def _create_semantic_review(
        self, conn: aiosqlite.Connection, project_id: str, plan_version_id: str, content: dict[str, Any]
    ) -> SemanticReview:
        async with conn.execute(
            "SELECT data FROM projects WHERE project_id = ?", (project_id,)
        ) as cursor:
            project_row = await cursor.fetchone()
        if project_row is None:
            raise ValueError("Project not found")
        project = ProjectRecord.model_validate_json(project_row[0])
        review = SemanticReview(
            project_id=project_id,
            plan_version_id=plan_version_id,
            plan_revision=content["plan_revision"],
            content_digest=_digest(content),
            requirements_digest=_digest(content["requirements"]),
            required_assurance=project.required_reviewer_independence,
        )
        evidence = ReviewRevisionEvidence(
            review_id=review.review_id,
            project_id=project_id,
            plan_version_id=plan_version_id,
            fingerprint_version=2,
            plan_revision=review.plan_revision,
            content_digest=review.content_digest,
            requirements_digest=review.requirements_digest,
            content=content,
        )
        await conn.execute(
            "INSERT INTO semantic_reviews (review_id, project_id, plan_version_id, status, created_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                review.review_id, project_id, plan_version_id, review.status,
                review.created_at.isoformat(), review.model_dump_json(),
            ),
        )
        await conn.execute(
            "INSERT INTO semantic_review_evidence (review_id, project_id, data) VALUES (?, ?, ?)",
            (review.review_id, project_id, evidence.model_dump_json()),
        )
        await self._review_audit(
            conn, project_id, "SEMANTIC_REVIEW_CREATED", {"review_id": review.review_id}
        )
        return review

    async def create_semantic_review(
        self, project_id: str, plan_version_id: str
    ) -> SemanticReview:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                content = await self._review_evidence(conn, project_id, plan_version_id)
                review = await self._create_semantic_review(conn, project_id, plan_version_id, content)
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return review

    async def request_semantic_review(
        self, project_id: str, plan_version_id: str, request_key: str
    ) -> SemanticReview:
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_key):
            raise ValueError("Invalid semantic review idempotency key")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await conn.execute(
                    "SELECT r.data FROM semantic_review_requests q "
                    "JOIN semantic_reviews r ON r.review_id = q.review_id AND r.project_id = q.project_id "
                    "WHERE q.project_id = ? AND q.plan_version_id = ? AND q.request_key = ?",
                    (project_id, plan_version_id, request_key),
                )
                row = await cursor.fetchone()
                if row is not None:
                    review = SemanticReview.model_validate_json(row[0])
                else:
                    content = await self._review_evidence(conn, project_id, plan_version_id)
                    await self._invalidate_stale_reviews(conn, project_id, "review requested")
                    cursor = await conn.execute(
                        "SELECT data FROM semantic_reviews WHERE project_id = ? AND plan_version_id = ? "
                        "AND status IN ('PENDING', 'IN_PROGRESS') ORDER BY created_at DESC",
                        (project_id, plan_version_id),
                    )
                    rows = await cursor.fetchall()
                    review = next(
                        (
                            candidate for candidate in (
                                SemanticReview.model_validate_json(item[0]) for item in rows
                            )
                            if candidate.content_digest == _digest(content)
                        ),
                        None,
                    )
                    if review is None:
                        review = await self._create_semantic_review(conn, project_id, plan_version_id, content)
                    await conn.execute(
                        "INSERT INTO semantic_review_requests (project_id, plan_version_id, request_key, review_id) "
                        "VALUES (?, ?, ?, ?)",
                        (project_id, plan_version_id, request_key, review.review_id),
                    )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return review

    async def get_semantic_review(
        self, project_id: str, review_id: str
    ) -> SemanticReview:
        return await self._get_review(await self._conn(), project_id, review_id)

    async def list_semantic_reviews(
        self, project_id: str, plan_version_id: str | None = None
    ) -> list[SemanticReview]:
        conn = await self._conn()
        query = "SELECT data FROM semantic_reviews WHERE project_id = ?"
        params: tuple[Any, ...] = (project_id,)
        if plan_version_id:
            query += " AND plan_version_id = ?"
            params += (plan_version_id,)
        async with conn.execute(
            query + " ORDER BY created_at, review_id", params
        ) as cursor:
            return [
                SemanticReview.model_validate_json(row[0])
                for row in await cursor.fetchall()
            ]

    async def list_recoverable_semantic_reviews(self) -> list[SemanticReview]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT DISTINCT r.data, l.expires_at FROM semantic_reviews r "
            "JOIN semantic_review_requests q ON q.review_id = r.review_id AND q.project_id = r.project_id "
            "LEFT JOIN authoritative_leases l ON l.lease_key = "
            "'semantic-review:' || r.project_id || ':' || r.plan_version_id "
            "WHERE r.status IN ('PENDING', 'IN_PROGRESS')"
        ) as cursor:
            rows = await cursor.fetchall()
        now = datetime.now(timezone.utc)
        recoverable = []
        for data, expires_at in rows:
            if expires_at is not None:
                try:
                    expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                    if expiry.tzinfo is None:
                        raise ValueError("Lease expiration is not timezone-aware")
                except ValueError as exc:
                    raise ValueError("Invalid semantic review lease expiration") from exc
                if expiry > now:
                    continue
            recoverable.append(SemanticReview.model_validate_json(data))
        return recoverable

    async def get_current_review_evidence(
        self, project_id: str, review_id: str
    ) -> ReviewRevisionEvidence:
        conn = await self._conn()
        async with conn.execute(
            "SELECT data FROM semantic_review_evidence WHERE project_id = ? AND review_id = ?",
            (project_id, review_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise ValueError("Review evidence not found")
        return ReviewRevisionEvidence.model_validate_json(row[0])

    async def _valid_stored_evidence(self, review: SemanticReview) -> bool:
        try:
            evidence = await self.get_current_review_evidence(
                review.project_id, review.review_id
            )
        except (ValueError, ValidationError):
            return False
        requirements = evidence.content.get("requirements")
        return (
            isinstance(requirements, list)
            and evidence.review_id == review.review_id
            and evidence.project_id == review.project_id
            and evidence.plan_version_id == review.plan_version_id
            and evidence.plan_revision == review.plan_revision
            and evidence.fingerprint_version == 2
            and evidence.content.get("fingerprint_version") == 2
            and evidence.content_digest
            == review.content_digest
            == _digest(evidence.content)
            and evidence.requirements_digest
            == review.requirements_digest
            == _digest(requirements)
        )

    async def _require_fresh_review(
        self, conn: aiosqlite.Connection, review: SemanticReview
    ) -> None:
        if not await self._valid_stored_evidence(review):
            raise ValueError("Review evidence is missing or invalid")
        if (
            _digest(
                await self._review_evidence(
                    conn, review.project_id, review.plan_version_id
                )
            )
            != review.content_digest
        ):
            raise ValueError("Review evidence is stale")

    async def evaluate_review_freshness(self, project_id: str, review_id: str) -> bool:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN")
            try:
                review = await self._get_review(conn, project_id, review_id)
                if review.status in (
                    "INVALIDATED",
                    "SUPERSEDED",
                    "FAILED",
                    "CANCELLED",
                ) or not await self._valid_stored_evidence(review):
                    fresh = False
                else:
                    try:
                        content = await self._review_evidence(
                            conn, project_id, review.plan_version_id
                        )
                        fresh = _digest(content) == review.content_digest
                    except ValueError:
                        fresh = False
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return fresh

    async def _invalidate_stale_reviews(
        self, conn: aiosqlite.Connection, project_id: str, operation: str
    ) -> None:
        async with conn.execute(
            "SELECT data FROM semantic_reviews WHERE project_id = ? AND status IN ('PENDING','IN_PROGRESS','COMPLETED')",
            (project_id,),
        ) as cursor:
            reviews = [
                SemanticReview.model_validate_json(row[0])
                for row in await cursor.fetchall()
            ]
        for review in reviews:
            try:
                current = await self._review_evidence(
                    conn, project_id, review.plan_version_id
                )
                current_digest = _digest(current)
            except ValueError:
                current_digest = None
            if current_digest != review.content_digest:
                updated = review.model_copy(
                    update={
                        "status": "INVALIDATED",
                        "invalidated_at": datetime.now(timezone.utc),
                        "invalidation_reason": f"Material change: {operation}",
                    }
                )
                await self._save_review(conn, updated)
                await self._review_audit(
                    conn,
                    project_id,
                    "SEMANTIC_REVIEW_INVALIDATED",
                    {
                        "review_id": review.review_id,
                        "operation": operation,
                        "previous_digest": review.content_digest,
                        "current_digest": current_digest,
                        "previous_revision": review.plan_revision,
                        "current_revision": current["plan_revision"]
                        if current_digest
                        else None,
                    },
                )

    async def _transition_review(
        self,
        project_id: str,
        review_id: str,
        target: str,
        *,
        reason: str = "",
        reviewer_assignment_id: str | None = None,
        reviewer_provider: str | None = None,
        reviewer_model: str | None = None,
        reviewer_execution_id: str | None = None,
    ) -> SemanticReview:
        allowed = {
            "IN_PROGRESS": {"PENDING"},
            "FAILED": {"PENDING", "IN_PROGRESS"},
            "CANCELLED": {"PENDING", "IN_PROGRESS"},
            "INVALIDATED": {"PENDING", "IN_PROGRESS", "COMPLETED"},
        }
        if target not in allowed:
            raise ValueError("Invalid review transition")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                review = await self._get_review(conn, project_id, review_id)
                if review.status not in allowed[target]:
                    raise ValueError("Invalid review transition")
                now = datetime.now(timezone.utc)
                updates: dict[str, Any] = {"status": target}
                if target == "IN_PROGRESS":
                    await self._require_fresh_review(conn, review)
                    updates["started_at"] = now
                    identity = (
                        reviewer_assignment_id,
                        reviewer_provider,
                        reviewer_model,
                        reviewer_execution_id,
                    )
                    if any(identity):
                        if not all(identity):
                            raise ValueError(
                                "Reviewer assignment, provider, model, and execution are all required"
                            )
                        async with conn.execute(
                            "SELECT data FROM assignment_decisions WHERE decision_id = ?",
                            (reviewer_assignment_id,),
                        ) as cursor:
                            assignment_row = await cursor.fetchone()
                        if assignment_row is None:
                            raise ValueError("Reviewer assignment not found")
                        assignment = AssignmentDecision.model_validate_json(
                            assignment_row[0]
                        )
                        if (
                            assignment.role != "reviewer"
                            or assignment.selected_provider != reviewer_provider
                            or assignment.selected_model != reviewer_model
                            or assignment.run_id != reviewer_execution_id
                        ):
                            raise ValueError(
                                "Reviewer identity does not match the assignment"
                            )
                        async with conn.execute(
                            "SELECT 1 FROM governance_audit_log WHERE project_id = ? AND action = 'assignment_decision' "
                            "AND json_extract(data, '$.details.decision_id') = ? LIMIT 1",
                            (project_id, reviewer_assignment_id),
                        ) as cursor:
                            if await cursor.fetchone() is None:
                                raise ValueError(
                                    "Reviewer assignment is not attributable to this project"
                                )
                        async with conn.execute(
                            "SELECT data FROM project_plan_versions WHERE project_id = ? AND plan_version_id = ?",
                            (project_id, review.plan_version_id),
                        ) as cursor:
                            plan_row = await cursor.fetchone()
                        if plan_row is None:
                            raise ValueError("PlanVersion not found")
                        provenance = PlanVersion.model_validate_json(
                            plan_row[0]
                        ).generation_provenance
                        if (
                            provenance
                            and provenance.execution_id == reviewer_execution_id
                        ):
                            raise ValueError("Planning execution cannot review itself")
                        updates.update(
                            {
                                "reviewer_assignment_id": reviewer_assignment_id,
                                "reviewer_provider": reviewer_provider,
                                "reviewer_model": reviewer_model,
                                "reviewer_execution_id": reviewer_execution_id,
                            }
                        )
                if target == "INVALIDATED":
                    if not reason.strip():
                        raise ValueError("Invalidation requires a reason")
                    clean, _ = redact_payload(reason)
                    updates.update(
                        {"invalidated_at": now, "invalidation_reason": clean}
                    )
                result = review.model_copy(update=updates)
                await self._save_review(conn, result)
                await self._review_audit(
                    conn,
                    project_id,
                    f"SEMANTIC_REVIEW_{target}",
                    {"review_id": review_id, "reason": reason},
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return result

    async def start_semantic_review(
        self,
        project_id: str,
        review_id: str,
        *,
        reviewer_assignment_id: str | None = None,
        reviewer_provider: str | None = None,
        reviewer_model: str | None = None,
        reviewer_execution_id: str | None = None,
    ) -> SemanticReview:
        return await self._transition_review(
            project_id,
            review_id,
            "IN_PROGRESS",
            reviewer_assignment_id=reviewer_assignment_id,
            reviewer_provider=reviewer_provider,
            reviewer_model=reviewer_model,
            reviewer_execution_id=reviewer_execution_id,
        )

    async def invalidate_semantic_review(
        self, project_id: str, review_id: str, reason: str
    ) -> SemanticReview:
        return await self._transition_review(
            project_id, review_id, "INVALIDATED", reason=reason
        )

    async def fail_semantic_review(
        self, project_id: str, review_id: str, reason: str
    ) -> SemanticReview:
        return await self._transition_review(
            project_id, review_id, "FAILED", reason=reason
        )

    async def cancel_semantic_review(
        self, project_id: str, review_id: str, reason: str
    ) -> SemanticReview:
        return await self._transition_review(
            project_id, review_id, "CANCELLED", reason=reason
        )

    async def supersede_semantic_review(
        self, project_id: str, review_id: str, replacement_id: str
    ) -> SemanticReview:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                review = await self._get_review(conn, project_id, review_id)
                replacement = await self._get_review(conn, project_id, replacement_id)
                if (
                    review_id == replacement_id
                    or review.plan_version_id != replacement.plan_version_id
                    or review.status
                    not in ("COMPLETED", "INVALIDATED", "FAILED", "CANCELLED")
                    or replacement.created_at < review.created_at
                ):
                    raise ValueError("Invalid replacement review")
                result = review.model_copy(
                    update={"status": "SUPERSEDED", "superseded_by": replacement_id}
                )
                await self._save_review(conn, result)
                await self._review_audit(
                    conn,
                    project_id,
                    "SEMANTIC_REVIEW_SUPERSEDED",
                    {
                        "review_id": review_id,
                        "replacement_id": replacement_id,
                    },
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return result

    async def record_review_findings(
        self, project_id: str, review_id: str, findings: list[SemanticReviewFinding]
    ) -> None:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                review = await self._get_review(conn, project_id, review_id)
                if review.status != "IN_PROGRESS":
                    raise ValueError("Review must be in progress")
                await self._require_fresh_review(conn, review)
                evidence = await self.get_current_review_evidence(project_id, review_id)
                reqs = {r["ref_code"] for r in evidence.content["requirements"]}
                items = {
                    w["work_item_id"]
                    for w in evidence.content["work_items"]
                    if w["in_plan"]
                }
                for finding in findings:
                    if (
                        finding.project_id != project_id
                        or finding.review_id != review_id
                    ):
                        raise ValueError("Finding belongs to another review or project")
                    if finding.requirement_ref not in reqs or not set(
                        finding.work_item_ids
                    ).issubset(items):
                        raise ValueError(
                            "Finding references unknown requirement or work item"
                        )
                    clean, _ = redact_payload(finding.model_dump(mode="json"))
                    safe = SemanticReviewFinding.model_validate(clean)
                    async with conn.execute(
                        "SELECT data FROM semantic_review_findings WHERE finding_id = ?",
                        (safe.finding_id,),
                    ) as cursor:
                        existing = await cursor.fetchone()
                    if existing is not None:
                        if (
                            SemanticReviewFinding.model_validate_json(existing[0])
                            != safe
                        ):
                            raise ValueError("Finding identifier already exists")
                        continue
                    await conn.execute(
                        "INSERT INTO semantic_review_findings (finding_id, review_id, project_id, data) VALUES (?, ?, ?, ?)",
                        (
                            safe.finding_id,
                            review_id,
                            project_id,
                            safe.model_dump_json(),
                        ),
                    )
                await self._review_audit(
                    conn,
                    project_id,
                    "SEMANTIC_REVIEW_FINDINGS_REGISTERED",
                    {
                        "review_id": review_id,
                        "count": len(findings),
                    },
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def list_review_findings(
        self, project_id: str, review_id: str
    ) -> list[SemanticReviewFinding]:
        conn = await self._conn()
        await self._get_review(conn, project_id, review_id)
        async with conn.execute(
            "SELECT data FROM semantic_review_findings WHERE project_id = ? AND review_id = ? ORDER BY finding_id",
            (project_id, review_id),
        ) as cursor:
            return [
                SemanticReviewFinding.model_validate_json(row[0])
                for row in await cursor.fetchall()
            ]

    async def record_requirement_coverage(
        self, project_id: str, review_id: str, records: list[RequirementCoverageRecord]
    ) -> None:
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                review = await self._get_review(conn, project_id, review_id)
                if review.status != "IN_PROGRESS":
                    raise ValueError("Review must be in progress")
                await self._require_fresh_review(conn, review)
                evidence = await self.get_current_review_evidence(project_id, review_id)
                reqs = {r["knowledge_id"]: r for r in evidence.content["requirements"]}
                items = {
                    w["work_item_id"]: w
                    for w in evidence.content["work_items"]
                    if w["in_plan"]
                }
                for record in records:
                    req = reqs.get(record.requirement_id)
                    if (
                        record.project_id != project_id
                        or record.review_id != review_id
                        or record.plan_version_id != review.plan_version_id
                        or req is None
                        or record.requirement_revision != req["revision"]
                        or not set(record.work_item_ids).issubset(items)
                    ):
                        raise ValueError(
                            "Coverage references another project, review, revision, or work item"
                        )
                    linked = {
                        item_id
                        for item_id, item in items.items()
                        if req["ref_code"] in item["related_requirements"]
                        or req["knowledge_id"] in item["related_requirements"]
                    }
                    if not set(record.work_item_ids).issubset(linked) or (
                        record.reference_coverage == "REFERENCED"
                    ) != bool(linked):
                        raise ValueError(
                            "Coverage does not match requirement references"
                        )
                    clean, _ = redact_payload(record.model_dump(mode="json"))
                    safe = RequirementCoverageRecord.model_validate(clean)
                    async with conn.execute(
                        "SELECT data FROM semantic_review_coverage WHERE review_id = ? AND requirement_id = ?",
                        (review_id, safe.requirement_id),
                    ) as cursor:
                        existing = await cursor.fetchone()
                    if existing is not None:
                        if (
                            RequirementCoverageRecord.model_validate_json(existing[0])
                            != safe
                        ):
                            raise ValueError(
                                "Coverage for this requirement already exists"
                            )
                        continue
                    await conn.execute(
                        "INSERT INTO semantic_review_coverage (review_id, project_id, requirement_id, data) VALUES (?, ?, ?, ?)",
                        (
                            review_id,
                            project_id,
                            safe.requirement_id,
                            safe.model_dump_json(),
                        ),
                    )
                await self._review_audit(
                    conn,
                    project_id,
                    "SEMANTIC_REVIEW_COVERAGE_RECORDED",
                    {
                        "review_id": review_id,
                        "count": len(records),
                    },
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def get_requirement_coverage_matrix(
        self, project_id: str, review_id: str
    ) -> list[RequirementCoverageRecord]:
        conn = await self._conn()
        await self._get_review(conn, project_id, review_id)
        async with conn.execute(
            "SELECT data FROM semantic_review_coverage WHERE project_id = ? AND review_id = ? ORDER BY requirement_id",
            (project_id, review_id),
        ) as cursor:
            return [
                RequirementCoverageRecord.model_validate_json(row[0])
                for row in await cursor.fetchall()
            ]

    async def complete_semantic_review(
        self, project_id: str, review_id: str, outcome: ReviewOutcome
    ) -> SemanticReview:
        if outcome not in (
            "PASSED",
            "PASSED_WITH_OBSERVATIONS",
            "CORRECTIONS_REQUIRED",
            "BLOCKED",
        ):
            raise ValueError("Invalid review outcome")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                review = await self._get_review(conn, project_id, review_id)
                if review.status != "IN_PROGRESS":
                    raise ValueError(
                        "Review is not in progress or outcome is not assessed"
                    )
                await self._require_fresh_review(conn, review)
                content = await self._review_evidence(
                    conn, project_id, review.plan_version_id
                )
                matrix = await self.get_requirement_coverage_matrix(
                    project_id, review_id
                )
                if {r.requirement_id for r in matrix} != {
                    r["knowledge_id"] for r in content["requirements"]
                }:
                    raise ValueError("Review coverage is incomplete")
                if any(r.semantic_coverage == "UNREVIEWED" for r in matrix):
                    raise ValueError("Review coverage is incomplete")
                if outcome in ("PASSED", "PASSED_WITH_OBSERVATIONS"):
                    raise ValueError(
                        "Passing outcomes require independently verified reviewer integration"
                    )
                result = review.model_copy(
                    update={
                        "status": "COMPLETED",
                        "outcome": outcome,
                        "completed_at": datetime.now(timezone.utc),
                    }
                )
                await self._save_review(conn, result)
                await self._review_audit(
                    conn,
                    project_id,
                    "SEMANTIC_REVIEW_COMPLETED",
                    {"review_id": review_id, "outcome": outcome},
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return result
