# PERSONAL_LOCAL RC1 Progress Report

Updated: 2026-12-21. Worktree preserved; no commit, push, paid API request,
actual-owner enrollment, or RadioForge implementation.

## Summary

The RC1 continuation addressed the four engineering workstreams still
actionable without a live provider: durable corrective execution, consistent
provider/model selection provenance, explicit existing-repository onboarding,
and diagnostic accuracy. Frontend onboarding was improved and exercised
against a disposable local backend. The full backend suite passes.

**Operational acceptance remains conditional.** Provider/catalog discovery
was exercised, but no model-generation request was made. Consequently, the
live discovery → planning → independent review → correction/re-review →
approval/authorization → development sequence and independent real-browser
QA remain open. The
[Readiness Assessment](./PERSONAL-LOCAL-RC1-READINESS.md) records each
acceptance gate and separate deployment-profile decisions.

## Preservation

- The recoverable pre-integration snapshot was preserved at
  `/home/xbyooki/dagger-development-snapshots/dagger-001d-closure-20261221-1955/dagger-development.tar.gz`
  with recorded SHA-256
  `f1b53af727b1453ad2373e41d7b3cc4768f3d6cc98cd5b635a049df570a54b53`.
- Existing uncommitted work was not reverted. The historical handoff and
  sprint patch were not searched for or reapplied; current working-tree state
  was the implementation baseline.
- Work remained in a disposable synthetic project/database. The actual
  Project Owner was not enrolled; no existing project was enrolled or
  modified.
- No commit or push was created.

## Workstream status

| Workstream | Delivered | Remaining |
|---|---|---|
| A — Durable corrective workflow | Persistent correction execution and linkage to project, source plan/review, findings, planner/provider/model, bounded attempts/status/checkpoints, draft and re-review; duplicate submission protection, interrupted-work recovery, repeated-identical-finding escalation, and owner escalation. Corrections remain unapproved and preserve unaffected work. | Restart/retry and idempotency are covered offline; a real provider interruption and resumed correction were not exercised. |
| B — Provider/model selection | `AUTOMATIC`, `PROVIDER_PREFERENCE`, and `MANUAL` modes with explicit fallback behavior, eligibility checks, rationale and execution provenance across project lifecycle, orchestration, management, workspace intake, development, and review paths. Reviewer independence remains mandatory. | No live two-provider development/reassignment exercise; `/grillme` workspace threads have no project association and therefore use the default governance scope. |
| C — Project initialization | Explicit repository selection and state external to the target tree; duplicate/ambiguous workspace protections; setup card and provider-discovery control; provider executable/version visibility corrected to use DAGGER's resolver; diagnostic SkillForge check moved to the install root. Quickstart documents only existing CLI commands. | CLI does not offer a dedicated `init`, `status`, whole-run `pause`, or whole-run `resume`; lifecycle initialization is in the UI and sprint pause/resume is in the UI. |
| D — Controlled live acceptance | Browser/backend smoke verified disposable project creation, `AI_DRIVEN` mode, setup card, provider discovery, and the repaired modal at the test viewport. Provider discovery did not submit a generation prompt. | No AI-driven discovery/planning/review/correction/development, no browser approval, no provider reassignment, and no restart during a live provider call. |
| E — Independent QA | Separate QA agent completed offline review scenarios and confirmed the project-ID planner fix and `/grillme` assignment provenance. | QA did not exercise a live provider or browser lifecycle; it is not sign-off on the final tree. Independent real-backend browser A–F acceptance remains required. |
| F — Quality/delivery | Targeted unused imports were cleaned where in scope; diagnostics and focused changes lint; frontend build and complete backend suite pass; new readiness, progress, and quickstart documents are linked from the lifecycle index. | Existing frontend chunk-size advisory and pytest-asyncio configuration warning are non-blocking maintenance items. |

## Implementation and defect notes

- The graph had placed `_project_id` on model-validated milestone objects.
  Project identity now remains in graph state and is forwarded to worker
  state, avoiding strict schema rejection while preserving project-scoped
  fallback audit.
- Context-aware ProjectManager planner callbacks now receive the task's
  `project_id`; one-argument callbacks remain compatible. This closes the
  default-policy routing defect found by independent QA.
- Provider status and diagnostics use `resolve_cli_executable`, including
  supported NVM locations, rather than reporting installed Codex/Copilot
  executables as missing merely because they are absent from the inherited
  `PATH`.
