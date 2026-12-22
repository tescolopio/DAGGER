# Directive 001-D Closure Readiness

Assessment date: 2026-12-21

## 1. Executive assessment

**PERSONAL_LOCAL: PARTIAL — suitable for controlled, single-user local
development exercises, but the complete live operational workflow is not yet
accepted.**

AI-driven project discovery and planning use the dynamic assignment and
provider-execution path, persist execution provenance, and fail closed without
silently switching to deterministic templates. `ASSISTED_TEMPLATE` is an
explicit, visibly labeled deterministic mode; `MANUAL` generates neither
discovery questions nor plans. A shared lifecycle eligibility check now
enforces plan status, current independent review, reviewer assurance,
coverage/findings, and expenditure approval in transactional approval,
publication, and development-authorization writes. Metered providers remain
excluded from project AI execution.

The remaining personal-profile acceptance gaps are a durable cross-request
correction-attempt budget/idempotency lifecycle, a bounded live run through an
actual independently authenticated subscription/local provider, and
independent QA of the complete synthetic scenarios A–F. The separate
workspace `/grillme` intake chat makes a real provider call but uses its
user-selected provider/model rather than the dynamic assignment optimizer;
the project-lifecycle AI_DRIVEN flow is the path verified for dynamic
assignment. This does not make enterprise SSO or universal OS isolation a
personal-profile prerequisite. No real provider/model request, actual Project
Owner enrollment, paid API request, commit, push, or RadioForge work occurred.

## 2. Scope and preserved evidence

- The pre-change snapshot remains at
  `/home/xbyooki/dagger-development-snapshots/dagger-001d-closure-20261221-1955/dagger-development.tar.gz`
  (SHA-256 `f1b53af727b1453ad2373e41d7b3cc4768f3d6cc98cd5b635a049df570a54b53`).
- Earlier assessments remain unchanged:
  [001-D-READINESS.md](./001-D-READINESS.md),
  [001-D-PROGRESS.md](./001-D-PROGRESS.md), and
  [07-operational-readiness.md](./07-operational-readiness.md).
- `DAGGER-Copilot-handoff.md` and `DAGGER-sprint-closure.patch` were not
  present under `/mnt/d/source/Personal` when checked. Their contents and
  compatibility therefore could not be independently reviewed or applied;
  work continued from the preserved worktree and prior session evidence.
- Existing uncommitted changes were preserved. No commit or push was made.
- Validation used disposable local databases/projects; the actual project
  owner was not enrolled and no existing project was attached or modified.

## 3. Milestone completion matrix

| Milestone | Status | Evidence and remaining work |
|---|---|---|
| A — Human and agent identity | **Partial** | Local human/agent principals, roles, owner enrollment CLI, invitations, scoped agent credentials, sessions, and project membership checks exist. Lifecycle writes recheck human owner/admin membership transactionally and record the actor in the same transaction. The actual owner is not enrolled; this is a deployment setup action, not a reason to require enterprise identity for PERSONAL_LOCAL. |
| B — Provider execution isolation | **Trusted-local limitation** | PERSONAL_LOCAL requires explicit provider trust, but authorized CLIs still execute in the user's local environment; no OS-enforced workspace/network/credential sandbox or canary proof exists. This limitation is disclosed and is a blocker for higher-assurance use, not a universal personal-profile prerequisite. |
| C — Reviewer independence | **Partial for PERSONAL_LOCAL** | Reviews require a distinct reported provider/model execution, qualified reviewer capability, fresh evidence, and persist the provenance. PERSONAL_LOCAL records IR-2 from reported identity; canonical identity/family and OS isolation remain unknown. No model-family independence is claimed. |
| D — Trusted constraint validation | **Partial** | The production correction route uses a server-owned deterministic validator, binds proposals to current project/plan/review evidence, requires approved requirement references, maps work to findings, and blocks pending blocking decisions. It does not independently establish every semantic, architecture, security, or existing-work constraint. |
| E — Corrective planning | **Partial** | Corrections-required reviews can create additive, unapproved drafts and persist a new review in the same transaction. Pending reviews are recovered after restart. Each correction execution is bounded, but a durable idempotent request and cross-request attempt budget/recovery policy are not implemented. |
| F — Approval governance | **Implemented with acceptance gaps** | One shared eligibility evaluator is used by the read-only eligibility response and the transactional approval, publication, and development-authorization writes. It checks lifecycle status, current independent review, assurance, review evidence/coverage/findings, and expenditure approval; human authority and lease fences are checked in the same write transaction. AI plans are not blanket-rejected, but independent QA and live workflow acceptance remain open. The combined `approve-and-start` route remains disabled. |
| G — Frontend integration | **Partial** | Setup exposes AI-driven, assisted-template, and manual modes; provider/orchestration UI displays the synthetic provider and keeps metered API consumption disabled. A real browser reached the current production bundle against a disposable backend. Review/approval/correction interactions have automated coverage but were not completed in the browser because no real provider was invoked. |
| H — Independent verification | **Incomplete** | The coordinator ran the full offline suite and a synthetic-provider browser smoke. No separate QA owner completed scenarios A–F, and no real subscription provider/model was invoked. |

