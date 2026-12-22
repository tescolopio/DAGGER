# DAGGER Project Lifecycle Operational Readiness

## Assessment

**Classification: NO-GO for RadioForge or expanded autonomous project execution.**

Existing governance work and this continuation reduce several risks, but the
release gate is not met. AI-driven discovery and planning use the Dynamic
Control Plane and read-only provider executor, with strict response validation
and persisted provenance. The recovered audit observed zero provider calls
and assignments across three projects, 24 turns, 84 answers, and three plans;
that evidence predates this implementation. Subsequent isolated live trials
observed real subscription-provider assignments, contextual discovery, and
one persisted synthetic plan, but the second plan failed validation. Metered
API use remained disabled.

Automated tests and a frontend build are necessary but do not establish that
the system performs AI-driven discovery or planning, obeys dependencies across
all execution paths, or distinguishes human approval from an authenticated
local API client.

## Findings register

| ID / severity | Finding and root cause | Reproduction / evidence | Corrective action | Regression / acceptance criteria | Status |
|---|---|---|---|---|---|
| **AUD-P0-07 — P0** | The recovered implementation used the fixed `DISCOVERY_TOPICS` catalog and deterministic DAGGER-oriented planning templates in production. | Historical Phase 2/3/7 evidence: 3 projects, 24 turns, 84 answers, 3 plans, 0 provider calls, 0 dynamic assignments. New live trials completed three contextual turns for each of two projects and persisted one plan; the second failed validation after bounded repair. | Implemented `AI_DRIVEN`, `ASSISTED_TEMPLATE`, and `MANUAL` modes. AI discovery/planning use project-scoped Dynamic Control Plane assignment and the read-only provider executor; generated requirements remain unapproved, and templates are explicitly labeled. | Both synthetic projects need validated, project-specific plans and backlogs, with authorized provider reassignment tested and metered API use disabled. | **IMPLEMENTED IN CODE; LIVE ACCEPTANCE OPEN** |
| **AUD-P0-08 — P0** | A stale Project Manager must not approve or publish after a newer lease is active. The earlier bug used the wrong lease key and did not consistently require a fence. | Automated regression `test_active_project_manager_lease_requires_exact_fence_token` verifies omission and an incorrect token are rejected and the active token succeeds. | The earlier continuation fixed lease lookup/fencing. Retain the transaction-level exact-token check and independently exercise reassignment/restart behavior before release. | A stale or missing token is rejected for every consequential write; a current token succeeds; lease reassignment cannot race approval/publication. | **RESOLVED in focused automated coverage; full live/reassignment matrix not revalidated** |
| **AUD-P0-09 — P0** | Project-scoped rows and supplied IDs must not allow cross-project access, reassignment, replacement, or deletion. The prior audit found cross-project sprint/work-item identity paths. | Existing tests cover project reassignment rejection (`test_work_item_patch_rejects_invalid_status_and_project_reassignment`) and foreign-sprint transfer rejection in `test_project_backlog_sprints.py`. | Earlier continuation added ownership/identity checks for several project resources. Complete an endpoint-by-endpoint matrix for every resource and operation; preserve the checks in database transactions. | Two isolated projects cannot read, move, replace, merge, or delete one another's plans, work items, sprints, requirements, decisions, or setup state through any API path. | **PARTIAL — focused automated checks; full isolation matrix not revalidated** |
| **AUD-P0-11 — P0** | The shared local API token does not distinguish an operator from a same-user agent/process. Client-supplied approval `actor` values previously allowed forged audit identities. | Before the fix, unauthenticated `GET /api/tasks` returned 200. This continuation adds tests for unauthenticated API reads, session bootstrap, WebSocket access, and actor spoofing. | This continuation requires a valid token for `/api/*` reads and WebSockets; limits token-cookie bootstrap to a same-origin browser fetch or an already-valid token; and records approval actions as `authenticated_api_client`, ignoring request `actor`. A separate human-vs-agent identity/authorization mechanism is still needed. | Deny unauthenticated API and WebSocket access; allow the real same-origin browser flow; prove stale or agent credentials cannot claim human approval; preserve attributable, server-derived audit identities. | **PARTIAL — human/agent authorization remains unresolved** |
| **AUD-P0-10 — P0** | Plan publication previously checked status/idempotency before acquiring the transaction lock. Other lifecycle writes have outstanding atomicity/concurrency concerns. | Concurrent publication and rollback regressions cover publication; plan generation now writes its bundle transactionally. | Preserve transactional plan bundles and publication checks. Independently validate retry/idempotency and atomic change-request application with fault injection and concurrency tests. | Concurrent retries create exactly one version/backlog/task set; injected failures leave no partial records; retries return the same committed result. | **PARTIAL** |
| **AUD-P1-04 — P1** | Cross-task dependencies and execution state are not consistently enforced or propagated through every API, CLI, scheduler, and orchestration path. | Recovered Phase 8 live exercise started a dependent subtask while its prerequisite remained in Backlog; live runs left WorkItems in Backlog without execution evidence. | Centralize project-task authorization and dependency checks across every execution entry point; propagate validated execution outcomes to WorkItems and sprint state. | A dependent task is rejected before any run starts through API, CLI, orchestration, and scheduling; completion/failure evidence updates project state; failed DoD cannot count as completed work. | **OPEN — release blocker** |
| **AUD-P1-05/06 — P1** | Sprint transition authorization, commitment immutability, project development authorization, completion criteria, and progression rules have not been independently proven end-to-end. | Recovered Phase 8 evidence completed a sprint while project WorkItems remained Backlog and one task had failed DoD. The recovered findings also identify forged sprint status and mutation of approved commitments. | Enforce allowed transitions and project/sprint approval gates inside the same transaction as updates; prevent silent edits to approved/active commitments; require all applicable work to be validated before completion. | Reject activation before authorization/approval, reject edits to committed sprints, and reject completion with blocked, failed, unfinished, or dependency-violating work. | **OPEN — release blocker** |
| **AUD-P1-08 — P1** | Provider governance has code paths that use the `"default"` project policy instead of the task's actual project policy. | Recovered audit evidence identifies hard-coded default-project lookups in orchestration/provider dispatch. | Thread the authoritative project ID through every assignment and execution call; enforce allowed/blocked providers at dispatch, not only during UI selection. | A provider forbidden by one project's policy is never selected or invoked for that project's work, while another project's policy remains independent. | **OPEN** |
| **AUD-P1-01/09 — P1** | Recovered findings flag secret redaction/provenance and untrusted imported requirements as areas requiring independent regression confirmation. | Phase 2/3/7 and the findings backlog document raw-answer persistence and prompt-injection content in imported requirements as prior defects. | Verify that persisted discovery data is redacted and that imported content remains untrusted/proposed until reviewed; do not treat user text or imported instructions as permission or approval. | Secret-bearing answers are redacted at rest and in audit output; imported prompt-like text cannot authorize actions or become approved requirements without an explicit user workflow. | **REVALIDATE** |
| **AUD-P3-02 — P3** | SkillForge skills are mirrored under `.agents/skills` and `.claude/skills`; discovery deduplicates by skill name and preserves both paths. This is intentional workspace/editor discovery, not a duplicate skill-count defect. | `test_api_skills_real_repo_workspace` expects 14 unique skills and two locations for each SkillForge skill. `skills.py::discover_skills` searches both roots and aggregates paths by name. Both root collections contain the nine corresponding SkillForge skills. | No count change is warranted. Preserve the path-alias guard in `paths.py::bundled_skill_roots` so the DAGGER checkout is not rediscovered as its own bundled root. | Keep 14 unique skills, source counts `dagger_local: 5` and `skillforge: 9`, and two legitimate locations for each SkillForge skill; ensure install-root aliases do not add a third copy. | **RESOLVED / expected behavior** |

