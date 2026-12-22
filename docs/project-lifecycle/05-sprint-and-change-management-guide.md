# Sprint & Change Management Guide

## 1. Sprint Lifecycle & Roadmap Management

Sprint management is implemented in `frontend/src/components/SprintRoadmapView.tsx` and backed by `api.projects.*` in `frontend/src/api/project.ts`.

### 1.1 Sprint 0 & Scheduling Strategies
- **Sprint 0** (`sequence_number === 0`): Reserved for project initialization, architecture decisions, environment setup, and foundational research before delivery sprints begin.
- **Scheduling Strategies** (`SchedulingStrategy` in `frontend/src/types/project.ts`):
  - `milestone_based` (Default)
  - `time_based`
  - `resource_capacity_based`
  - `continuous_delivery`
  - `manual_progression`

### 1.2 Sprint States & Operations
Sprints progress through `Draft | Planned | Ready | Active | Paused | Review | Completed | Cancelled`:
- **Create & Edit**: Create new sprints with a name and optional goal (`createSprint`), or update sprint details (`updateSprint`).
- **Reorder**: Move sprints earlier or later in sequence (`reorderSprints`).
- **Move Work Items**: Reassign any `WorkItem` between sprints or back to `Unassigned` (`moveWorkItemSprint`).
- **Split & Merge**: Split a sprint with 2+ items into two sprints (`splitSprint`), or merge `Draft` sprints (`mergeSprints`).
- **Progression Gates**: Approve (`approve`), Start (`start`), Pause (`pause`), and Complete (`complete`) sprints via `transitionSprint`. Approved sprint commitments and completion criteria are enforced by the backend before advancing.
- **Honest Usage Basis**: Each sprint displays its `usage_basis` (`verified | estimated | unavailable`) without fabricating zero usage.

## 2. Change Management & Scope Governance

Change Requests are managed in `frontend/src/components/ChangeRequestsView.tsx` for post-approval scope, requirement, or constraint changes.

### 2.1 Change Request Workflow
1. **Create**: Submit a Change Request (`createChangeRequest`) with title and description.
2. **Assess Impact**: Run `assessChangeRequest` to compute `ChangeRequestImpact`:
   - `affected_requirements`
   - `affected_work_items`
   - `affected_sprints`
   - `risk_summary`
   - **Completed Work Preserved**: Completed (`Done`) work items are explicitly preserved and never discarded or reset.
3. **Approve or Defer**:
   - **Approve** (`approveChangeRequest`) to ready the CR for application.
   - **Defer** (`deferChangeRequest`) to postpone the change to a future release.
4. **Apply Transactionally**:
   - **Apply Transactionally** (`applyChangeRequest`) atomically updates the backlog and creates a new immutable `PlanVersion` while preserving all prior plan versions and all completed work.

### Sprint completion checks

Use the transition endpoint for lifecycle changes. Creating or editing sprint metadata cannot set approval, status or completion fields. Approved active or review sprints may close only when assigned work is resolved. A linked Kanban card must be Done. Unlinked work must be Done or Cancelled. Release, epic, user story and project setup records are excluded from this task-level check. A missing member or conflicting assignment requires reconciliation. Closed sprints cannot restart through the transition endpoint.

Work-item moves, sprint splits and draft-sprint merges update both `WorkItem.sprint_id` and `SprintRecord.work_item_ids` transactionally. Reordering requires every project sprint exactly once and is rejected after any sprint is approved or leaves Draft. Approved or active sprint metadata and membership are immutable outside an explicit change workflow.
