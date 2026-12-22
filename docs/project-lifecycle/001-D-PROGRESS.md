# Directive 001-D execution board

Updated: 2026-12-21. No commit, push, paid API authorization or RadioForge work.

## Preservation

- Snapshot: `dagger-development.tar.gz` and `SNAPSHOT-MANIFEST.json` in this directory.
- 235 files captured; isolated restore and SHA-256 verification passed.
- Runtime data, credentials, caches, virtual environments and dependencies excluded.
- Starting checkpoint: `3f4ce0f`; working tree contains extensive prior uncommitted work.

## Workstreams

| Milestone | Owner | Dependencies | Status | Acceptance / evidence |
|---|---|---|---|---|
| 001-D.2C trusted completion | coordinator | snapshot | implemented; QA incomplete | Lease, transactional binding, cancellation/fence/rollback tests; model-family identity remains unverified |
| 001-D.2D scoped API and live validation | coordinator | 2C | partial | Authenticated asynchronous request/detail/history/cancel, idempotency and offline restart tests; live exercise not yet demonstrated |
| 001-D.3 governance | coordinator | 2C | partial | Existing AI-plan restriction retained; missing AI-project provenance now fails closed; verified human identity and functional gate unresolved |
| 001-D.4 corrective planning | corrective-planning agent | 2C | prototype | Draft-only service and tests; trusted independent constraint validation and orchestration are not integrated |
| 001-D.5 frontend | assurance-frontend agent | 2D | partial | Review panel and revision-bound traceability filters wired; production build and synthetic browser checks passed; correction/revision controls incomplete |
| 001-D.6 independent QA | unassigned | integration | pending | Independent scenario validation, findings register and readiness report |

## Starting verification and limitations

- Baseline reported by prior turn: 462 backend tests passed; frontend build passed.
- Trusted completion is implemented and tested with synthetic provider responses only.
- Existing AI-plan approval restriction remains in force, including missing provenance for AI-driven projects.
- Reviewer model-family identity and CLI filesystem confidentiality remain unverified; do not treat completed passing records as approval eligibility.
- Review fingerprint v2 makes cancellation material; v1 evidence is retained but fails freshness.
- Full offline regression: **514 passed** after backend integration; provider isolation blocked loopback connections in 31 tests.
- Frontend production build passed (bundle-size warning). Browser interaction with synthetic intercepted responses verified request, cancellation, asynchronous status polling, and traceability filtering; this is not live-provider evidence.
- Independent QA identified missing automatic restart recovery. Recovery now scans only explicitly requested reviews, respects unexpired plan leases, and caps scheduling attempts; targeted restart/fencing tests pass.
- Independent follow-up QA found no additional verified P0/P1 in the bounded correction/recovery review; the correction service remains unwired and depends on a trusted validator.
- Targeted lint and `git diff --check` pass. Including the pre-existing assignment and project store lint debt reports three unused-symbol findings.
- Gemini CLI resolves through the project's executable resolver; `gemini` on PATH is a GUI application, not the CLI. Subscription authentication is detected for Gemini; Claude reports unavailable.

## Findings register

- P1: AI-driven project with missing plan provenance bypassed the interim guard. Fixed by checking project mode in approval, publication, authorization, and active-plan execution checks; regression added. Explicit manual fixtures preserve their original tests.
- P1: Gemini Vertex mode could be classified as subscription auth. Vertex flags/settings now fail subscription discovery, the CLI strips the Vertex flag, and the project provider adapter rechecks authentication. Focused provider tests pass.
- P1: A local-labeled provider could point to a remote or metered endpoint. Project AI execution now restricts local providers to loopback, local-free containers without API-key configuration; focused test added.
- P1: Requested reviews could remain indefinitely pending after restart. Added lease-aware startup/periodic recovery with capped per-session scheduling; restart and fencing regression tests pass.
- P1: Reviewer aliases and actual model family are not verified; `approval_eligible` remains false and the interim guard remains enabled.
- P1: Corrective planning requires a genuinely trusted constraint validator; no production validator, automatic re-review, retry orchestration, or escalation is wired.
- P1: Authenticated local API identity does not establish a verified human Project Owner, and project-specific user authorization is not established.
- P2: The UI lacks plan comparisons and corrective-planning controls. Review errors expose generic failure rather than a detailed safe reason.

## Principal files changed during this integration

- Backend: `src/dagger/semantic_review_workflow.py`, `semantic_reviewer.py`, `semantic_correction.py`, `semantic_assessment.py`, `project_review.py`, `project_db.py`, `project_schema.py`, `project_ai.py`, `server_project.py`, `server.py`, provider discovery/runners and dynamic assignment.
- Frontend: `frontend/src/components/SemanticReviewPanel.tsx`, `PlanReviewView.tsx`, `frontend/src/api/project.ts`, and `frontend/src/types/project.ts`.
- Tests: `tests/test_semantic_assessment.py`, `test_semantic_reviewer_execution.py`, `test_semantic_review_persistence.py`, `test_semantic_review_routes.py`, `test_semantic_correction.py`, provider tests, and explicit MANUAL-mode fixtures in `test_project_governance_e2e.py`.
- Documentation: `docs/project-lifecycle/02-data-model-and-migrations.md`.

## Next action

Implement verified human/project authorization, provider execution isolation, and a trusted correction validator; integrate correction/re-review and a functional approval gate. Then execute the live synthetic-project acceptance scenarios. The readiness report is `001-D-READINESS.md`.
