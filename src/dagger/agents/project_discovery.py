"""Adaptive Conversational Project Discovery Engine for DAGGER."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dagger.project_ai import DiscoveryModelResponse
from dagger.project_schema import (
    DiscoveryAnswerDisposition,
    DiscoveryAnswerInput,
    DiscoveryImportance,
    DiscoveryInvalidation,
    DiscoveryQuestion,
    DiscoveryQuestionType,
    DiscoveryTurn,
    ExperienceLevel,
    KnowledgeItem,
    KnowledgeItemKind,
    KnowledgeProvenance,
    ProjectRecord,
    ProjectAIGenerationProvenance,
    ReadinessAssessment,
    UserDecisionItem,
)
from dagger.project_security import (
    detect_requirement_contradictions,
    evaluate_discovery_readiness,
    redact_sensitive_text,
    sanitize_imported_content,
)


@dataclass(frozen=True)
class DiscoveryTopicSpec:
    topic: str
    dimension: str
    default_importance: DiscoveryImportance
    question_type: DiscoveryQuestionType
    knowledge_kind: KnowledgeItemKind
    prompt_beginner: str
    prompt_intermediate: str
    prompt_expert: str
    explanation_beginner: str
    explanation_intermediate: str
    explanation_expert: str
    options: tuple[str, ...] = ()
    recommended_option: str | None = None
    recommendation_rationale: str = ""

    def prompt_for(self, level: ExperienceLevel) -> str:
        if level == "beginner":
            return self.prompt_beginner
        if level == "expert":
            return self.prompt_expert
        return self.prompt_intermediate

    def explanation_for(self, level: ExperienceLevel) -> str:
        if level == "beginner":
            return self.explanation_beginner
        if level == "expert":
            return self.explanation_expert
        return self.explanation_intermediate


DISCOVERY_TOPICS: tuple[DiscoveryTopicSpec, ...] = (
    DiscoveryTopicSpec(
        "project_vision", "objectives", "blocking", "free_text", "charter",
        "In plain words, what problem should this project solve for you?",
        "What is the core project vision and problem statement?",
        "Define the system's primary problem domain and target outcome.",
        "A clear vision keeps every feature focused on solving the right problem.",
        "Establishes the project charter and north-star scope.",
        "Anchors architectural boundaries and MVP trade-offs.",
    ),
    DiscoveryTopicSpec(
        "business_objectives", "objectives", "blocking", "free_text", "objective",
        "What are the top 1-3 things that must succeed for this project to be worth building?",
        "What are the primary business or user objectives and success metrics?",
        "Specify measurable KPIs and primary objectives.",
        "Objectives help us decide what to build first.",
        "Guides prioritization between MVP and later releases.",
        "Maps directly to acceptance criteria and release gates.",
    ),
    DiscoveryTopicSpec(
        "intended_audience", "objectives", "important", "single_select", "stakeholder",
        "Who will use this most?",
        "Who is the primary intended audience?",
        "Target user segment / deployment audience?",
        "Knowing who uses it shapes how simple or technical the interface should be.",
        "Determines UX, onboarding, and access control needs.",
        "Drives multi-tenancy, auth, and packaging decisions.",
        ("Personal / Solo", "Internal Team", "Public / External Users", "Enterprise / Regulated"),
        "Internal Team",
        "Balances usability with manageable operational scope for v1.",
    ),
    DiscoveryTopicSpec(
        "user_personas", "objectives", "optional", "free_text", "persona",
        "Describe the main types of people who will use this (e.g., admin, customer).",
        "What key user personas or roles will interact with the system?",
        "Enumerate primary actor roles and permission boundaries.",
        "Personas ensure we don't miss important workflows.",
        "Clarifies role-based views and permissions.",
        "Defines RBAC/ABAC boundaries.",
    ),
    DiscoveryTopicSpec(
        "primary_use_cases", "functional_requirements", "blocking", "free_text", "requirement",
        "Walk through the main things a user should be able to do step by step.",
        "What are the primary end-to-end use cases for the MVP?",
        "List core functional workflows and entry/exit conditions.",
        "Concrete workflows turn ideas into testable features.",
        "Forms the backbone of MVP user stories.",
        "Defines primary API/UI/CLI contracts.",
    ),
    DiscoveryTopicSpec(
        "functional_requirements", "functional_requirements", "blocking", "free_text", "requirement",
        "Which specific features MUST be included in the first version?",
        "List the must-have functional requirements for v1.",
        "Specify mandatory functional requirements (REQ) for MVP.",
        "Separates must-haves from nice-to-haves.",
        "Establishes traceable REQ items for backlog generation.",
        "Hard MVP scope contract.",
    ),
    DiscoveryTopicSpec(
        "non_functional_requirements", "technical_feasibility", "important", "multi_select", "nfr",
        "Which qualities matter most (e.g. speed, reliability, offline use)?",
        "Which non-functional requirements are highest priority?",
        "Select critical NFRs (latency, availability, offline, auditability).",
        "These qualities affect how the system is built under the hood.",
        "Guides architecture and testing strategy.",
        "Constrains runtime topology and SLA targets.",
        ("High Reliability", "Low Latency", "Offline / Local-First", "Full Audit Trail", "Horizontal Scale"),
        "High Reliability",
        "Ensures deterministic behavior and crash recovery.",
    ),
    DiscoveryTopicSpec(
        "ux_preferences", "functional_requirements", "optional", "single_select", "constraint",
        "How would you like people to interact with this?",
        "What is the preferred user interface / interaction mode?",
        "Primary interface surface?",
        "Pick the interface that fits your workflow best.",
        "Determines frontend vs CLI vs API-only scope.",
        "Sets presentation layer architecture.",
        ("Web Dashboard", "CLI Tool", "REST/GraphQL API Only", "Desktop / Local UI"),
        "Web Dashboard",
        "Provides visual feedback and interactive workflows.",
    ),
    DiscoveryTopicSpec(
        "technology_preferences", "technical_feasibility", "important", "single_select", "constraint",
        "Do you have a preferred programming language or framework, or should we pick?",
        "What is your preferred technology stack?",
        "Target runtime / language stack?",
        "We can recommend a proven stack if you have no preference.",
        "Aligns generated code with your team's skills.",
        "Pins compiler/runtime and dependency ecosystem.",
        ("Python + React/TypeScript", "Node/TypeScript Fullstack", "Go + React", "Rust CLI/Service", "Use Recommended"),
        "Python + React/TypeScript",
        "Matches DAGGER's native ecosystem and tooling.",
    ),
    DiscoveryTopicSpec(
        "existing_infrastructure", "infrastructure_constraints", "important", "file_attachment", "artifact",
        "Do you have existing code, docs, or setup files you want to share?",
        "Attach or reference any existing repo files, architecture docs, or infra configs.",
        "Provide existing repo/infra manifests or constraints.",
        "Sharing existing files helps us fit into what you already have.",
        "Grounds planning in existing codebase reality.",
        "Prevents greenfield assumptions on brownfield repos.",
    ),
    DiscoveryTopicSpec(
        "hardware_limitations", "infrastructure_constraints", "optional", "free_text", "constraint",
        "Does this need to run on a modest laptop, a server, or specific hardware?",
        "Are there hardware, CPU, RAM, or GPU limitations to respect?",
        "Specify compute/memory/disk/GPU envelope constraints.",
        "Prevents recommending heavy tools that won't run on your machine.",
        "Shapes local vs cloud resource sizing.",
        "Constrains concurrency and model/runtime footprint.",
    ),
    DiscoveryTopicSpec(
        "integration_requirements", "dependencies", "important", "multi_select", "constraint",
        "Does this need to connect to other apps or services?",
        "Which external integrations or APIs are required?",
        "List required external service integrations and protocols.",
        "External connections often need API keys or special setup.",
        "Identifies external dependencies and failure modes.",
        "Drives adapter boundaries and circuit-breaker needs.",
        ("None (Standalone)", "GitHub / Git", "REST Webhooks", "Database / Warehouse", "LLM Providers"),
        "None (Standalone)",
        "Minimizes external failure points for MVP.",
    ),
    DiscoveryTopicSpec(
        "data_storage", "technical_feasibility", "important", "single_select", "architecture_decision",
        "Where should the app save its data?",
        "What data storage approach fits best?",
        "Select primary persistence engine.",
        "SQLite is simple and local; Postgres is better for multi-user servers.",
        "Determines schema migrations and backup strategy.",
        "Locks ACID, concurrency, and deployment topology.",
        ("Local SQLite (WAL)", "PostgreSQL", "In-Memory / Ephemeral", "File-Based JSON/YAML"),
        "Local SQLite (WAL)",
        "Zero-ops, ACID-compliant, and ideal for local-first or single-node apps.",
    ),
    DiscoveryTopicSpec(
        "data_sensitivity", "security_requirements", "blocking", "single_select", "constraint",
        "Will this handle private, financial, health, or secret data?",
        "What is the highest data sensitivity level?",
        "Data classification level?",
        "Sensitive data requires extra encryption and access checks.",
        "Drives redaction, encryption, and retention rules.",
        "Mandates compliance controls and secret handling.",
        ("Public / Non-Sensitive", "Internal Business Data", "PII / User Credentials", "Regulated (HIPAA/PCI/SOC2)"),
        "Internal Business Data",
        "Applies standard secret redaction and least-privilege defaults.",
    ),
    DiscoveryTopicSpec(
        "auth_and_authz", "security_requirements", "blocking", "single_select", "requirement",
        "Who should be allowed to log in and use this?",
        "What authentication and authorization model is required?",
        "Specify AuthN/AuthZ mechanism.",
        "Local-only tools may not need logins; multi-user apps do.",
        "Defines session, CSRF, and role-based access controls.",
        "Establishes trust boundaries and token lifecycle.",
        ("Local Loopback Only (No Login)", "API Key / Token", "Session + Password", "SSO / OAuth2 + RBAC"),
        "Local Loopback Only (No Login)",
        "Safe default for local-first tools bound to 127.0.0.1.",
    ),
    DiscoveryTopicSpec(
        "security_requirements", "security_requirements", "important", "multi_select", "nfr",
        "Which security protections are most important here?",
        "Select required security controls.",
        "Mandatory security controls for threat model.",
        "Protects your app and secrets from common mistakes.",
        "Translates into security review tasks and DoD checks.",
        "Defines SAST, redaction, and sandboxing gates.",
        ("Secret Redaction", "Input Sanitization", "Loopback Binding (127.0.0.1)", "Audit Logging", "Read-Only Auditors"),
        "Secret Redaction",
        "Prevents credential leaks in logs and artifacts.",
    ),
    DiscoveryTopicSpec(
        "privacy_requirements", "security_requirements", "optional", "yes_no", "constraint",
        "Must all user data stay strictly local without external telemetry?",
        "Do privacy rules prohibit sending data to external third-party APIs?",
        "Enforce strict local-only data residency (no external egress)?",
        "Ensures nothing leaves your machine without permission.",
        "Controls whether external cloud APIs are permitted.",
        "Hard-gates external provider routing.",
        ("Yes", "No"),
        "Yes",
        "Preserves privacy and avoids unexpected external data sharing.",
    ),
    DiscoveryTopicSpec(
        "deployment_environment", "infrastructure_constraints", "important", "single_select", "constraint",
        "Where will this run when finished?",
        "What is the target deployment environment?",
        "Target runtime/deployment topology?",
        "Running locally is simplest; cloud servers need extra setup.",
        "Shapes packaging, CI/CD, and runtime configuration.",
        "Determines containerization, networking, and ops.",
        ("Local Machine", "Docker / Single VM", "Kubernetes / Cloud", "Serverless"),
        "Local Machine",
        "Fastest path to working MVP without cloud ops overhead.",
    ),
    DiscoveryTopicSpec(
        "licensing_constraints", "infrastructure_constraints", "optional", "single_select", "constraint",
        "Are there any open-source or commercial license rules to follow?",
        "What licensing constraints apply to dependencies and output?",
        "Specify license policy.",
        "Avoids using libraries with incompatible licenses.",
        "Filters dependency selection during planning.",
        "Enforces OSS/proprietary license compliance.",
        ("Permissive (MIT/Apache-2.0)", "Copyleft OK (GPL)", "Proprietary / Internal", "No Preference"),
        "Permissive (MIT/Apache-2.0)",
        "Maximizes compatibility for both internal and open-source use.",
    ),
    DiscoveryTopicSpec(
        "financial_constraints", "financial_constraints", "blocking", "single_select", "constraint",
        "Are paid cloud services or metered APIs allowed, or should this stay zero-cost?",
        "What are the financial / budget constraints for external APIs and infra?",
        "Budget & metered-API spending policy?",
        "Prevents surprise bills from paid APIs.",
        "Controls whether metered APIs require explicit expenditure approval.",
        "Enforces cost-tier isolation and spending limits.",
        ("Zero-Cost / Local & Flat Subscription Only", "Low Budget (<$20/mo, Explicit Approval)", "Funded / Metered APIs Allowed"),
        "Zero-Cost / Local & Flat Subscription Only",
        "Prevents unexpected metered API charges.",
    ),
    DiscoveryTopicSpec(
        "performance_expectations", "technical_feasibility", "optional", "numeric", "nfr",
        "About how many people or requests per second should it handle at once?",
        "What is the expected concurrent user / request load?",
        "Target peak concurrent requests or users?",
        "A rough number helps us avoid over-engineering.",
        "Informs caching, indexing, and async worker sizing.",
        "Sets load-test thresholds.",
    ),
    DiscoveryTopicSpec(
        "accessibility_requirements", "functional_requirements", "optional", "yes_no", "nfr",
        "Do you need full keyboard navigation and screen-reader accessibility (WCAG)?",
        "Are WCAG 2.1 AA accessibility standards required for the UI?",
        "Enforce WCAG 2.1 AA compliance?",
        "Makes the app usable for everyone.",
        "Adds keyboard, contrast, and ARIA acceptance criteria.",
        "Mandates accessibility audit in DoD.",
        ("Yes", "No"),
        "Yes",
        "Good baseline for inclusive UI.",
    ),
    DiscoveryTopicSpec(
        "backup_and_recovery", "infrastructure_constraints", "important", "yes_no", "nfr",
        "Should the system automatically recover safely if it crashes mid-task?",
        "Are crash recovery and backup/restore mechanisms required?",
        "Require transactional crash recovery and WAL/checkpoint persistence?",
        "Prevents losing work if power goes out or a process restarts.",
        "Adds checkpointing and recovery tests to MVP.",
        "Mandates idempotent recovery and WAL persistence.",
        ("Yes", "No"),
        "Yes",
        "Essential for reliable long-running workflows.",
    ),
    DiscoveryTopicSpec(
        "maintenance_expectations", "infrastructure_constraints", "optional", "ranked", "constraint",
        "Rank what matters most long-term: Simplicity, Test Coverage, or Modularity.",
        "Rank your maintenance priorities.",
        "Rank maintainability priorities (1 = highest).",
        "Helps us balance speed vs long-term code structure.",
        "Guides module boundaries and documentation depth.",
        "Shapes refactoring and test coverage targets.",
        ("Automated Test Coverage", "Simple Architecture", "Modular Extensibility"),
        "Automated Test Coverage",
        "Prevents regressions as the codebase grows.",
    ),
    DiscoveryTopicSpec(
        "mvp_boundaries", "mvp_definition", "blocking", "free_text", "scope_boundary",
        "What should we explicitly leave OUT of version 1 so we ship faster?",
        "Define the explicit MVP scope boundaries (in-scope vs out-of-scope).",
        "Specify hard MVP cutline and deferred capabilities.",
        "Saying 'not in v1' is the best way to finish on time.",
        "Prevents scope creep during backlog generation.",
        "Enforces strict Release 1 vs Future Release partitioning.",
    ),
    DiscoveryTopicSpec(
        "future_capabilities", "mvp_definition", "deferred", "free_text", "release_objective",
        "What cool ideas should we save for version 2 or later?",
        "What future capabilities should be captured for post-MVP releases?",
        "List post-MVP roadmap items for Release 2+.",
        "Captures good ideas without delaying v1.",
        "Populates future release placeholders.",
        "Informs extensibility hooks without premature implementation.",
    ),
    DiscoveryTopicSpec(
        "acceptance_criteria", "acceptance_criteria", "blocking", "free_text", "acceptance_criterion",
        "How will you test and verify that the finished project actually works?",
        "What concrete acceptance criteria must pass before MVP is accepted?",
        "Define verifiable end-to-end acceptance criteria and DoD.",
        "Clear checks let us prove everything works.",
        "Drives automated test and QA verification plans.",
        "Hard gate for Sprint completion and Release sign-off.",
    ),
    DiscoveryTopicSpec(
        "definition_of_completion", "acceptance_criteria", "important", "yes_no", "acceptance_criterion",
        "Should every task require passing automated tests and a review before marking Done?",
        "Require passing tests, build checks, and review gates before marking work Done?",
        "Enforce strict DoD (tests + build + audit) on all work items?",
        "Keeps quality high throughout the build.",
        "Aligns with DAGGER's DoD audit gate.",
        "Enforces zero-regression verification.",
        ("Yes", "No"),
        "Yes",
        "Core quality invariant.",
    ),
)

_SENSITIVE_FILENAMES = {".env", "credentials.env", ".pem", ".key"}


class ProjectDiscoveryEngine:
    """Adaptive, read-only conversational discovery & knowledge extraction engine."""

    def inspect_existing_repo(self, repo_path: str) -> dict[str, Any]:
        """Strictly read-only repository inspection with path/secret/symlink guards."""
        root = Path(repo_path).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            return {"exists": False, "signals": [], "files_scanned": 0, "warnings": [f"Path not found: {repo_path}"]}

        signals: list[str] = []
        warnings: list[str] = []
        scanned_files: list[str] = []
        documents: list[dict[str, str]] = []
        document_paths: set[Path] = set()

        markers = {
            "pyproject.toml": "Python (pyproject.toml)",
            "package.json": "Node/TypeScript (package.json)",
            "Cargo.toml": "Rust (Cargo.toml)",
            "go.mod": "Go (go.mod)",
            "Dockerfile": "Docker",
            "README.md": "README documentation",
        }
        for name, label in markers.items():
            candidate = root / name
            if candidate.is_symlink():
                warnings.append(f"Skipped symlink: {name}")
                continue
            if candidate.is_file():
                signals.append(label)
                scanned_files.append(name)
                if name in {
                    "README.md",
                    "CONTRIBUTING.md",
                    "AGENTS.md",
                    "ARCHITECTURE.md",
                    "CHANGELOG.md",
                    "SECURITY.md",
                }:
                    document_paths.add(candidate)
                if candidate.stat().st_size <= 50_000:
                    try:
                        raw = candidate.read_text(encoding="utf-8")
                        redacted, was_redacted = redact_sensitive_text(raw)
                        if was_redacted:
                            warnings.append(f"Redacted sensitive tokens in {name}")
                        san = sanitize_imported_content(redacted, source_label=name)
                        warnings.extend(san["warnings"])
                    except (OSError, UnicodeDecodeError):
                        warnings.append(f"Skipped non-UTF8 file: {name}")

        # Root documents that are not stack markers, so the marker loop misses them.
        for name in ("AGENTS.md", "ARCHITECTURE.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md"):
            candidate = root / name
            if candidate.is_symlink():
                warnings.append(f"Skipped symlink: {name}")
            elif candidate.is_file():
                document_paths.add(candidate)

        documentation_dir = root / "docs"
        if documentation_dir.is_dir() and not documentation_dir.is_symlink():
            for current, directories, filenames in os.walk(
                documentation_dir, followlinks=False
            ):
                current_path = Path(current)
                directories[:] = [
                    name
                    for name in directories
                    if name not in {"node_modules", "build", "dist"}
                    and not name.startswith(".")
                    and not (current_path / name).is_symlink()
                ]
                for filename in filenames:
                    candidate = current_path / filename
                    # Hidden files are working notes and tool state, not documentation.
                    if filename.startswith(".") or candidate.suffix.lower() not in {".md", ".rst", ".txt"}:
                        continue
                    if candidate.is_symlink():
                        warnings.append(
                            f"Skipped symlink: {candidate.relative_to(root).as_posix()}"
                        )
                        continue
                    document_paths.add(candidate)

        total_document_bytes = 0
        for candidate in sorted(document_paths):
            relative = candidate.relative_to(root).as_posix()
            try:
                size = candidate.stat().st_size
                if size > 30_000:
                    warnings.append(f"Skipped oversized documentation: {relative}")
                    continue
                if len(documents) >= 20 or total_document_bytes + size > 150_000:
                    warnings.append("Documentation import reached its bounded size limit")
                    break
                raw = candidate.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                warnings.append(f"Skipped unreadable documentation: {relative}")
                continue
            redacted, was_redacted = redact_sensitive_text(raw)
            if was_redacted:
                warnings.append(f"Redacted sensitive tokens in {relative}")
            sanitized = sanitize_imported_content(redacted, source_label=relative)
            warnings.extend(sanitized["warnings"])
            content = sanitized["sanitized_text"]
            documents.append(
                {
                    "path": relative,
                    "content": content,
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                }
            )
            total_document_bytes += size

        for blocked in (".env", ".dagger/credentials.env"):
            if (root / blocked).exists():
                warnings.append(f"Skipped sensitive credential file: {blocked}")

        return {
            "exists": True,
            "repo_path": str(root),
            "signals": signals,
            "files_scanned": len(scanned_files),
            "scanned_files": scanned_files,
            "documents": documents,
            "document_files": [
                {"path": item["path"], "sha256": item["sha256"]}
                for item in documents
            ],
            "warnings": warnings,
        }

    def import_requirements_document(
        self, content: str, filename: str = "requirements.md"
    ) -> dict[str, Any]:
        """Sanitize imported requirements doc as untrusted DATA and extract candidate items."""
        redacted, was_redacted = redact_sensitive_text(content)
        san = sanitize_imported_content(redacted, source_label=filename)
        warnings = list(san["warnings"])
        if was_redacted:
            warnings.append(f"Redacted sensitive secrets from {filename}")

        candidates: list[dict[str, Any]] = []
        for idx, line in enumerate(san["sanitized_text"].splitlines(), start=1):
            stripped = line.strip().lstrip("-*• ").strip()
            if len(stripped) < 12:
                continue
            lower = stripped.lower()
            if any(k in lower for k in ("must ", "shall ", "should ", "require", "support ")):
                candidates.append(
                    {
                        "line": idx,
                        "title": stripped[:120],
                        "description": stripped,
                        "kind": "nfr" if any(w in lower for w in ("latency", "security", "uptime", "wcag")) else "requirement",
                        "provenance": "user_explicit",
                    }
                )
        return {
            "filename": filename,
            "sanitized_text": san["sanitized_text"],
            "injection_detected": san["injection_detected"],
            "warnings": warnings,
            "candidates": candidates[:50],
        }

    def generate_next_turn(
        self,
        project: ProjectRecord,
        existing_questions: list[DiscoveryQuestion],
        knowledge_items: list[KnowledgeItem],
        *,
        session_id: str,
        user_message: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
        dynamic_control_plane: Any = None,
        model_response: DiscoveryModelResponse | None = None,
        first_knowledge_ref_code: str | None = None,
        generation_provenance: ProjectAIGenerationProvenance | None = None,
        decisions: list[UserDecisionItem] | None = None,
        next_turn_index: int | None = None,
    ) -> tuple[DiscoveryTurn, list[KnowledgeItem], list[str]]:
        """Generate 3-5 adaptive, non-repeated discovery questions for the next turn."""
        warnings: list[str] = []
        extracted: list[KnowledgeItem] = []

        if model_response is not None:
            if generation_provenance is None or generation_provenance.source != "provider_model":
                raise ValueError("AI discovery requires provider execution provenance")
            turn_index = next_turn_index or max((q.turn_index for q in existing_questions), default=0) + 1
            questions = [
                DiscoveryQuestion(
                    project_id=project.project_id,
                    session_id=session_id,
                    turn_index=turn_index,
                    prompt=item.prompt,
                    question_type=item.question_type,
                    importance=item.importance,
                    dimension=item.dimension,
                    options=item.options,
                    recommended_answer=item.recommended_answer,
                    why_it_matters=item.rationale,
                )
                for item in model_response.questions
            ]
            proposal_rows: list[tuple[str, str, str, bool, list[str], list[str]]] = [
                (
                    item.kind,
                    item.title,
                    item.description,
                    item.mvp,
                    item.acceptance_criteria,
                    [],
                )
                for item in model_response.extracted_requirements
            ]
            for item in model_response.proposed_assumptions:
                if item.kind != "assumption":
                    raise ValueError("Proposed assumptions must use the assumption knowledge kind")
                proposal_rows.append(
                    (
                        "assumption",
                        item.title,
                        item.description,
                        item.mvp,
                        item.acceptance_criteria,
                        [],
                    )
                )
            for contradiction in model_response.identified_contradictions:
                proposal_rows.append(
                    (
                        "risk",
                        f"Potential contradiction: {contradiction.references[0]}",
                        contradiction.description,
                        True,
                        [],
                        contradiction.references,
                    )
                )
            if proposal_rows and first_knowledge_ref_code is None:
                raise ValueError("AI discovery proposals require a server-assigned reference")
            prefix, separator, suffix = (first_knowledge_ref_code or "").rpartition("-")
            if proposal_rows and (not separator or not suffix.isdigit()):
                raise ValueError("Invalid first knowledge reference")
            for index, (kind, title, description, mvp, criteria, contradictions) in enumerate(
                proposal_rows
            ):
                extracted.append(
                    KnowledgeItem(
                        project_id=project.project_id,
                        ref_code=f"{prefix}-{int(suffix) + index:03d}",
                        kind=kind,
                        title=title,
                        description=description,
                        provenance="working_assumption" if kind == "assumption" else "ai_recommendation",
                        confidence="estimated",
                        validation_status="needs_review",
                        mvp=mvp,
                        acceptance_criteria=criteria,
                        contradicts=contradictions,
                    )
                )
            readiness = self.compute_readiness(
                project,
                [*existing_questions, *questions],
                [*knowledge_items, *extracted],
                decisions or [],
            )
            summary = (
                f"{model_response.assistant_message}\n\n"
                f"Recommended next action: {model_response.recommended_next_action}"
            )
            if model_response.outstanding_blockers:
                summary += "\n\nOutstanding blockers: " + "; ".join(
                    model_response.outstanding_blockers
                )
            turn = DiscoveryTurn(
                project_id=project.project_id,
                session_id=session_id,
                turn_index=turn_index,
                assistant_summary=summary,
                questions=questions,
                extracted_knowledge_ids=[item.knowledge_id for item in extracted],
                readiness_score=readiness.score,
                provider_id=generation_provenance.provider_id,
                model=generation_provenance.model,
                generation_provenance=generation_provenance,
            )
            return turn, extracted, warnings

        if user_message:
            redacted_msg, was_redacted = redact_sensitive_text(user_message)
            if was_redacted:
                warnings.append("Sensitive tokens in user message were redacted.")
            san = sanitize_imported_content(redacted_msg, source_label="user_message")
            warnings.extend(san["warnings"])

        for att in attachments or []:
            att_text = str(att.get("content_text") or "")
            att_name = str(att.get("name") or "attachment")
            if att_text:
                imp = self.import_requirements_document(att_text, filename=att_name)
                warnings.extend(imp["warnings"])

        answered_prompts = {q.prompt for q in existing_questions if q.disposition is not None}
        open_prompts = {q.prompt for q in existing_questions if q.disposition is None}
        turn_index = next_turn_index or max((q.turn_index for q in existing_questions), default=0) + 1

        selected_specs: list[DiscoveryTopicSpec] = []
        for spec in DISCOVERY_TOPICS:
            prompt = spec.prompt_for(project.experience_level)
            if prompt in answered_prompts or prompt in open_prompts:
                continue
            selected_specs.append(spec)
            if len(selected_specs) >= 4:
                break

        questions = [
            DiscoveryQuestion(
                project_id=project.project_id,
                session_id=session_id,
                turn_index=turn_index,
                prompt=spec.prompt_for(project.experience_level),
                question_type=spec.question_type,
                importance=spec.default_importance,
                dimension=spec.dimension,
                options=list(spec.options),
                recommended_answer=spec.recommended_option,
                why_it_matters=spec.explanation_for(project.experience_level),
            )
            for spec in selected_specs
        ]

        summary = (
            f"Turn {turn_index}: {len(questions)} targeted questions tailored to "
            f"{project.experience_level} level ({project.setup_mode})."
            if questions
            else "All core discovery topics have been covered."
        )
        turn = DiscoveryTurn(
            project_id=project.project_id,
            session_id=session_id,
            turn_index=turn_index,
            assistant_summary=summary,
            questions=questions,
            extracted_knowledge_ids=[k.knowledge_id for k in extracted],
            readiness_score=0,
        )
        return turn, extracted, warnings

    def _infer_disposition(self, answer: DiscoveryAnswerInput) -> DiscoveryAnswerDisposition:
        if isinstance(answer.answer_value, str):
            low = answer.answer_value.strip().lower()
            if "use your recommendation" in low:
                return "recommended_accepted"
            if "decide based on my existing infrastructure" in low:
                return "delegated"
            if "defer this until a later release" in low:
                return "deferred"
            if "i do not know" in low or "i don't know" in low:
                return "unknown"
            if "revisit" in low:
                return "revisited"
        return answer.disposition

    def process_answers(
        self,
        project: ProjectRecord,
        questions: list[DiscoveryQuestion],
        knowledge_items: list[KnowledgeItem],
        answers: list[DiscoveryAnswerInput],
    ) -> dict[str, Any]:
        """Process structured answers, natural-language dispositions, edits, and contradictions."""
        q_by_id = {q.question_id: q for q in questions}
        updated_questions: list[DiscoveryQuestion] = []
        upserted_knowledge: list[KnowledgeItem] = []
        invalidations: list[DiscoveryInvalidation] = []
        warnings: list[str] = []

        for ans in answers:
            q = q_by_id.get(ans.question_id)
            if q is None:
                continue
            was_previously_answered = q.disposition is not None
            disp = self._infer_disposition(ans)
            val = ans.answer_value
            if isinstance(val, str):
                val, was_red = redact_sensitive_text(val)
                if was_red:
                    warnings.append(f"Redacted secret in answer to {q.question_id}")
            notes = ans.answer_notes
            if isinstance(notes, str):
                notes, notes_redacted = redact_sensitive_text(notes)
                if notes_redacted:
                    warnings.append(f"Redacted secret in notes for {q.question_id}")

            q_upd = q.model_copy(
                update={
                    "disposition": disp,
                    "answer_value": val if disp != "recommended_accepted" else (q.recommended_answer or val),
                    "answer_notes": notes,
                    "delegated_to": ans.delegated_to,
                }
            )
            updated_questions.append(q_upd)

            provenance: KnowledgeProvenance = "user_explicit"
            val_status: str = "approved"
            mvp = True
            if disp == "recommended_accepted":
                provenance = "user_approved_recommendation"
            elif disp == "delegated":
                provenance = "ai_recommendation"
                val_status = "needs_review"
            elif disp == "deferred":
                provenance = "deferred"
                mvp = False
            elif disp == "unknown":
                provenance = "working_assumption"
                val_status = "unverified"

            if disp != "revisited":
                ki = KnowledgeItem(
                    project_id=project.project_id,
                    ref_code=f"REQ-{len(knowledge_items) + len(upserted_knowledge) + 1:03d}",
                    kind="assumption" if disp == "unknown" else "requirement",
                    title=f"{q.dimension}: {str(q_upd.answer_value or q.prompt)[:80]}",
                    description=f"Q: {q.prompt}\nA: {q_upd.answer_value}",
                    provenance=provenance,
                    confidence="estimated" if disp in ("unknown", "delegated") else "verified",
                    validation_status="needs_review" if val_status == "unverified" else val_status,  # type: ignore[arg-type]
                    mvp=mvp,
                    source_question_id=q.question_id,
                )
                upserted_knowledge.append(ki)

            if was_previously_answered:
                affected_k = [k.knowledge_id for k in knowledge_items if k.source_question_id == q.question_id]
                affected_q = [oq.question_id for oq in questions if oq.turn_index > q.turn_index and oq.dimension == q.dimension]
                if affected_k or affected_q:
                    invalidations.append(
                        DiscoveryInvalidation(
                            project_id=project.project_id,
                            trigger_question_id=q.question_id,
                            affected_question_ids=affected_q,
                            affected_knowledge_ids=affected_k,
                            reason=f"Answer edited for {q.dimension}",
                        )
                    )

        all_knowledge = [*knowledge_items, *upserted_knowledge]
        contradictions = detect_requirement_contradictions(
            [k.model_dump() for k in all_knowledge]
        )
        return {
            "updated_questions": updated_questions,
            "upserted_knowledge": upserted_knowledge,
            "invalidations": invalidations,
            "contradictions": contradictions,
            "warnings": warnings,
        }

    def compute_readiness(
        self,
        project: ProjectRecord,
        questions: list[DiscoveryQuestion],
        knowledge_items: list[KnowledgeItem],
        pending_decisions: list[UserDecisionItem],
    ) -> ReadinessAssessment:
        """Compute transparent readiness assessment with hard blocker gates."""
        from dagger.project_schema import ReadinessDimension
        from dagger.project_security import READINESS_DIMENSION_WEIGHTS

        contradictions = detect_requirement_contradictions(
            [k.model_dump() for k in knowledge_items]
        )

        active_ki = [
            k
            for k in knowledge_items
            if k.validation_status != "rejected" and k.provenance != "rejected"
        ]
        open_questions = [
            q
            for q in questions
            if q.disposition not in {"answered", "recommended_accepted"}
        ]
        answered_questions = [
            q
            for q in questions
            if q.disposition in {"answered", "recommended_accepted"}
        ]

        dim_scores: dict[str, float] = {}
        dim_models: list[ReadinessDimension] = []
        for dim, weight in READINESS_DIMENSION_WEIGHTS.items():
            q_for_dim = [q for q in questions if q.dimension == dim]
            ans_for_dim = [q for q in answered_questions if q.dimension == dim]
            if dim == "unresolved_decisions":
                blocking_dec = [d for d in pending_decisions if d.blocking and d.status == "pending"]
                score_val = 0.0 if blocking_dec else (60.0 if pending_decisions else 100.0)
                status_val = "blocked" if blocking_dec else ("partial" if pending_decisions else "complete")
            elif q_for_dim:
                score_val = round((len(ans_for_dim) / len(q_for_dim)) * 100.0, 2)
                has_open_blocking = any(
                    q.importance == "blocking" and q.disposition not in {"answered", "recommended_accepted"}
                    for q in q_for_dim
                )
                status_val = "blocked" if has_open_blocking else ("complete" if score_val >= 100.0 else "partial")
            else:
                has_ki = any(
                    dim.split("_")[0] in (k.kind + " " + k.title + " " + k.description).lower()
                    for k in active_ki
                )
                score_val = 80.0 if has_ki else 50.0
                status_val = "partial" if has_ki else "missing"

            dim_scores[dim] = score_val
            dim_models.append(
                ReadinessDimension(
                    dimension=dim,
                    score=int(round(score_val)),
                    weight=weight,
                    status=status_val,  # type: ignore[arg-type]
                )
            )

        has_mvp_req = any(k.mvp and k.kind in {"requirement", "objective", "nfr"} for k in active_ki)
        missing_mandatory_requirements = not has_mvp_req
        verified_inputs = [
            k.ref_code for k in active_ki if k.provenance == "user_explicit"
        ]
        approved_assumptions = [
            k.ref_code for k in active_ki if k.provenance == "user_approved_recommendation"
        ]
        unresolved_items = [q.question_id for q in open_questions] + [
            d.decision_id for d in pending_decisions if d.status == "pending"
        ]

        raw = evaluate_discovery_readiness(
            dim_scores,
            open_questions=open_questions,
            contradictions=contradictions,
            missing_mandatory_requirements=missing_mandatory_requirements,
            verified_inputs=verified_inputs,
            approved_assumptions=approved_assumptions,
            unresolved_items=unresolved_items,
        )

        blockers: list[str] = []
        if raw["blocking_count"] > 0:
            blockers.append(f"{raw['blocking_count']} blocking discovery question(s) open")
        blocking_pending_decisions = [
            d for d in pending_decisions if d.blocking and d.status == "pending"
        ]
        if blocking_pending_decisions:
            blockers.append(f"{len(blocking_pending_decisions)} blocking pending user decision(s)")
        if raw["contradiction_count"] > 0:
            blockers.append(f"{raw['contradiction_count']} unresolved requirement contradiction(s)")
        if missing_mandatory_requirements:
            blockers.append("Missing mandatory MVP requirement or objective")

        ready = bool(raw["ready_for_planning"]) and not blocking_pending_decisions

        return ReadinessAssessment(
            project_id=project.project_id,
            score=int(round(raw["score"])),
            score_formula_explanation=raw["score_formula_explanation"],
            dimensions=dim_models,
            blocking_count=raw["blocking_count"] + len(blocking_pending_decisions),
            important_count=raw["important_count"],
            optional_count=raw["optional_count"],
            deferred_count=raw["deferred_count"],
            contradiction_count=raw["contradiction_count"],
            ready_for_planning=ready,
            blockers=blockers,
            approved_assumptions=approved_assumptions,
            completion_summary=raw["completion_summary"],
        )
