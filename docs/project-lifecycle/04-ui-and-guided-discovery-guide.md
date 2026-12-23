# UI & Guided Discovery Guide

## 1. Navigation & Integrated Views

DAGGER preserves its 6-item top-level sidebar (`Intake`, `Task board`, `Live graph`, `Overview`, `Registry`, `Orchestration`) while surfacing all 10 Project Lifecycle Management views via `view-mode-tabs` sub-navigation in `frontend/src/App.tsx`:

1. **Project Overview** (`frontend/src/components/ProjectOverview.tsx`):
   - Displays project lifecycle status, development authorization badge, discovery readiness score, MVP requirements coverage, pending user decisions count, active sprint summary, completed vs. blocked work counts, upcoming milestones, resource availability, and tracked risks.
2. **Guided Discovery** (`frontend/src/components/GuidedDiscoveryPanel.tsx`):
   - Accessible from `Overview -> Discovery` or `Intake -> Guided Discovery` (alongside the existing `Intake Chat` in `frontend/src/components/IntakeWorkspace.tsx`).
3. **Requirements & Knowledge Model** (`frontend/src/components/KnowledgeModelView.tsx`):
   - Filterable `KnowledgeItem`s (`REQ`, `NFR`, `DEC`, `RISK`, `ASM`, `ADR`, `constraint`) with stable `ref_code` badges, provenance badges (`user_explicit`, `user_approved_recommendation`, `ai_recommendation`, `working_assumption`, `technical_constraint`, `deferred`, `rejected`), contradiction alerts, traceability links, and inline CRUD.
4. **Project Plan Review & Approval** (`frontend/src/components/PlanReviewView.tsx`):
   - Immutable `PlanVersion` selector (`draft | approved | published | superseded`), full `ProjectPlanSnapshot` preview (objectives, MVP/out-of-scope, tech stack, Mermaid diagrams, architecture tradeoffs), draft editing, expenditure approval checkbox, export, and separate governance gates (**Approve Project Plan**, **Publish Backlog**, **Authorize Development Execution**, plus optional **Approve, Publish & Authorize**).
5. **Backlog Hierarchy** (`frontend/src/components/BacklogHierarchyView.tsx`):
   - Expandable `Release -> Epic -> User Story -> Task -> Subtask` tree with work item type badges, filters, inline creation, and status updates.
6. **Sprint Roadmap & Timeline** (`frontend/src/components/SprintRoadmapView.tsx`):
   - Sprint 0 and delivery sprints with status pills, reorder, split, merge draft sprints, move items, and lifecycle transitions.
7. **Enhanced Kanban** (`frontend/src/components/KanbanBoard.tsx` & `frontend/src/components/TaskDetailModal.tsx`):
   - Toggle between **Execution** (7-column: `Backlog`, `Planning`, `Running`, `DoD Audit`, `Review`, `Done`, `Failed`) and **Lifecycle** (9-column: `Discovery`, `Awaiting User`, `Backlog`, `Refinement`, `Ready`, `In Progress`, `Blocked`, `Review`, `Done`).
   - **Project Setup** cards (`work_item_type === 'project_setup'`) show `Open Discovery` and never expose `Approve & Run`. Tasks with `development_authorized === false` show `Awaiting Plan Auth` linking to Plan Review.
   - Filter bar for project, sprint, epic, and work item type.
8. **Centralized User Decisions Inbox** (`frontend/src/components/DecisionsInbox.tsx`):
   - Cross-project or per-project inbox for pending `UserDecisionItem`s with Answer, Accept Recommendation, Delegate, Defer, Request Explanation, and Reopen actions.
9. **Change Requests** (`frontend/src/components/ChangeRequestsView.tsx`):
   - Create, assess impact, approve, apply transactionally, or defer post-approval scope changes.
10. **Project Activity & Audit History** (`frontend/src/components/ProjectActivityView.tsx`):
    - Chronological, filterable audit trail with secret-redaction indicators and expandable JSON details.

## 2. Project Creation & Setup Modes

Clicking `+ New Project` in `frontend/src/components/WorkspaceSwitcher.tsx` or `App.tsx` opens `frontend/src/components/ProjectSetupModal.tsx` with 5 setup modes:
- **Guided Project Discovery (Recommended)**: Creates a `ProjectSetup` card (e.g., `RF-001`) and starts adaptive discovery.
- **Import Existing Project**: Inspects a local repository read-only.
- **Import Requirements Document**: Parses pasted or uploaded `.md`/`.txt`/`.json`/`.yaml` specs as untrusted project data.
- **Quick Project Setup**: Fast-tracks from a concise summary.
- **Manual Planning**: Starts with an empty project for direct authoring.

## 3. Guided Discovery Workflow

### Current implementation boundary

`AI_DRIVEN` discovery and planning use a dynamically assigned provider and model.
Responses are validated before persistence, and provider, model, assignment,
attempts, and generation method are recorded. Invalid responses fail closed;
they do not silently fall back to templates. `ASSISTED_TEMPLATE` is explicitly
deterministic, while `MANUAL` does not generate discovery or plans. Live
reliability and governance acceptance remain incomplete; see the
[operational readiness assessment](07-operational-readiness.md).

Planning checks that approved MVP requirement links point to active
same-project work items. This is **referenced coverage**, not proof that the
work meaningfully addresses a requirement or has been implemented or tested.
On missing coverage, the bounded correction prompt identifies approved
requirements. For missing coverage, a bounded correction can add work items
to the in-memory candidate without replacing its existing work. Independent
semantic review and durable recovery of failed candidates are not yet
available.

- **Discovery turns**: AI-driven turns use project context to generate
  questions; assisted-template turns use the fixed discovery catalog. Supported
  input types include `free_text`, `single_select`, `multi_select`, `yes_no`,
  `numeric`, `ranked`, and `file_attachment`.
- **Discuss discovery with AI**: In `AI_DRIVEN` mode, enter a message and
  select **Ask AI about discovery**, or leave it blank to request follow-up
  questions. The authorized provider receives discovery context, including
  unresolved questions and findings, and the conversation is saved with the
  turn. Review the response and explicitly edit an earlier answer or review a
  finding to record a decision; conversation alone does not clear blockers,
  approve requirements, or authorize development.
- **Dispositions**: Every question supports direct answering or quick dispositions: *Use recommendation*, *Decide from my infrastructure*, *Defer to later release*, *I don't know* (recorded as `working_assumption`, never promoted to `user_explicit`), *Explain options*, and *Edit answer*.
- **Edit Invalidation**: Editing a previously answered question surfaces `DiscoveryInvalidation` alerts for any affected knowledge items, plans, or work items.
- **Readiness Transparency**: `ReadinessAssessment` displays the numeric score, `score_formula_explanation`, counts (`blocking`, `important`, `optional`, `deferred`), unresolved blockers, and an **Approve Documented Assumptions** action.
- **Unresolved answers and findings**: A saved answer marked `unknown`,
  `delegated`, `deferred`, or `revisited` is not a resolved blocking answer.
  The discovery view identifies blocking questions; edit their answers to
  resolve them. In **Requirements**, inspect the referenced contradiction
  findings. If a finding is invalid, dismiss it with a reason; this retains
  the finding and its reason, removes its blockers, and allows it to be
  restored. Do not dismiss a genuine conflict without resolving it.

*API & Types*: `frontend/src/api/project.ts`, `frontend/src/types/project.ts`.