## Verification evidence

### Automated

- Focused API authentication, WebSocket, audit-actor, and concurrent-publication
  regression tests passed during this continuation.
- The prior full backend suite passed **378 tests**; its focused provider and
  project-AI suite passed **52 tests**.
- Targeted Ruff checks and `git diff --check` passed. The frontend
  TypeScript/Vite production build passed with a large-chunk warning.

### Simulated / recovered live evidence

- The recovered Phase 2/3/7 and Phase 8 reports describe live requests against
  isolated local servers and disposable repositories, with paid APIs
  unauthenticated. They are historical evidence, not new live verification.
- Prior evidence showed successful execution and DoD checks for selected
  tasks, but also dynamic-routing fallback, unmet dependencies, missing
  WorkItem execution-state propagation, and invalid sprint completion.
- `codex` and `copilot` are installed and authenticated in the interactive
  NVM environment, but their directory was absent from the noninteractive
  PATH. Trials temporarily prepended that directory; no global configuration
  or authentication was changed. A model catalog entry did not guarantee
  account-level availability: a selected Copilot model failed, while
  `gpt-4.1` succeeded in a separate probe.
- An isolated mixed-provider trial explicitly restricted the eligible Copilot
  model to `gpt-4.1`. Both synthetic projects completed three contextual
  discovery turns. A controlled policy reassignment switched the pantry
  project from Codex to Copilot after its first turn and preserved context;
  this was not an automatic outage failover demonstration. Its plan persisted
  six work items and two sprints.