## 4. Implemented architecture and authentication evidence

- Local identity data distinguishes `human` and `agent` principals. Human
  sessions use an HTTP-only, SameSite-strict cookie; agent credentials are
  project- and role-scoped. Invitations are one-time and expiring. Human
  passphrase verification uses PBKDF2-HMAC-SHA256.
- First-owner enrollment is an interactive `dagger identity enroll-owner`
  CLI step with a confirmation phrase and passphrase. The actual owner must
  run it; this audit only enrolled a synthetic owner in disposable databases.
- The legacy shared API credential is treated as a service identity and
  cannot satisfy project membership or human governance authorization.
- Lifecycle approval, backlog publication, development authorization, and
  assurance-policy changes check a persisted human Project Owner or
  Administrator membership while holding the SQLite write transaction.
  Lowering assurance requires the Project Owner. Audit actor identity is
  persisted atomically with these operations.
- Regression coverage includes denial of a non-member approval, no plan state
  change after denial, and an audit actor matching the authorized synthetic
  owner. Focused governance tests passed.
- This is a functional local identity foundation, not production-grade proof
  of a person's identity. There is no external identity provider, OS-backed
  authentication assertion, MFA, or demonstrated protection against an
  unattended local process interacting with the enrollment terminal.

## 5. Provider isolation matrix

| Execution profile | Demonstrated boundary | Status |
|---|---|---|
| PERSONAL_LOCAL trusted CLI | Explicit project-scoped provider allowlist and local-trust confirmation; the provider still runs with the local user's actual OS access. | Available with a documented trust limitation; not represented as a sandbox. |
| Workspace-restricted | No OS-enforced workspace-only filesystem boundary or canary verification. | Not implemented; required only where the selected project assurance policy requires it. |
| Isolated review | No separate protected review environment/session with verified access restrictions. | Not implemented; higher-assurance limitation. |
| Containerized execution | No verified container policy, mount/network/credential restrictions, or canary result for review execution. | Not implemented; installed tools alone do not prove isolation. |
| Offline restricted | No enforced offline profile with verified credential/process restrictions. | Not implemented. |

Reviewer/provider assignment must not treat a prompt instruction, temporary
directory, CLI read-only flag, configured profile, or self-declared capability
as verified isolation. For PERSONAL_LOCAL the user explicitly trusts the local
provider execution environment; projects requiring enforced isolation must
use a stronger profile and remain blocked until that boundary is proven.

## 6. Reviewer independence matrix

| Assurance level | Required evidence | Current result |
|---|---|---|
| IR-0 — Unverified | No verified independence. | Not sufficient for an AI-driven plan's default PERSONAL_LOCAL policy. |
| IR-1 — Separate execution and isolated context | Distinct execution plus demonstrated isolated context. | Isolation not demonstrated. |
| IR-2 — Different qualified model | Qualified distinct reported model/provider and separate execution provenance. | **Achieved for PERSONAL_LOCAL records** when execution and capability checks pass; underlying identity remains provider-reported, not independently attested. |
| IR-3 — Different verified model family | Verified canonical model family differs. | Not achieved; canonical identity/family remain unknown. |
| IR-4 — Multiple independent reviewers | Multiple independently qualified reviewers. | Not achieved. |
| IR-5 — Technical and human specialist review | Independent technical and human specialist evidence. | Not achieved. |

Review records distinguish provider, requested/reported model, canonical
identity, session, required/achieved level, and isolation confidence. Unknown
identity is retained as unknown; provider names and model aliases are not
proof of underlying execution identity or family. PERSONAL_LOCAL IR-2 uses
reported execution provenance and a separately selected qualified model; it
must not be described as verified model-family independence. A passing review
does not grant approval.

## 7. Trusted validator evidence

