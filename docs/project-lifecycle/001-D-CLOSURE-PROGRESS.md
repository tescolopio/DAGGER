# Directive 001-D Closure Progress Board

Updated: 2026-12-21. Worktree preserved; no commit, push, paid API request, or
RadioForge implementation.

## Preservation and baseline

- Recoverable snapshot:
  `/home/xbyooki/dagger-development-snapshots/dagger-001d-closure-20261221-1955/dagger-development.tar.gz`
- Snapshot SHA-256:
  `f1b53af727b1453ad2373e41d7b3cc4768f3d6cc98cd5b635a049df570a54b53`
- Prior readiness evidence remains in
  [001-D-READINESS.md](./001-D-READINESS.md),
  [001-D-PROGRESS.md](./001-D-PROGRESS.md), and
  [07-operational-readiness.md](./07-operational-readiness.md).
- Actual owner enrollment was not performed. Browser QA used disposable local
  identity/project data; no existing project was modified.

## Workstreams

| Workstream | Status | Completed in this continuation | Remaining / acceptance |
|---|---|---|---|
| Identity and project authorization | **Partial** | Project owner/admin membership checks run inside plan approval, publication, development authorization, and reviewer-assurance transactions. Audit identity is committed atomically. Tests prove non-member denial and actor attribution. | Actual owner must enroll on the deployed instance; independent identity proof/MFA or supported IdP/OS integration is a higher-assurance extension. Non-project role enforcement and the full membership/revocation matrix remain open. |
| Provider isolation | **Trusted-local limitation** | PERSONAL_LOCAL requires explicit project provider trust. CLI execution still uses the local user's OS access; no sandbox is represented as proven. | Implement and canary-verify OS/container restrictions for projects whose assurance policy requires isolation. |
| Reviewer assurance | **Partial for PERSONAL_LOCAL** | Fresh review evidence, qualified reviewer capability, distinct reported provider/model and separate execution provenance are checked. PERSONAL_LOCAL records IR-2 without claiming verified model-family identity. | Verify canonical model identity/family for stronger assurance; provider isolation remains required only for higher-assurance profiles. |
| Trusted correction validator | **Partial** | Production route uses server-owned deterministic validation bound to current project, plan, review, requirements, findings, and blocking decisions. | Cover the full financial/provider/security/architecture/scope/completed-work matrix and independent semantic assessment. |
| Corrective lifecycle | **Partial** | Bounded correction persists additive, unapproved drafts with a pending re-review in one transaction. Startup recovery reschedules pending reviews with bounded retries. | Durable idempotent correction requests and cross-request attempt budget/recovery; alternate planner, correction of existing work, and owner escalation remain open. |
| Approval governance | **Implemented with acceptance gaps** | Shared eligibility evaluation now serves the read response and transactional approval, publication, and development-authorization writes. It checks status, independent review, assurance, evidence/coverage/findings, and expenditure; authority and lease checks remain atomic. | Independent QA and end-to-end live acceptance remain. AI plans are not blanket-rejected; eligibility depends on the review gates. |
| Frontend | **Partial** | Production build passes. A real browser loaded the current production UI against a disposable backend and displayed synthetic provider/model and disabled paid-consumption controls. | Browser acceptance for AI generation, review history, corrective progress/re-review, eligibility explanations, and approval; no provider/model call was made. |
| Independent QA | **Blocked / unassigned** | Coordinator completed full offline regression and synthetic-provider browser smoke. | Assign an independent QA owner and run scenarios A–F, recording each metric and limitation. |

## Findings register

| Priority | Finding | Status |
|---|---|---|
| P1 | Approval/publication/authorization store operations did not independently verify project human authority in their mutation transaction. | **Remediated:** transactional membership checks and audit writes; regression coverage included in the 527-test suite. |
| P1 | Assurance reduction needed owner-only transactional enforcement. | **Remediated in store path:** owner/admin membership checked in transaction; only project owner may lower the configured level. |
| P1 | Combined approval, backlog publication, and development authorization obscured distinct governance actions. | **Mitigated:** combined API returns 409 without mutation and frontend action removed. |
| P1 | Approval UI and writes did not share one eligibility evaluator, including the expenditure gate. | **Remediated:** common evaluator now runs for UI status and in the approval/publication/authorization transactions; regression test covers expenditure eligibility. |
| P1 | Provider execution isolation and reviewer model-family identity are unverified. | **Open for higher assurance:** PERSONAL_LOCAL explicitly trusts local execution and records reported provenance without claiming model-family independence. |
| P1 | Corrective planning is not a durable, complete corrective/re-review lifecycle. | **Partially remediated:** the draft and re-review persist atomically and pending reviews recover after restart; correction request idempotency and cross-request budgets remain open. |
| P1 | No independent QA owner or complete synthetic scenarios A–F. | **Open:** coordinator test results are not independent sign-off. |
| P2 | Vite proxy forwarded dev-origin headers rejected by same-origin auth. | **Remediated:** same-origin dev requests rewrite Origin/Referer to the fixed loopback backend; manual browser login and project creation passed. Cross-origin requests are not rewritten. |
| P2 | Ruff reports unused imports in the touched lifecycle store/test modules. | **Open cleanup debt:** the targeted run found 6 pre-existing F401 findings; unrelated cleanup was not mixed into this work. |

## Verification log

- Focused governance/review run:
  **81 passed in 23.01 seconds**.
- Full backend command `uv run pytest -v`:
  **527 passed in 104.23 seconds**.
- Test harness blocked loopback provider connections in **31 tests (35
  attempts)**. This is not a runtime sandbox claim.
- Frontend command `cd frontend && npm run build`: passed. Vite reports
  `index` JavaScript at **722.58 kB**, above the 500 kB advisory.
- Real browser against the disposable local backend:
  - loaded the current production bundle and synthetic project;
  - displayed the synthetic authenticated provider/model and assignment-policy
    controls;
  - confirmed metered API consumption was disabled;
  - did not invoke a provider/model or change an actual project.
- `git diff --check`: passed.
- Targeted Ruff check: 6 pre-existing F401 unused-import findings remain in
  the changed lifecycle store/test modules. No broad auto-fix was applied.
- No dynamic provider/model call, live reviewer call, metered API request,
  commit, push, or RadioForge operation occurred.

## Current decisions and dependencies

- Actual owner enrollment on the deployed instance remains a local setup
  action; enterprise identity integration is not a PERSONAL_LOCAL prerequisite.
- A real eligible provider must be installed/authenticated independently by
  the owner before bounded live verification. The audit used only a synthetic
  provider record and made no provider call.
- Provider sandboxing and canonical reviewer identity/family are
  higher-assurance dependencies; local trust and reported provenance remain
  explicit.
- Independent QA ownership remains unassigned. QA must run and record A–F
  before full operational acceptance.

## Next actions

1. Keep metered API consumption disabled and retain explicit local-provider
   trust.
2. Implement durable correction request idempotency, a cross-request attempt
   budget, and recovery for interrupted generation.
3. If universal dynamic routing is required, route the workspace `/grillme`
   intake chat through the dynamic assignment/provenance path; otherwise keep
   its user-selected provider/model behavior clearly distinguished.
4. Arrange bounded live verification using an existing eligible
   subscription/local provider without changing account settings.
5. Assign independent QA to execute and report scenarios A–F.
6. Reassess HIGH_ASSURANCE separately after isolation and verified canonical
   reviewer provenance are available; enterprise identity/multi-user work
   remains future scope.