- `doctor` previously checked for `external/SkillForge` inside the selected
  target repository. That incorrectly failed ordinary projects even though
  DAGGER supplies bundled skills from its install root. The check now
  validates the install root; a focused regression test uses distinct
  install and project directories.
- The new-project modal now scrolls within the viewport. Project Overview
  has an explicit, user-triggered provider-discovery action; discovery does
  not automatically trust a provider. Unknown subscription allowance/reset
  values remain unknown.
- README authentication/security wording and the user quickstart were
  corrected. The quickstart does not advertise nonexistent CLI commands.

## Independent QA record

A separate QA agent reported the following offline scenario grades:

| Scenario | Reported grade |
|---|---|
| A — Deliberately deficient plan | C |
| B — Independently valid plan | C |
| C — Material changes after review | B |
| D — Application/provider interruption | C |
| E — Eligible reviewer failover | C |
| F — Governance and project isolation | B |

Overall live operational acceptance was graded **D**. QA confirmed that
`/grillme` persists dynamic assignment provenance and that project ID now
reaches the ProjectManager planner. Its work was synthetic/offline and did
not include real-provider execution or browser testing. The coordinator's
browser smoke is likewise not independent QA.

## Verification log

- `uv run pytest -v`: **543 passed in 105.45s** after the final diagnostics
  changes.
- `uv run pytest -q tests/test_diagnostics.py`: **8 passed in 6.06s**.
- Focused correction/assignment/onboarding tests: **85 passed** (earlier
targeted run); focused project policy/provider/`/grillme` tests: **56
passed**; project manager/graph regressions: **7 passed**.
- Targeted Ruff checks and `git diff --check`: passed.
- `cd frontend && npm run build`: passed; Vite reported a 729.17 kB minified
  JavaScript chunk above its 500 kB advisory threshold.
- `dagger run --help` verified the `goal` positional argument and
  `--task-id` option. Local `info` and non-live `doctor` were run against the
  disposable workspace; final doctor result was `status=ok`, with 7/7
  invariants, 5/5 control-plane checks, and 4/5 monitored provider entries
  authenticated. No live diagnostic probe was requested.
- Browser against a real local backend verified synthetic project creation,
  setup card creation, AI-driven mode, provider discovery, and modal access
  at the acceptance viewport. It did not trigger generation or governance
  actions.
- Provider discovery/catalog inspection is not counted as provider model
  execution. No paid API request, real provider-generation prompt,
  owner enrollment, account change, RadioForge operation, commit, or push
  occurred.

The full suite emits the existing `pytest-asyncio` fixture-loop-scope
deprecation warning. The frontend build emits the existing bundle-size
advisory. Neither caused a test or build failure.

## Remaining blockers and exact next actions

1. **Live provider acceptance — required for PERSONAL_LOCAL RC1 operational
   sign-off.** In a disposable synthetic project, a user must explicitly
   enable and trust an already authenticated subscription CLI or local
   provider. Then an independent QA operator must run at least three
   discovery turns, generate requirements/architecture/backlog/sprint plan,
   perform independent review, trigger a correction/re-review if findings
   require it, and record provider/model provenance. Do not select a metered
   API or change provider credentials/entitlements.
2. **Approval and development acceptance — required for PERSONAL_LOCAL
   operational sign-off.** Using only an authorized disposable test identity,
   demonstrate separate human approval, backlog publication, development
   authorization, bounded task execution, independent validation, history
   inspection, and restart recovery. Do not use the actual owner identity.
3. **Independent real-backend browser QA — required for PERSONAL_LOCAL
   operational sign-off.** QA must independently record project creation,
   provider selection, guided discovery, backlog, findings, correction,
   re-review, revision comparison, eligibility, authorization denial/
   approval paths, and recovery. Developer tests or the coordinator's smoke
   are not substitutes.
4. **Provider reassignment — required to claim multi-provider development.**
   Make at least two eligible non-metered providers available and explicitly
   trusted for the disposable project; demonstrate bounded failover and
   persisted history. If only one provider is available, mark reassignment
   unverified rather than simulated.
5. **Higher-assurance boundary — not a PERSONAL_LOCAL blocker.** Add and
   canary-verify OS-enforced workspace/network/credential restrictions and
   independently verified model identity only for projects whose selected
   policy requires them.
6. **RadioForge — no work started.** Discovery readiness itself requires a
   separately approved project-selection/provider exercise; implementation
   remains blocked until discovery, semantic review, human approval, and
   development authorization have all passed.