`validate_trusted_constraints` binds project, plan, review, and evidence
digest; requires approved requirement/NFR references; verifies that corrective
work references findings for those requirements; and rejects pending blocking
decisions. Its strict additive proposal shape does not expose approval,
provider, expenditure, or requirement-edit fields.

The validator is deterministic, but its output is not a complete assessment
of approved architecture, provider policy, data classification, security
constraints, current financial limits, completed work conflicts, project
scope beyond requirement references, or semantic adequacy. A separate
independent semantic assessment and human resolution of ambiguity are still
required. The default validator is server-owned on the production route; the
Python service retains a validator parameter for controlled tests/internal
use, not as a client request field.

## 8. Corrective planning demonstration

Offline synthetic tests exercised a corrections-required review, validation
of finding-to-requirement links, bounded generation, duplicate/no-progress
rejection, stale-review rejection, persistence of an unapproved draft, and
preservation of the prior plan/work. The result remains a draft and never
approves or authorizes itself.

The persistence boundary now atomically saves the additive, unapproved
corrective draft and its pending re-review. Startup recovery scans pending
reviews and reschedules them with a bounded in-process retry count. A
correction execution permits at most two model attempts and does not alter
prior work. Still missing are durable idempotency and an attempt budget across
repeated/concurrent correction requests, recovery of an interrupted
correction-generation job, editing/replacing deficient existing work,
alternate qualified planners, and an explicit Project Owner escalation
workflow.

## 9. Functional approval gate results

| Operation | Current enforcement | Result |
|---|---|---|
| Review completion | Revision-bound execution evidence, reviewer provenance/capability checks, and assurance recording. | A completed review is not approval. |
| Human approval | Shared eligibility check runs inside the transaction; owner/admin membership and lease fence are checked atomically. | AI plans may become eligible only after a fresh passing independent review, required coverage/assurance, no open blocking finding, and any required expenditure approval. |
| Backlog publication | The same eligibility check runs in the transaction; membership and lease fence are checked there. | Only an approved, still-eligible plan can publish. |
| Development authorization | The same eligibility check runs in the transaction; membership and lease fence are checked there. | Only an approved/published, still-eligible plan can authorize development. |
| Combined approval/start | Endpoint returns 409 without making lifecycle changes; combined UI control removed. | Approval, publication, and authorization remain separate actions. |

The read-only eligibility response uses the same evaluator as the write
transactions, including the expenditure gate. Each write re-evaluates against
current persisted state; a prior UI result is not authorization. There is no
blanket AI-plan rejection, and the fail-closed checks remain active.

## 10. Frontend verification

- `cd frontend && npm run build` passed. Vite reports a 722.58 kB minified
  JavaScript chunk, above its 500 kB advisory threshold.
- A real browser loaded the current production bundle from a disposable local
  backend and displayed the synthetic PERSONAL_LOCAL project, its synthetic
  authenticated provider/model, and the assignment-policy controls.
- The assignment screen displayed metered API consumption as disabled. No
  provider/model operation, owner enrollment, or real project change was
  performed. Browser interaction with model generation, review, correction,
  or approval was intentionally not attempted.

## 11. Independent QA findings and scenario coverage

No separate QA owner was assigned. The coordinator performed code-level
verification, regression tests, and synthetic-provider browser smoke testing;
these are not independent QA sign-off.

| Scenario | Offline evidence | Live/browser evidence |
|---|---|---|
| A. Deliberately deficient plan | Synthetic review/correction tests exercise findings, constraints, additive drafts, and re-review persistence. | No live model lifecycle acceptance. |
| B. Independently valid plan | Synthetic reviewer tests prove separate reported model/provider provenance and transactional eligibility; model-family identity remains unknown. | Not run with a real provider. |
| C. Material changes after review | Revision-bound freshness and invalidation tests pass in the full suite. | Not run end-to-end in browser. |
| D. Provider/application interruption | Pending semantic reviews are durably recoverable after restart; bounded recovery tests run. Correction-generation interruption lacks a durable job record. | No live provider interruption. |
| E. Eligible reviewer failover | Synthetic dynamic assignment/failover tests exercise authorized subscription providers and exclude metered providers. | Not run with a real provider. |
| F. Governance and project isolation | Identity, owner, transactional eligibility, denial, and audit tests run; full cross-project/action matrix is not independently signed off. | Synthetic provider dashboard and disabled-spending state only. |

