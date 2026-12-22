# Data Model & Migrations

## 1. SQLite Tables (`src/dagger/project_db.py`)
`run_project_lifecycle_migrations(connection)` creates 12 new tables (plus `schema_migrations`) using `CREATE TABLE IF NOT EXISTS`:
- `projects`
- `project_setup_sessions`
- `discovery_turns`
- `discovery_questions`
- `project_knowledge_items`
- `project_releases`
- `project_sprints`
- `project_work_items`
- `project_plan_versions`
- `user_decision_items`
- `project_change_requests`
- `project_audit_events`

## 2. `KanbanTask` Backward-Compatible Extensions (`src/dagger/schema.py`)
14 optional fields with defaults were added to `KanbanTask`:
`project_id`, `work_item_id`, `work_item_type` (`"task"`), `ref_code`, `parent_id`, `epic_ref`, `sprint_id`, `sprint_name`, `requirement_refs`, `dependency_refs`, `blocking_reason`, `pending_decision_count` (`0`), `lifecycle_column`, `development_authorized` (`True`).

## 3. Stable Reference Codes
`ProjectLifecycleStore.next_ref_code(project_id, prefix)` generates deterministic per-project codes: `RF-001` (setup), `REQ-001`, `NFR-001`, `DEC-001`, `RISK-001`, `ASM-001`, `ADR-001`, `WI-001`, `CR-001`.

## 4. Migrations, Security & Crash Recovery
- **Idempotent Migration**: Recorded as `"project_lifecycle_v1"` in `schema_migrations` (`INSERT OR IGNORE`), preserving `PRAGMA journal_mode=WAL` and `PRAGMA foreign_keys=ON`.
- **Secret Redaction**: `redact_sensitive_text` and `redact_payload` in `src/dagger/project_security.py` scrub API keys/tokens/PEM keys before audit persistence.
- **Prompt/Document Injection Defense**: `sanitize_imported_content` treats imported repo files and requirement docs strictly as untrusted data.
- **Crash Recovery**: `recover_interrupted_workflows()` runs during `server.py` lifespan startup to reconcile interrupted transient states and log recovery audit events.

## 5. Semantic review persistence

The additive, idempotent `semantic_review_v1` migration creates
`semantic_reviews`, `semantic_review_evidence`, `semantic_review_findings`,
and `semantic_review_coverage`. Reviews belong to one project and plan;
findings and coverage belong to one review and project. A composite foreign
key binds the review to a plan in the same project. Review IDs are unique,
and multiple reviews can reference the same plan. Existing data and WAL mode
are preserved.

New plan bundles record their work-item and sprint IDs. Legacy plans and
standalone plans without a recorded bundle cannot produce review evidence:
regenerate them rather than inferring membership from the project backlog.
Plans without generation provenance in an AI-driven project remain subject
to the interim semantic-review approval restriction.

A review starts `PENDING`, may move to `IN_PROGRESS`, and can become
`COMPLETED`, `FAILED`, `CANCELLED`, `INVALIDATED`, or `SUPERSEDED` through
internal service methods. Outcome is separate from lifecycle state. A
completed review can be blocked or require corrections. Findings and
coverage are stored separately and cannot be changed through these methods
after completion. An interrupted `IN_PROGRESS` review remains incomplete
after restart; it is not automatically considered successful.

### Fingerprint version 2

The content fingerprint uses SHA-256 over UTF-8 JSON with sorted object keys,
compact separators, and no non-finite numbers. The snapshot contains the
project and plan identifiers, plan version and revision, plan generations,
the complete plan snapshot, all approved requirements and their revisions and MVP flags,
approved scope/constraint/architecture context, project work items, sprint
commitments, and resolved architecture, scope, and security decisions.
Work items and sprints carry an `in_plan` flag derived from bundle membership;
other project items are included conservatively so additions also invalidate
reviews. Requirements, work items, sprints, and decisions are ordered by ID;
dependency, membership, and reference ID lists are sorted. Plan snapshot
lists, acceptance criteria, and verification activity lists retain their
order. Dictionary key order does not affect the fingerprint.

Work eligibility is included: cancelling supporting work changes the
fingerprint. Other work status changes, assignment status, execution telemetry,
timestamps, and project UI metadata are excluded. Version 1 evidence remains
available for history but cannot establish current freshness. Knowledge item
revisions are included; the existing
knowledge update path increments a revision on each update. The plan revision
increments when the draft snapshot changes, not for separate work-item or
knowledge edits; use the complete fingerprint, not the revision number alone,
to detect those edits. Sensitive values
detected by `redact_payload` cause evidence capture to fail rather than
persisting secrets or silently hashing a redacted substitute. Findings and
audit details are redacted before persistence.

Material knowledge, work-item, sprint, plan, and decision writes invalidate
affected reviews in their write transactions. Each invalidation records the
operation, old and new digests, plan revisions, and timestamp in the project
audit trail. The freshness query also recomputes the fingerprint and verifies
the stored evidence, so an out-of-band edit or missing evidence cannot be
mistaken for fresh evidence. Freshness alone is **not** approval eligibility.

### Integration boundaries

The authenticated project API can request, inspect, and cancel reviews.
Requests use a project-and-plan-scoped idempotency key and reuse an active
review for the same fingerprint. The `semantic_review_v3` migration stores
these request keys. Review execution runs asynchronously, with status
available from the review detail endpoint. After restart the server retries
requested `PENDING` or `IN_PROGRESS` reviews when their plan lease is absent
or expired. Recovery makes at most three scheduling attempts per review in
one server session and logs exhaustion. An interrupted review is never
treated as successful merely because the server restarts.

The internal `semantic_reviewer.execute_semantic_review` service accepts
project and review IDs and invokes the existing project AI executor. It checks
the planner's persisted assignment and execution audit, then dynamically
selects a reviewer with a non-unknown capability profile meeting minimum
reasoning, architecture, instruction, reliability and documentation scores.
It prefers a different provider and excludes the planner's model on each
attempt. The executor restricts reviewers to read-only tools and excludes
metered providers. A reviewer execution has a new execution ID and context.
Project AI additionally rejects remote endpoints labeled as local, metered
containers, and explicit CLI token authentication. Gemini Vertex settings
are not accepted as subscription authentication, and known metered-provider
environment overrides are stripped from CLI subprocesses. Provider-local
configuration and billing arrangements still require separate verification;
these checks do not prove that every provider deployment is unmetered.

The service sends only the review's project-scoped evidence, with work items
and sprints restricted to the reviewed bundle. Structured results must cover
every approved MVP requirement and reference linked plan work for positive
coverage. It checks assignment and execution audit records and rechecks
freshness, planner provenance, and work eligibility in a short transaction
after provider execution before returning a provisional outcome. The
authoritative workflow additionally acquires a plan-scoped lease and, in a
single transaction, rechecks freshness, supporting-work eligibility,
execution provenance and the response digest. It persists coverage, findings,
an execution receipt and completion together. The `semantic_review_v2`
migration adds the execution receipt table. Neither a passing review nor
review completion grants plan approval or development authorization.

Independence is based on recorded provider and model identifiers, including
some known provider and dated aliases, not a verified underlying
model-family registry; other aliases can represent the same model family.
The service does not provide filesystem
confidentiality isolation for CLI providers beyond their existing read-only
permissions. Neither limitation is sufficient evidence for an approval gate.
The existing AI-plan approval guard remains in place: these records do not
yet establish a verified human approval or sufficient model-family
independence for an approval gate.
