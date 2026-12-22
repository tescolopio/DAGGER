"""Project Planning, Hierarchical Backlog, Sprint Roadmap & Change Impact Engine for DAGGER."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from difflib import SequenceMatcher
from typing import Any
from uuid import uuid4

from dagger.dynamic.capability_registry import ROLE_CAPABILITY_WEIGHTS
from dagger.dynamic.models import STANDARD_ROLES
from dagger.project_schema import (
    ArchitectureTradeoff,
    ChangeRequest,
    ChangeRequestImpact,
    DiscoveryQuestion,
    KnowledgeItem,
    ProjectPlanSnapshot,
    ProjectRecord,
    ReadinessAssessment,
    ReleaseRecord,
    SchedulingStrategy,
    SprintRecord,
    UserDecisionItem,
    WorkItem,
    WorkItemType,
)
from dagger.project_ai import PlanningModelResponse
from dagger.project_security import (
    check_mvp_coverage,
    detect_duplicate_work_items,
    validate_task_title_specificity,
    validate_work_item_graph,
)


class MissingMVPCoverageError(ValueError):
    def __init__(self, uncovered_refs: list[str]) -> None:
        super().__init__("AI plan proposal does not cover every approved MVP requirement")
        self.uncovered_refs = list(uncovered_refs)


_COMPLEXITY_POINTS: dict[str, int] = {
    "XS": 1,
    "S": 2,
    "M": 3,
    "L": 5,
    "XL": 8,
}

_PRIORITY_RANK: dict[str, int] = {
    "Critical": 0,
    "High": 1,
    "Medium": 2,
    "Low": 3,
}

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "for",
        "to",
        "of",
        "in",
        "on",
        "with",
        "by",
        "is",
        "be",
        "as",
        "at",
        "we",
        "our",
        "use",
        "should",
        "what",
        "which",
        "how",
        "do",
        "does",
        "need",
        "want",
    }
)

_PAID_SERVICE_RE = re.compile(
    r"(?i)\b(paid\s+api|metered\s+api|cloud\s+hosting|aws|gcp|azure|openai\s+api|"
    r"anthropic\s+api|stripe|twilio|sendgrid|managed\s+database|commercial\s+license|"
    r"saas\s+subscription)\b"
)

_FOUNDATIONAL_TYPES: frozenset[str] = frozenset(
    {"project_setup", "architecture_decision", "research"}
)

_VALID_DECISION_STATUSES: frozenset[str] = frozenset(
    {"resolved", "answered", "accepted_recommendation", "delegated"}
)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if t not in _STOPWORDS}


def _similarity(text_a: str, text_b: str) -> float:
    tok_a = _tokens(text_a)
    tok_b = _tokens(text_b)
    union = tok_a | tok_b
    jaccard = (len(tok_a & tok_b) / len(union)) if union else 0.0
    seq = SequenceMatcher(None, (text_a or "").lower().strip(), (text_b or "").lower().strip()).ratio()
    return max(jaccard, seq)


def _sanitize_mermaid_label(text: str) -> str:
    cleaned = re.sub(r'["<>`\[\]{}]', "", (text or "").strip())
    return re.sub(r"\s+", " ", cleaned)[:64] or "Component"


def _ensure_specific_title(title: str, fallback_context: str) -> str:
    ok, _ = validate_task_title_specificity(title)
    if ok:
        return title.strip()
    candidate = f"{title.strip()} for {fallback_context.strip()}".strip()
    ok2, _ = validate_task_title_specificity(candidate)
    if ok2:
        return candidate
    return f"Deliver {fallback_context.strip() or 'project component'} module"


class ProjectPlannerEngine:
    """Generates architecture-grounded plans, dependency-valid backlogs, sprint roadmaps, and CR impacts."""

    def _inspect_role_capabilities(self, dynamic_control_plane: Any = None) -> dict[str, list[str]]:
        """Inspect role capability weights dynamically without hardcoding provider models."""
        weights_map: dict[str, dict[str, float]] = dict(ROLE_CAPABILITY_WEIGHTS)
        if dynamic_control_plane is not None:
            cap_reg = getattr(dynamic_control_plane, "capabilities", None)
            custom_weights = getattr(cap_reg, "role_weights", None)
            if isinstance(custom_weights, dict):
                for role, dims in custom_weights.items():
                    if isinstance(dims, dict):
                        weights_map[role] = dims

        role_caps: dict[str, list[str]] = {}
        for role in STANDARD_ROLES:
            dims = weights_map.get(role, {})
            sorted_dims = sorted(dims.items(), key=lambda kv: kv[1], reverse=True)
            role_caps[role] = [k for k, _ in sorted_dims[:3]] or ["general_reasoning"]
        return role_caps

    def _role_for_item_type(self, item_type: WorkItemType, text: str = "") -> str:
        lower = text.lower()
        if item_type in {"release", "epic", "user_story"}:
            return "project_manager"
        if item_type == "architecture_decision":
            return "lead_architect"
        if item_type == "security_review" or "security" in lower or "auth" in lower:
            return "security_reviewer"
        if item_type == "quality_assurance" or "test" in lower or "qa" in lower:
            return "quality_assurance"
        if item_type == "documentation":
            return "documentation_specialist"
        if item_type == "research":
            return "researcher"
        if item_type == "deployment":
            return "technical_lead"
        return "developer"

    def _make_work_item(
        self,
        *,
        project_id: str,
        ref_code: str,
        title: str,
        description: str,
        item_type: WorkItemType,
        role_caps: dict[str, list[str]],
        parent_id: str | None = None,
        related_requirements: list[str] | None = None,
        priority: str = "Medium",
        complexity: str = "M",
        dependencies: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        definition_of_done: list[str] | None = None,
        test_requirements: list[str] | None = None,
        review_requirements: list[str] | None = None,
        release_id: str | None = None,
        milestone: str | None = None,
    ) -> WorkItem:
        role = self._role_for_item_type(item_type, f"{title} {description}")
        if role not in STANDARD_ROLES:
            role = "developer"
        caps = list(role_caps.get(role, ["general_reasoning"]))
        safe_title = _ensure_specific_title(title, description[:40] or ref_code)

        return WorkItem(
            project_id=project_id,
            ref_code=ref_code,
            title=safe_title,
            description=description,
            item_type=item_type,
            parent_id=parent_id,
            related_requirements=list(related_requirements or []),
            priority=priority if priority in _PRIORITY_RANK else "Medium",
            complexity_estimate=complexity if complexity in _COMPLEXITY_POINTS else "M",
            estimated_resources={
                "story_points": _COMPLEXITY_POINTS.get(complexity, 3),
                "usage_basis": "estimated",
            },
            estimate_confidence="estimated",
            dependencies=list(dependencies or []),
            acceptance_criteria=list(
                acceptance_criteria
                or [f"Implementation satisfies {safe_title} without regressions."]
            ),
            definition_of_done=list(
                definition_of_done
                or [
                    "Code and configuration reviewed",
                    "Automated tests passing",
                    "Documentation updated if behavior changed",
                ]
            ),
            required_capabilities=caps,
            recommended_role=role,
            assignment_status="recommended",
            release_id=release_id,
            milestone=milestone,
            test_requirements=list(
                test_requirements or [f"Verify {safe_title} with targeted automated tests."]
            ),
            review_requirements=list(
                review_requirements or [f"Peer/QA review for {safe_title}."]
            ),
        )

    def _build_mermaid_architecture(
        self, project: ProjectRecord, components: list[dict[str, Any]], integrations: list[str]
    ) -> str:
        lines = ["flowchart TD"]
        proj_label = _sanitize_mermaid_label(project.name)
        lines.append(f'    USER["User / Operator"] --> UI["{proj_label} Interface"]')
        prev_id = "UI"
        for idx, comp in enumerate(components[:5], start=1):
            cid = f"COMP{idx}"
            label = _sanitize_mermaid_label(comp.get("name", f"Module {idx}"))
            lines.append(f'    {prev_id} --> {cid}["{label}"]')
            prev_id = cid
        lines.append(f'    {prev_id} --> STORE["Persistent Storage (SQLite WAL)"]')
        for idx, integ in enumerate(integrations[:3], start=1):
            iid = f"EXT{idx}"
            ilabel = _sanitize_mermaid_label(integ)
            lines.append(f'    {prev_id} -.-> {iid}["{ilabel}"]')
        return "\n".join(lines)

    def _extract_expenditure_items(
        self,
        project: ProjectRecord,
        knowledge_items: list[KnowledgeItem],
        questions: list[DiscoveryQuestion],
    ) -> list[dict[str, Any]]:
        expenditure: list[dict[str, Any]] = []
        seen: set[str] = set()

        texts: list[tuple[str, str]] = [("project_description", project.description)]
        for ki in knowledge_items:
            if ki.validation_status != "rejected" and ki.provenance != "rejected":
                texts.append((ki.ref_code, f"{ki.title} {ki.description}"))
        for q in questions:
            if q.answer_value:
                texts.append((q.question_id, f"{q.prompt} {q.answer_value}"))

        for source_ref, text in texts:
            for match in _PAID_SERVICE_RE.finditer(text or ""):
                label = match.group(0).strip()
                key = label.lower()
                if key in seen:
                    continue
                seen.add(key)
                expenditure.append(
                    {
                        "item": label,
                        "source_ref": source_ref,
                        "category": "external_paid_service",
                        "estimated_cost_usd": None,
                        "usage_basis": "unknown",
                        "requires_user_approval": True,
                        "approved": False,
                        "rationale": f"Detected implied paid/metered dependency '{label}' in {source_ref}.",
                    }
                )
        return expenditure

    def generate_plan_snapshot(
        self,
        project: ProjectRecord,
        knowledge_items: list[KnowledgeItem],
        questions: list[DiscoveryQuestion],
        readiness: ReadinessAssessment,
        dynamic_control_plane: Any = None,
        strategy: SchedulingStrategy = "milestone_based",
    ) -> tuple[ProjectPlanSnapshot, list[ReleaseRecord], list[SprintRecord], list[WorkItem]]:
        """Generate a complete ProjectPlanSnapshot, releases, dependency-ordered sprints, and backlog."""
        role_caps = self._inspect_role_capabilities(dynamic_control_plane)
        active_items = [
            ki
            for ki in knowledge_items
            if ki.validation_status != "rejected" and ki.provenance != "rejected"
        ]

        objectives = [
            f"{ki.ref_code}: {ki.title}"
            for ki in active_items
            if ki.kind in {"objective", "charter", "release_objective"}
        ]
        if not objectives:
            objectives = [
                f"Deliver {project.name}: {project.description or 'core project capabilities'}"
            ]

        mvp_items = [ki for ki in active_items if ki.mvp]
        future_items = [
            ki for ki in active_items if (not ki.mvp) or ki.provenance == "deferred"
        ]

        mvp_scope = [f"{ki.ref_code}: {ki.title}" for ki in mvp_items] or [
            f"Core MVP delivery for {project.name}"
        ]
        out_of_scope = [
            f"{ki.ref_code}: {ki.title}"
            for ki in active_items
            if ki.kind == "scope_boundary" and not ki.mvp
        ]
        future_releases = [f"{ki.ref_code}: {ki.title}" for ki in future_items]

        constraints = [ki for ki in active_items if ki.kind in {"constraint", "nfr"}]
        integrations = [
            ki.title
            for ki in active_items
            if "integrat" in ki.title.lower() or "api" in ki.description.lower()
        ]
        security_controls = [
            f"{ki.ref_code}: {ki.title}"
            for ki in active_items
            if "security" in ki.title.lower()
            or "auth" in ki.title.lower()
            or "privacy" in ki.title.lower()
        ] or [
            "Validate all untrusted inputs and redact secrets before persistence",
            "Enforce explicit user approval gates before development or paid API activation",
        ]

        tech_stack = ["Python 3.12+", "Pydantic v2", "SQLite (WAL mode)"]
        if any("frontend" in (ki.title + ki.description).lower() or "ui" in ki.title.lower() for ki in active_items):
            tech_stack.append("TypeScript / React")
        if any("docker" in (ki.title + ki.description).lower() for ki in active_items):
            tech_stack.append("Docker")

        components = [
            {
                "name": "Control Plane & Domain Services",
                "responsibility": "Core business logic, validation, and state transitions.",
            },
            {
                "name": "Persistence & Audit Store",
                "responsibility": "Transactional SQLite WAL storage and audit trail.",
            },
            {
                "name": "Verification & QA Harness",
                "responsibility": "Automated unit, integration, and security regression checks.",
            },
        ]
        data_model = [
            {"entity": "ProjectRecord", "purpose": "Project lifecycle metadata and authorization state"},
            {"entity": "KnowledgeItem", "purpose": "Requirements, constraints, decisions, and provenance"},
            {"entity": "WorkItem", "purpose": "Hierarchical deliverable graph and execution evidence"},
            {"entity": "SprintRecord", "purpose": "Topologically ordered execution milestones"},
        ]

        risks = [
            {
                "risk": ki.title,
                "ref_code": ki.ref_code,
                "severity": "medium",
            }
            for ki in active_items
            if ki.kind == "risk"
        ]
        if readiness.contradiction_count > 0:
            risks.append(
                {
                    "risk": f"{readiness.contradiction_count} unresolved requirement contradiction(s)",
                    "severity": "high",
                }
            )
        if not risks:
            risks.append(
                {
                    "risk": "Scope creep or unverified assumptions during implementation",
                    "severity": "medium",
                }
            )

        mitigations = [
            "Resolve blocking discovery questions and contradictions before development authorization",
            "Enforce Sprint 0 architecture and environment verification prior to feature delivery",
        ]

        tradeoffs = [
            ArchitectureTradeoff(
                topic="Persistence Engine",
                chosen_option="SQLite in WAL mode",
                alternatives=["PostgreSQL server", "In-memory store"],
                rationale="Zero external service cost, deterministic local state, and atomic transactions.",
                risks=["Single-node write concurrency limits if scaled horizontally"],
            ),
            ArchitectureTradeoff(
                topic="Scheduling Strategy",
                chosen_option=strategy,
                alternatives=[
                    m
                    for m in (
                        "milestone_based",
                        "time_based",
                        "resource_capacity_based",
                        "continuous_delivery",
                        "manual_progression",
                    )
                    if m != strategy
                ],
                rationale=f"Aligned with project scheduling preference '{strategy}' while preserving topological dependency order.",
                risks=["Capacity misestimation if velocity is not yet empirically measured"],
            ),
        ]

        expenditure_items = self._extract_expenditure_items(project, active_items, questions)

        # Releases
        mvp_release = ReleaseRecord(
            project_id=project.project_id,
            name=f"{project.name} MVP",
            version="0.1.0",
            objective="Deliver all approved MVP requirements with verified quality and security gates.",
            is_mvp=True,
        )
        releases: list[ReleaseRecord] = [mvp_release]
        future_release: ReleaseRecord | None = None
        if future_items:
            future_release = ReleaseRecord(
                project_id=project.project_id,
                name=f"{project.name} Post-MVP",
                version="0.2.0",
                objective="Deliver deferred and post-MVP enhancements.",
                is_mvp=False,
            )
            releases.append(future_release)

        # Hierarchical Backlog Construction
        work_items: list[WorkItem] = []

        # Release item
        rel_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="REL-001",
            title=f"Release {mvp_release.version} MVP Delivery",
            description=mvp_release.objective,
            item_type="release",
            role_caps=role_caps,
            priority="Critical",
            complexity="L",
            release_id=mvp_release.release_id,
            milestone="MVP",
        )
        work_items.append(rel_item)

        # Sprint 0 Foundational Items
        setup_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="SETUP-001",
            title=f"Initialize {project.name} workspace and CI baseline",
            description=f"Prepare repository structure, test runner, and baseline configuration for {project.name}.",
            item_type="project_setup",
            role_caps=role_caps,
            parent_id=rel_item.work_item_id,
            priority="Critical",
            complexity="S",
            release_id=mvp_release.release_id,
            milestone="Sprint 0",
        )
        adr_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="ADR-001",
            title=f"Finalize {project.name} system architecture and data boundaries",
            description="Document component boundaries, data schema, and security controls.",
            item_type="architecture_decision",
            role_caps=role_caps,
            parent_id=rel_item.work_item_id,
            priority="Critical",
            complexity="M",
            dependencies=[setup_item.work_item_id],
            release_id=mvp_release.release_id,
            milestone="Sprint 0",
        )
        research_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="RES-001",
            title=f"Validate {project.name} technical constraints and dependencies",
            description="Verify external dependencies, runtime compatibility, and constraint feasibility.",
            item_type="research",
            role_caps=role_caps,
            parent_id=rel_item.work_item_id,
            priority="High",
            complexity="S",
            dependencies=[setup_item.work_item_id],
            release_id=mvp_release.release_id,
            milestone="Sprint 0",
        )
        work_items.extend([setup_item, adr_item, research_item])

        # Epic for MVP delivery
        mvp_epic = self._make_work_item(
            project_id=project.project_id,
            ref_code="EPIC-001",
            title=f"Deliver {project.name} Core MVP Capabilities",
            description="Epic covering all approved MVP requirements and acceptance criteria.",
            item_type="epic",
            role_caps=role_caps,
            parent_id=rel_item.work_item_id,
            priority="Critical",
            complexity="XL",
            dependencies=[adr_item.work_item_id],
            release_id=mvp_release.release_id,
            milestone="MVP",
        )
        work_items.append(mvp_epic)

        # Cover every approved MVP requirement (and any MVP requirement/NFR items)
        req_items = [
            ki
            for ki in active_items
            if ki.mvp and (ki.validation_status == "approved" or ki.kind in {"requirement", "nfr", "acceptance_criterion"})
        ]
        if not req_items and mvp_items:
            req_items = mvp_items[:1]

        story_ids: list[str] = []
        seen_titles: set[str] = set()
        for idx, ki in enumerate(req_items, start=1):
            base_title = ki.title.strip()
            words = base_title.split()
            short_kw = " ".join(words[:2])
            tail_kw = " ".join(words[-2:]) if len(words) > 2 else short_kw
            story_title = _ensure_specific_title(f"{base_title} ({ki.ref_code})", ki.ref_code)
            if story_title.lower() in seen_titles:
                story_title = f"{story_title} ({idx})"
            seen_titles.add(story_title.lower())

            story = self._make_work_item(
                project_id=project.project_id,
                ref_code=f"US-{idx:03d}",
                title=story_title,
                description=ki.description or f"End-to-end user story for {ki.ref_code}: {base_title}.",
                item_type="user_story",
                role_caps=role_caps,
                parent_id=mvp_epic.work_item_id,
                related_requirements=[ki.ref_code],
                priority="Critical" if ki.kind == "requirement" else "High",
                complexity="M",
                dependencies=[adr_item.work_item_id],
                acceptance_criteria=ki.acceptance_criteria or [f"{ki.ref_code} behavior verified end-to-end."],
                release_id=mvp_release.release_id,
                milestone="MVP",
            )
            task = self._make_work_item(
                project_id=project.project_id,
                ref_code=f"TASK-{idx:03d}",
                title=_ensure_specific_title(f"Build {ki.ref_code} {short_kw} module", ki.ref_code),
                description=f"Domain service implementation, schema validation, and persistence for {ki.ref_code}.",
                item_type="task",
                role_caps=role_caps,
                parent_id=story.work_item_id,
                related_requirements=[ki.ref_code],
                priority="High",
                complexity="M",
                dependencies=[story.work_item_id],
                release_id=mvp_release.release_id,
                milestone="MVP",
            )
            subtask = self._make_work_item(
                project_id=project.project_id,
                ref_code=f"SUB-{idx:03d}",
                title=_ensure_specific_title(f"Pytest {ki.ref_code} {tail_kw} spec", ki.ref_code),
                description=f"Deterministic unit assertions covering {ki.ref_code} boundary conditions.",
                item_type="subtask",
                role_caps=role_caps,
                parent_id=task.work_item_id,
                related_requirements=[ki.ref_code],
                priority="Medium",
                complexity="S",
                dependencies=[task.work_item_id],
                release_id=mvp_release.release_id,
                milestone="MVP",
            )
            work_items.extend([story, task, subtask])
            story_ids.append(subtask.work_item_id)

        # Cross-cutting Security, QA, Documentation, Deployment items
        final_deps = story_ids or [adr_item.work_item_id]
        sec_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="SEC-001",
            title=f"Conduct {project.name} security and secret-handling review",
            description="Audit input sanitization, credential isolation, and authorization gates.",
            item_type="security_review",
            role_caps=role_caps,
            parent_id=mvp_epic.work_item_id,
            priority="Critical",
            complexity="M",
            dependencies=final_deps,
            release_id=mvp_release.release_id,
            milestone="MVP",
        )
        qa_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="QA-001",
            title=f"Execute {project.name} end-to-end QA verification suite",
            description="Run full regression, acceptance criteria, and readiness gate checks.",
            item_type="quality_assurance",
            role_caps=role_caps,
            parent_id=mvp_epic.work_item_id,
            priority="Critical",
            complexity="M",
            dependencies=[sec_item.work_item_id],
            release_id=mvp_release.release_id,
            milestone="MVP",
        )
        doc_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="DOC-001",
            title=f"Publish {project.name} operator and architecture documentation",
            description="Document setup, configuration, APIs, and operational runbooks.",
            item_type="documentation",
            role_caps=role_caps,
            parent_id=mvp_epic.work_item_id,
            priority="Medium",
            complexity="S",
            dependencies=[qa_item.work_item_id],
            release_id=mvp_release.release_id,
            milestone="MVP",
        )
        dep_item = self._make_work_item(
            project_id=project.project_id,
            ref_code="DEP-001",
            title=f"Prepare {project.name} release packaging and deployment",
            description="Verify build artifacts, rollback plan, and release readiness.",
            item_type="deployment",
            role_caps=role_caps,
            parent_id=rel_item.work_item_id,
            priority="High",
            complexity="S",
            dependencies=[qa_item.work_item_id, doc_item.work_item_id],
            release_id=mvp_release.release_id,
            milestone="MVP",
        )
        work_items.extend([sec_item, qa_item, doc_item, dep_item])

        # Populate child_ids & blocking_ids consistently
        by_id = {wi.work_item_id: wi for wi in work_items}
        for wi in work_items:
            if wi.parent_id and wi.parent_id in by_id:
                parent = by_id[wi.parent_id]
                if wi.work_item_id not in parent.child_ids:
                    parent.child_ids.append(wi.work_item_id)
            for dep_id in wi.dependencies:
                if dep_id in by_id and wi.work_item_id not in by_id[dep_id].blocking_ids:
                    by_id[dep_id].blocking_ids.append(wi.work_item_id)

        # Deduplicate if any accidental overlap occurred
        dups = detect_duplicate_work_items(work_items, similarity_threshold=0.92)
        if dups:
            to_remove = {d["item_b"] for d in dups}
            for wi in work_items:
                while wi.parent_id and wi.parent_id in to_remove:
                    parent_obj = by_id.get(wi.parent_id)
                    wi.parent_id = parent_obj.parent_id if parent_obj else None
            work_items = [wi for wi in work_items if wi.work_item_id not in to_remove]
            valid_ids = {wi.work_item_id for wi in work_items}
            for wi in work_items:
                wi.dependencies = [d for d in wi.dependencies if d in valid_ids]
                wi.child_ids = [c for c in wi.child_ids if c in valid_ids]
                wi.blocking_ids = [b for b in wi.blocking_ids if b in valid_ids]

        # Validate graph & MVP coverage
        graph_check = validate_work_item_graph(work_items)
        if not graph_check["valid"]:
            raise ValueError(f"Invalid work item graph generated: {graph_check}")

        req_dicts = [
            {
                "ref_code": ki.ref_code,
                "project_id": ki.project_id,
                "mvp": ki.mvp,
                "status": ki.validation_status,
                "related_work_items": ki.related_work_items,
            }
            for ki in active_items
        ]
        mvp_coverage = check_mvp_coverage(req_dicts, work_items)

        # Build Sprints
        sprints = self.propose_sprint_plan(project, work_items, strategy=strategy)
        for sp in sprints:
            sp.release_id = mvp_release.release_id
            mvp_release.sprint_ids.append(sp.sprint_id)
            for wid in sp.work_item_ids:
                if wid in by_id:
                    by_id[wid].sprint_id = sp.sprint_id

        total_points = sum(_COMPLEXITY_POINTS.get(wi.complexity_estimate, 3) for wi in work_items)
        resource_estimates = {
            "total_work_items": len(work_items),
            "total_story_points": total_points,
            "sprint_count": len(sprints),
            "confidence": "estimated",
            "token_usage": "unavailable",
            "cost_usd": "unavailable" if not expenditure_items else "estimated",
            "notes": "Effort estimates are heuristic story-point estimates; runtime token/cost usage is unmeasured until execution.",
        }

        release_boundaries = [
            {
                "release_id": r.release_id,
                "name": r.name,
                "version": r.version,
                "is_mvp": r.is_mvp,
                "sprint_ids": list(r.sprint_ids),
            }
            for r in releases
        ]

        snapshot = ProjectPlanSnapshot(
            executive_summary=(
                f"Execution plan for {project.name} ({strategy}) covering {len(mvp_items)} MVP items "
                f"across {len(sprints)} sprints and {len(work_items)} structured work items."
            ),
            objectives=objectives,
            mvp_scope=mvp_scope,
            out_of_scope=out_of_scope,
            future_releases=future_releases,
            tech_stack=tech_stack,
            architecture_overview=(
                f"Modular architecture for {project.name} with isolated control plane, "
                f"SQLite WAL persistence, and explicit governance/approval gates."
            ),
            components=components,
            data_model=data_model,
            integrations=integrations,
            infrastructure=[
                ki.title for ki in constraints if "infra" in ki.title.lower() or "host" in ki.title.lower()
            ]
            or ["Local/workspace execution environment with isolated credentials"],
            security_controls=security_controls,
            external_dependencies=[e["item"] for e in expenditure_items],
            risks=risks,
            mitigations=mitigations,
            testing_strategy="Unit tests per task, integration checks per story, and full QA gate prior to release.",
            deployment_strategy="Staged release packaging after QA, security review, and user approval gate.",
            definition_of_done=[
                "All approved MVP requirements covered and verified",
                "Zero unresolved blocking contradictions or security findings",
                "Automated test suite passing with documented evidence",
            ],
            mermaid_diagrams={
                "architecture": self._build_mermaid_architecture(project, components, integrations)
            },
            tradeoffs=tradeoffs,
            expenditure_items=expenditure_items,
            resource_estimates=resource_estimates,
            mvp_coverage=mvp_coverage,
            release_boundaries=release_boundaries,
        )

        return snapshot, releases, sprints, work_items

    def materialize_ai_plan(
        self,
        project: ProjectRecord,
        proposal: PlanningModelResponse,
        knowledge_items: list[KnowledgeItem],
        questions: list[DiscoveryQuestion],
        *,
        strategy: SchedulingStrategy,
        first_work_item_ref: str,
        dynamic_control_plane: Any = None,
    ) -> tuple[ProjectPlanSnapshot, list[ReleaseRecord], list[SprintRecord], list[WorkItem]]:
        """Turn a validated model proposal into project-scoped, referentially sound records."""
        release_keys = [release.key for release in proposal.releases]
        sprint_keys = [sprint.key for sprint in proposal.sprints]
        item_keys = [item.key for item in proposal.work_items]
        if (
            len(release_keys) != len(set(release_keys))
            or len(sprint_keys) != len(set(sprint_keys))
            or len(item_keys) != len(set(item_keys))
        ):
            raise ValueError("AI plan proposal contains duplicate reference keys")
        if not any(release.is_mvp for release in proposal.releases):
            raise ValueError("AI plan proposal must include an MVP release")

        release_ids = {key: str(uuid4()) for key in release_keys}
        sprint_ids = {key: str(uuid4()) for key in sprint_keys}
        item_ids = {key: str(uuid4()) for key in item_keys}
        releases_by_key = {release.key: release for release in proposal.releases}
        sprints_by_key = {sprint.key: sprint for sprint in proposal.sprints}
        approved_refs = {
            item.ref_code
            for item in knowledge_items
            if item.validation_status == "approved" and item.provenance != "rejected"
        }
        approved_mvp_requirements = [
            item
            for item in knowledge_items
            if item.validation_status == "approved"
            and item.provenance != "rejected"
            and item.mvp
            and item.kind in {"requirement", "nfr", "acceptance_criterion"}
        ]
        ref_prefix, _, ref_number = first_work_item_ref.rpartition("-")
        if not ref_prefix or not ref_number.isdigit():
            raise ValueError("Invalid first work-item reference")

        membership: dict[str, str] = {}
        for sprint in proposal.sprints:
            if sprint.release_key not in release_ids:
                raise ValueError(f"Sprint {sprint.key} references an unknown release")
            for item_key in sprint.work_item_keys:
                if item_key not in item_ids or item_key in membership:
                    raise ValueError(f"Sprint {sprint.key} has an unknown or duplicate work item")
                membership[item_key] = sprint.key
        if set(membership) != set(item_keys):
            raise ValueError("Every work item must belong to exactly one proposed sprint")

        work_items: list[WorkItem] = []
        parent_by_id: dict[str, str | None] = {}
        role_caps = self._inspect_role_capabilities(dynamic_control_plane)
        for offset, item in enumerate(proposal.work_items):
            if item.sprint_key not in sprint_ids or membership[item.key] != item.sprint_key:
                raise ValueError(f"Work item {item.key} has inconsistent sprint membership")
            if item.release_key not in release_ids:
                raise ValueError(f"Work item {item.key} references an unknown release")
            if sprints_by_key[item.sprint_key].release_key != item.release_key:
                raise ValueError(f"Work item {item.key} release does not match its sprint")
            if item.parent_key is not None and item.parent_key not in item_ids:
                raise ValueError(f"Work item {item.key} references an unknown parent")
            if any(dependency not in item_ids for dependency in item.dependency_keys):
                raise ValueError(f"Work item {item.key} references an unknown dependency")
            if item.key in item.dependency_keys or item.parent_key == item.key:
                raise ValueError(f"Work item {item.key} references itself")
            if not set(item.related_requirements).issubset(approved_refs):
                raise ValueError(f"Work item {item.key} references an unapproved requirement")
            if approved_mvp_requirements and item.item_type == "user_story" and not item.related_requirements:
                raise ValueError(f"User story {item.key} must trace to an approved requirement")

            generated = self._make_work_item(
                project_id=project.project_id,
                ref_code=f"{ref_prefix}-{int(ref_number) + offset:03d}",
                title=item.title,
                description=item.description,
                item_type=item.item_type,
                role_caps=role_caps,
                priority=item.priority,
                complexity=item.complexity,
                acceptance_criteria=item.acceptance_criteria,
                definition_of_done=item.definition_of_done,
                test_requirements=item.test_requirements,
                review_requirements=item.review_requirements,
                release_id=release_ids[item.release_key],
                milestone=releases_by_key[item.release_key].name,
            ).model_copy(
                update={
                    "work_item_id": item_ids[item.key],
                    "parent_id": item_ids.get(item.parent_key) if item.parent_key else None,
                    "dependencies": [item_ids[key] for key in item.dependency_keys],
                    "related_requirements": list(item.related_requirements),
                    "sprint_id": sprint_ids[item.sprint_key],
                }
            )
            parent_by_id[generated.work_item_id] = generated.parent_id
            work_items.append(generated)

        for work_item_id in parent_by_id:
            visited: set[str] = set()
            current: str | None = work_item_id
            while current is not None:
                if current in visited:
                    raise ValueError("AI plan proposal contains a parent cycle")
                visited.add(current)
                current = parent_by_id.get(current)

        graph = validate_work_item_graph(work_items)
        if not graph["valid"]:
            raise ValueError("AI plan proposal contains an invalid dependency graph")
        coverage = check_mvp_coverage(
            [
                {
                    "ref_code": item.ref_code,
                    "project_id": item.project_id,
                    "mvp": item.mvp,
                    "status": item.validation_status,
                }
                for item in approved_mvp_requirements
            ],
            work_items,
        )
        if coverage["uncovered_refs"]:
            raise MissingMVPCoverageError(coverage["uncovered_refs"])

        sprints = [
            SprintRecord(
                sprint_id=sprint_ids[sprint.key],
                project_id=project.project_id,
                release_id=release_ids[sprint.release_key],
                name=sprint.name,
                sequence_number=sprint.sequence_number,
                goal=sprint.goal,
                scheduling_strategy=strategy,
                work_item_ids=[item_ids[key] for key in sprint.work_item_keys],
                capacity_points=sprint.capacity_points,
            )
            for sprint in proposal.sprints
        ]
        releases = [
            ReleaseRecord(
                release_id=release_ids[release.key],
                project_id=project.project_id,
                name=release.name,
                version=release.version,
                objective=release.objective,
                is_mvp=release.is_mvp,
                sprint_ids=[
                    sprint_ids[sprint.key]
                    for sprint in proposal.sprints
                    if sprint.release_key == release.key
                ],
            )
            for release in proposal.releases
        ]

        expenditure_context = [
            KnowledgeItem(
                project_id=project.project_id,
                ref_code=f"PLAN-{index:03d}",
                kind="constraint",
                title=value[:200],
                description=value[:4000],
                provenance="ai_recommendation",
                confidence="estimated",
                validation_status="needs_review",
            )
            for index, value in enumerate(
                [
                    *proposal.tech_stack,
                    *proposal.integrations,
                    *proposal.external_dependencies,
                    *proposal.infrastructure,
                ],
                start=1,
            )
        ]
        expenditure_items = self._extract_expenditure_items(
            project,
            [*knowledge_items, *expenditure_context],
            questions,
        )
        snapshot = ProjectPlanSnapshot(
            executive_summary=proposal.executive_summary,
            objectives=proposal.objectives,
            mvp_scope=proposal.mvp_scope,
            out_of_scope=proposal.out_of_scope,
            future_releases=proposal.future_releases,
            tech_stack=proposal.tech_stack,
            architecture_overview=proposal.architecture_overview,
            components=[component.model_dump() for component in proposal.components],
            data_model=[entity.model_dump() for entity in proposal.data_model],
            integrations=proposal.integrations,
            infrastructure=proposal.infrastructure,
            security_controls=proposal.security_controls,
            external_dependencies=list(
                dict.fromkeys([*proposal.external_dependencies, *[item["item"] for item in expenditure_items]])
            ),
            risks=[risk.model_dump() for risk in proposal.risks],
            mitigations=proposal.mitigations,
            testing_strategy=proposal.testing_strategy,
            deployment_strategy=proposal.deployment_strategy,
            definition_of_done=proposal.definition_of_done,
            mermaid_diagrams=proposal.mermaid_diagrams,
            tradeoffs=proposal.tradeoffs,
            expenditure_items=expenditure_items,
            resource_estimates={
                "work_item_count": len(work_items),
                "sprint_count": len(sprints),
                "usage_basis": "estimated",
            },
            mvp_coverage=coverage,
            release_boundaries=[
                {
                    "name": release.name,
                    "version": release.version,
                    "objective": release.objective,
                    "is_mvp": release.is_mvp,
                    "sprint_ids": list(release.sprint_ids),
                }
                for release in releases
            ],
        )
        return snapshot, releases, sprints, work_items

    def propose_sprint_plan(
        self,
        project: ProjectRecord,
        work_items: list[WorkItem],
        strategy: SchedulingStrategy = "milestone_based",
        available_capacity: int | None = None,
    ) -> list[SprintRecord]:
        """Assign work items to Sprint 0 + topologically ordered delivery sprints via Kahn's algorithm."""
        if not work_items:
            return [
                SprintRecord(
                    project_id=project.project_id,
                    name="Sprint 0: Initialization & Architecture",
                    sequence_number=0,
                    goal="Initialize workspace, architecture decisions, and foundational setup.",
                    scheduling_strategy=strategy,
                    capacity_points=0,
                    usage_basis="unavailable",
                )
            ]

        by_id = {wi.work_item_id: wi for wi in work_items}
        in_degree: dict[str, int] = {wi.work_item_id: 0 for wi in work_items}
        dependents: dict[str, list[str]] = defaultdict(list)

        for wi in work_items:
            for dep_id in wi.dependencies:
                if dep_id in by_id and dep_id != wi.work_item_id:
                    in_degree[wi.work_item_id] += 1
                    dependents[dep_id].append(wi.work_item_id)

        # Kahn's algorithm computing topological level
        queue: deque[str] = deque(
            sorted(
                [wid for wid, deg in in_degree.items() if deg == 0],
                key=lambda wid: (_PRIORITY_RANK.get(by_id[wid].priority, 2), by_id[wid].ref_code),
            )
        )
        topo_level: dict[str, int] = {wid: 0 for wid in queue}
        visited_count = 0

        while queue:
            curr = queue.popleft()
            visited_count += 1
            curr_lvl = topo_level[curr]
            for nxt in dependents.get(curr, []):
                topo_level[nxt] = max(topo_level.get(nxt, 0), curr_lvl + 1)
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if visited_count < len(work_items):
            # Fallback for any remaining nodes if caller passed a cyclic graph
            for wid in by_id:
                topo_level.setdefault(wid, 1)

        # Determine capacity per delivery sprint
        if available_capacity is not None and available_capacity > 0:
            cap_limit = available_capacity
        elif strategy == "continuous_delivery":
            cap_limit = 8
        elif strategy == "resource_capacity_based":
            cap_limit = 13
        else:
            cap_limit = 21

        sprint_buckets: dict[int, list[WorkItem]] = defaultdict(list)
        sprint_points: dict[int, int] = defaultdict(int)
        assigned_sprint: dict[str, int] = {}

        # Sort items by topological level first, then priority, then ref_code
        ordered_items = sorted(
            work_items,
            key=lambda wi: (
                topo_level.get(wi.work_item_id, 0),
                _PRIORITY_RANK.get(wi.priority, 2),
                wi.ref_code,
            ),
        )

        for wi in ordered_items:
            wid = wi.work_item_id
            min_sprint = 0
            for dep_id in wi.dependencies:
                if dep_id in assigned_sprint:
                    min_sprint = max(min_sprint, assigned_sprint[dep_id])

            is_foundational = wi.item_type in _FOUNDATIONAL_TYPES or (
                wi.item_type in {"release", "epic"} and min_sprint == 0
            )
            target_sprint = min_sprint if is_foundational else max(1, min_sprint)

            pts = _COMPLEXITY_POINTS.get(wi.complexity_estimate, 3)
            if target_sprint > 0 and strategy in {"resource_capacity_based", "continuous_delivery", "time_based"}:
                while sprint_points[target_sprint] + pts > cap_limit and sprint_buckets[target_sprint]:
                    target_sprint += 1

            assigned_sprint[wid] = target_sprint
            sprint_buckets[target_sprint].append(wi)
            sprint_points[target_sprint] += pts

        # Ensure Sprint 0 always exists
        sprint_buckets.setdefault(0, [])
        sprints: list[SprintRecord] = []
        for seq in sorted(sprint_buckets.keys()):
            items_in_sprint = sprint_buckets[seq]
            pts = sum(_COMPLEXITY_POINTS.get(w.complexity_estimate, 3) for w in items_in_sprint)
            if seq == 0:
                name = "Sprint 0: Initialization & Architecture"
                goal = "Initialize workspace, finalize architecture decisions, and validate constraints."
            elif strategy == "continuous_delivery":
                name = f"Delivery Increment {seq}"
                goal = f"Continuously deliver and verify increment {seq} backlog items."
            else:
                name = f"Sprint {seq}"
                goal = f"Deliver and verify Sprint {seq} scoped work items."

            sprints.append(
                SprintRecord(
                    project_id=project.project_id,
                    name=name,
                    sequence_number=seq,
                    goal=goal,
                    status="Draft",
                    scheduling_strategy=strategy,
                    work_item_ids=[w.work_item_id for w in items_in_sprint],
                    capacity_points=pts,
                    estimated_cost_usd=0.0,
                    usage_basis="estimated" if items_in_sprint else "unavailable",
                    approved=False,
                    progression_gate_met=(strategy != "manual_progression" and seq == 0 and len(items_in_sprint) == 0),
                )
            )

        return sprints

    def assess_change_request(
        self,
        project: ProjectRecord,
        cr: ChangeRequest,
        knowledge_items: list[KnowledgeItem],
        work_items: list[WorkItem],
        sprints: list[SprintRecord],
    ) -> ChangeRequestImpact:
        """Assess CR impact on requirements, ADRs, tests, sprints, while preserving Done work."""
        cr_text = f"{cr.title} {cr.description} {cr.proposed_changes}"
        cr_tokens = _tokens(cr_text)

        affected_requirements: list[str] = []
        affected_adrs: list[str] = []
        for ki in knowledge_items:
            ki_text = f"{ki.ref_code} {ki.title} {ki.description}"
            if ki.ref_code in cr_text or len(cr_tokens & _tokens(ki_text)) >= 2 or _similarity(cr_text, ki_text) >= 0.45:
                affected_requirements.append(ki.ref_code)
                if ki.kind in {"architecture_decision", "decision"} or ki.ref_code.startswith("ADR-"):
                    affected_adrs.append(ki.ref_code)

        completed_work_preserved: list[str] = []
        affected_work_items: list[str] = []
        affected_tests: list[str] = []
        affected_sprint_ids: set[str] = set()
        effort_points_delta = 0

        for wi in work_items:
            wi_text = f"{wi.ref_code} {wi.title} {wi.description}"
            rel_match = any(r in affected_requirements for r in wi.related_requirements)
            text_match = wi.ref_code in cr_text or len(cr_tokens & _tokens(wi_text)) >= 2 or _similarity(cr_text, wi_text) >= 0.45

            if wi.status == "Done":
                # NEVER recommend discarding completed work
                if rel_match or text_match:
                    completed_work_preserved.append(wi.ref_code)
                continue

            if wi.status == "Cancelled":
                continue

            if rel_match or text_match:
                affected_work_items.append(wi.ref_code)
                effort_points_delta += _COMPLEXITY_POINTS.get(wi.complexity_estimate, 3)
                if wi.sprint_id:
                    affected_sprint_ids.add(wi.sprint_id)
                if wi.item_type == "architecture_decision" and wi.ref_code not in affected_adrs:
                    affected_adrs.append(wi.ref_code)
                if wi.item_type == "quality_assurance" or wi.test_requirements:
                    affected_tests.append(wi.ref_code)

        sprint_names = [
            sp.name for sp in sprints if sp.sprint_id in affected_sprint_ids
        ] or list(affected_sprint_ids)

        proposed_additions = [f"Add incremental task/tests for CR '{cr.title}'"]
        proposed_modifications = [f"Update {ref}" for ref in affected_work_items[:5]]
        proposed_deferrals: list[str] = []
        if effort_points_delta > 8:
            proposed_deferrals.append("Consider deferring non-critical post-MVP items to preserve sprint capacity.")

        risk_parts = [
            f"Preserved {len(completed_work_preserved)} completed (Done) item(s): {completed_work_preserved or 'none'}.",
            f"Affected ADRs: {affected_adrs or 'none'}.",
            f"Affected tests/QA: {affected_tests or 'none'}.",
            f"Proposed additions: {proposed_additions}.",
            f"Proposed modifications: {proposed_modifications or 'none'}.",
            f"Proposed deferrals: {proposed_deferrals or 'none'}.",
        ]

        return ChangeRequestImpact(
            affected_requirements=affected_requirements,
            affected_work_items=affected_work_items,
            affected_sprints=sprint_names,
            completed_work_preserved=completed_work_preserved,
            estimated_effort_delta=f"+{max(1, effort_points_delta)} story points",
            risk_summary=" ".join(risk_parts),
        )

    def check_duplicate_decision(
        self,
        existing_decisions: list[UserDecisionItem],
        knowledge_items: list[KnowledgeItem],
        question_text: str,
        similarity_threshold: float = 0.65,
    ) -> dict[str, Any] | None:
        """Detect if a semantically matching valid decision already exists to avoid repeated questioning."""
        if not question_text or not question_text.strip():
            return None

        best_match: dict[str, Any] | None = None
        best_score = 0.0

        for dec in existing_decisions:
            status = str(getattr(dec, "status", "") or "").strip().lower()
            if status not in _VALID_DECISION_STATUSES:
                continue
            dec_text = f"{dec.title} {dec.description} {dec.resolution_notes}"
            sim = _similarity(question_text, dec_text)
            if sim >= similarity_threshold and sim > best_score:
                best_score = sim
                best_match = {
                    "source": "user_decision",
                    "decision_id": dec.decision_id,
                    "title": dec.title,
                    "status": status,
                    "related_refs": list(dec.related_refs),
                    "similarity": round(sim, 4),
                }

        for ki in knowledge_items:
            is_dec = ki.ref_code.upper().startswith("DEC-") or ki.kind in {"decision", "architecture_decision"}
            if not is_dec:
                continue
            if ki.validation_status != "approved":
                continue
            ki_text = f"{ki.title} {ki.description}"
            sim = _similarity(question_text, ki_text)
            if sim >= similarity_threshold and sim > best_score:
                best_score = sim
                best_match = {
                    "source": "knowledge_item",
                    "knowledge_id": ki.knowledge_id,
                    "ref_code": ki.ref_code,
                    "title": ki.title,
                    "status": ki.validation_status,
                    "similarity": round(sim, 4),
                }

        return best_match