False-positive/negative rates, requirement coverage quality, review completion
rate, corrective iteration count, authority enforcement across every endpoint,
human intervention, and provider expenditure were not comprehensively
measured.

## 12. Automated and live verification

### Automated / simulated

- `uv run pytest -v`: **527 passed** in 104.23 seconds.
- Focused governance/review batch: **81 passed** in 23.01 seconds.
- The test harness blocked loopback provider connections in 31 tests (35
  attempts). This is test containment, not proof of runtime provider isolation.
- `cd frontend && npm run build`: passed; large-chunk advisory noted above.
- `git diff --check`: passed.
- Targeted Ruff check reports **6 pre-existing F401 unused-import findings**
  in the changed lifecycle store/test modules. They were not auto-fixed as
  unrelated cleanup.

### Live

- No live model/provider call was made and no paid API request was observed.
  Incremental model/API expenditure: **$0**.
- Browser interactions used only a local backend and a disposable synthetic
  provider record. Historical provider trials in prior reports are not new
  evidence for this closure.
- No production/real-project identity enrollment, approval, publication,
  development authorization, or RadioForge operation was performed.

## 13. Remaining limitations

1. Correction calls have a per-execution bound but lack a durable
   cross-request idempotency key/attempt budget and resumable generation job.
2. No real authenticated subscription/local provider was available for a
   bounded live project-discovery/planning/review pass.
3. The workspace `/grillme` intake path uses a user-selected provider/model
   and is not recorded/routed through the dynamic assignment optimizer.
4. No independent QA owner has signed off the complete A–F matrix.
5. Provider execution runs with the local user's OS access; no enforced
   sandbox is available for projects that require stronger isolation.
6. Canonical reviewer model identity/family remains unknown; only reported
   provider/model provenance is available for PERSONAL_LOCAL IR-2.
7. Actual owner enrollment on the working instance remains a deployment
   action; enterprise identity proof is not a PERSONAL_LOCAL prerequisite.
8. Ruff findings and the frontend bundle-size advisory remain.

## 14. Classification of remaining work

| Class | Remaining item |
|---|---|
| Required for PERSONAL_LOCAL acceptance | Durable correction idempotency/attempt budgets and interrupted-generation recovery; independent QA of A–F; bounded live verification through an existing eligible subscription/local provider. |
| Required to claim every conversation route is dynamically optimized | Integrate the workspace `/grillme` chat with the dynamic assignment/provenance path, or clearly retain it as an explicitly user-selected provider/model workflow. Guided project discovery and planning already use dynamic assignment. |
| Required for higher-assurance projects | Enforced filesystem/network/credential isolation, verified canonical reviewer identity/family as policy requires, and stronger identity assurance. |
| Future enterprise capability | External SSO, mandatory multi-user administration, enterprise tenant controls, and universal containerization. |
| Genuine external dependency | The Project Owner independently installs/authenticates a supported provider CLI and explicitly trusts it for the project; a separate QA owner must be available to sign off A–F. |
| Optional enhancement | Split the frontend bundle below Vite's advisory threshold and extend browser automation to all governance states. |

## 15. Deployment-profile readiness assessment

| Profile | Readiness | Assessment |
|---|---|---|
| PERSONAL_LOCAL | **Partial — controlled use only** | AI-driven project discovery/planning, dynamic assignment, local provider trust, transactional review eligibility, provider reassignment, provenance, and explicit no-paid-default controls are implemented and covered by synthetic tests. Full operational acceptance still needs a bounded run with an existing eligible provider, durable correction idempotency/recovery, and independent QA. This status is not based on missing enterprise SSO or universal sandboxing. |
| HIGH_ASSURANCE | **Not ready** | Enforced provider isolation, verified canonical reviewer identity/family, stronger identity assurance, and independent end-to-end verification are not demonstrated. |
| FUTURE_ENTERPRISE | **Roadmap / not ready** | External SSO, mandatory multi-user administration, tenant controls, and enterprise-wide isolation/attestation are not delivered and are not prerequisites for PERSONAL_LOCAL. |

## 16. Next recommended action

Keep metered API consumption disabled and preserve explicit local-provider
trust. Complete durable correction request/recovery controls, obtain an
independently authenticated existing subscription/local provider for a
bounded live verification, and assign independent QA to run scenarios A–F.
Do not treat enterprise SSO or universal sandboxing as blockers for
PERSONAL_LOCAL; reassess HIGH_ASSURANCE separately after isolation and
canonical reviewer provenance are verified.