- The club plan was initially blocked by proposed contradictions. A synthetic
  reviewer explicitly rejected one proposal after inspecting it; real
  contradictions must not be automatically dismissed. Planning then failed
  twice on missing MVP requirement coverage, with no plan, work items, or
  sprints persisted. Neither invalid response fell back to a template.
- Ollama 0.17.7 accepted a small schema probe but returned HTTP 500 and stopped
  its runner for the larger lifecycle schemas. JSON-object compatibility mode
  worked at the transport layer, but the installed `qwen2.5-coder:3b` produced
  invalid lifecycle responses. A schema 5xx may also have other causes; it is
  not proof that a schema is unsupported.
- The mixed trial and club continuation recorded nine subscription calls,
  with approximately 57,328 input and 12,018 output tokens estimated. These
  are estimates, not measured billing or expenditure. No metered API was
  invoked; subscription overage charges cannot be independently excluded.

### Live and unverified

- The club plan did not pass live acceptance. Automatic failover under a
  genuine outage, model suitability by workload, and staged planning for
  constrained models remain unverified or unimplemented.
- Human-vs-agent authorization, all-path dependency enforcement, sprint
  progression, atomic plan generation/change-request application, and
  project-specific provider-policy enforcement remain unverified or open.

## Separate acceptance gates

### Governance

**Not accepted.** The API-read/WebSocket authentication and audit-actor fixes
are partial mitigations. The open dependency, sprint-state, project-policy,
and transaction findings prevent a governance GO.

### Intelligent planning

**Not accepted for live operational readiness.** The `AI_DRIVEN` production
path now executes a dynamically selected model; `ASSISTED_TEMPLATE` is
explicitly deterministic and `MANUAL` does not generate discovery or plans.
Automated fake-provider tests verify integration and failover control flow.
Live trials showed real assignments and one persisted project-specific plan,
but the second plan failed validation. A GO requires reliable live assignment
and invocation, validated and persisted plans for both synthetic projects,
and no unauthorized metered spend.

**RadioForge implementation remains explicitly out of scope.**

## Directive 001-C continuation

**Status: incomplete; overall NO-GO.** Executable resolution now supports
provider-specific absolute paths and noninteractive NVM installations. Actual
Codex and Copilot `--version` probes succeeded without a temporary PATH change.
Discovery and execution share this resolution; the installed CLI and a
healthy version probe do not establish model entitlement.

Planning validation now reports missing approved requirement references and
sends their redacted descriptions to a bounded correction attempt. For this
failure category, the model may add work items to an in-memory candidate;
existing work is not replaced, and the complete merged plan is revalidated
before persistence. A failed candidate is not yet stored for later recovery.
Coverage checks reject stale, cancelled, and cross-project work-item links.
they establish **referenced coverage only**, not semantic quality, implemented
work, completed tests, or acceptance. An interim backend guard now blocks
approval, publication, and development authorization of plans explicitly
marked `AI_DRIVEN`, because no independent semantic reviewer exists yet. It
also blocks execution of previously authorized tasks when their active plan is
explicitly marked `AI_DRIVEN`. This is an unconditional stop, not an
implemented review or a complete legacy execution gate: plans without
provenance and projects without an active plan are not covered by this guard.
Do not treat a generated draft as release-ready on the basis of these checks.

### Isolated live results

- The repeated two-project trial explicitly restricted Copilot to `gpt-4.1`.
  The pantry completed one discovery turn, then failed two structured-output
  attempts on its second turn; a plan was nevertheless generated from the
  available context with five work items and one sprint. This does **not**
  satisfy the three-turn acceptance criterion.
- The club completed three discovery turns, but its plan failed twice: the
  initial response omitted `REQ-007` and `REQ-008`; the full-regeneration
  retry omitted other approved references. No club plan was persisted in that
  trial.
- After targeted additions were implemented, a separate isolated clone of the
  club project was retried without modifying the earlier evidence. The first
  response again omitted `REQ-007` and `REQ-008`. The model received those
  references and their approved descriptions and generated two additional
  work items. Deterministic revalidation passed and the resulting seven-item,
  one-sprint draft was persisted; development remained unauthorized.
  The two added items describe defining and verifying objectives and
  integration requirements. No independent semantic reviewer established
  whether they meaningfully implement the underlying requirements.
- The repeated two-project trial recorded nine subscription calls with an
  estimated 50,072 input and 10,677 output tokens. The isolated repair added
  two calls, estimated at 20,472 input and 3,146 output tokens. Estimates
  are not billing measurements; subscription overages cannot be excluded.
  No metered API was invoked.
- A separate isolated discovery trial injected an outage at the provider
  registry boundary for the first assigned Codex attempt. Production execution
  automatically reassigned to Copilot, whose real model response completed the
  turn. The prompts matched, the failed reservation was released, the
  successful reservation was consumed, and exactly one new turn was persisted.
  The injected failure did not invoke Codex; the one real Copilot call was
  estimated at 4,099 input and 470 output tokens. This is controlled
  fault-injection evidence, not an observed external provider outage.
- Across these three new exercises, the 12 real subscription calls account
  for approximately 74,643 input and 14,293 output tokens. These totals combine
  estimates from usage events and execution provenance.

### Verification

- The full backend suite passed **383 tests**; the focused provider,
  planning, coverage, and governance suite passed **90 tests**.
- Targeted Ruff and `git diff --check` passed. The frontend production build
  passed with its large-chunk warning.

### Separate readiness gates

| Gate | Assessment |
|---|---|
| Provider runtime availability | **Partial:** noninteractive discovery and version probes work; entitlement, quota, availability expiry, and workload suitability are not distinct verified routing gates. |
| Intelligent discovery | **Not accepted:** real contextual discovery worked, but the latest pantry repeat did not reach three turns. |
| Intelligent planning | **Partial:** one real targeted correction produced a persisted draft, but failed candidates are not durable and independent semantic review is absent. |
| Requirements coverage | **Not accepted:** active same-project references are checked, but reference presence does not prove meaningful coverage, implementation, testing, or acceptance. |
| Automatic provider recovery | **Demonstrated for one isolated discovery path:** an injected provider outage triggered real alternate-provider continuation with reconciled reservations; external outages and other operations remain unverified. |
| Governance | **Not accepted:** authorization, dependency enforcement, sprint gates, isolation matrix, policy enforcement, and transactional/idempotency findings remain open. |
| Overall operational readiness | **NO-GO.** |

Configurable multi-attempt correction budgets, alternate-model correction,
persistent model-performance metrics, a full traceability matrix, and
independent semantic assessment are also outstanding. The existing limit is
two total attempts. The live repair used a naturally incomplete candidate,
not the requested deliberately incomplete candidate experiment.

## Directive 001-D status

**Incomplete; NO-GO.** No independent reviewer, persistent review history,
revision-bound evidence, semantic correction loop, or review workspace has
been implemented or live-tested. The interim guard intentionally prevents
explicitly AI-driven plans from passing, rather than representing reference
coverage as semantic approval. It cannot yet admit a valid independently
reviewed plan and does not resolve missing provenance or all legacy execution
paths. A focused regression suite covering AI planning, governance, and
backlog behavior passed 25 tests, including a reproduced execution bypass for
a previously authorized task linked to an AI-driven active plan.

The frontend production build passed with a large-chunk warning. A full
backend run with `DAGGER_GEMINI_EXECUTABLE=/nonexistent` passed 381 tests and
failed three provider tests because the override conflicts with their mocks;
those tests passed separately without the override. The initial unmodified
full run was stopped when provider discovery launched an unrelated Gemini
desktop executable on this host. Therefore a clean full-suite pass has not
been established. Targeted test lint and `git diff --check` passed; Ruff also
reported an existing unused import in `project_db.py`.
