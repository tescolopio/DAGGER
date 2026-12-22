# Architecture & State Diagrams

## 1. Existing Architecture Assessment
DAGGER's control plane is built on FastAPI (`src/dagger/server.py`), SQLite in WAL mode (`src/dagger/db.py`), Pydantic v2 `StrictModel`s (`src/dagger/schema.py`), `Orchestrator` (`src/dagger/agents/orchestrator.py`), `DynamicControlPlane` (`src/dagger/dynamic/control_plane.py`), and a React 19 + TypeScript + Vite frontend (`frontend/src/App.tsx`).

## 2. Updated Architecture Overview
The Project Lifecycle Management initiative extends DAGGER's existing control plane without introducing parallel databases, servers, or auth systems:
- **Schema & Security**: `src/dagger/project_schema.py` (strict Pydantic v2 models) + `src/dagger/project_security.py` (secret redaction, prompt/doc injection sanitization, graph/duplicate/MVP/title validators, contradiction detection, transparent readiness evaluation).
- **Persistence**: `src/dagger/project_db.py` (`ProjectLifecycleStore`, wired onto `DatabaseManager.projects` in `src/dagger/db.py`) with additive idempotent migration `project_lifecycle_v1`.
- **Engines**: `src/dagger/agents/project_discovery.py` (`ProjectDiscoveryEngine`) and `src/dagger/agents/project_planner.py` (`ProjectPlannerEngine`).
- **API & Enforcement**: `src/dagger/server_project.py` (FastAPI router mounted in `src/dagger/server.py`) + `is_task_development_authorized` enforcement in `server.py`, `cli.py`, and `Orchestrator.start`.
- **Frontend**: `frontend/src/types/project.ts`, `frontend/src/api/project.ts`, and 10 integrated views under `frontend/src/components/` wired into `App.tsx` via `view-mode-tabs`.

All 6 `AGENTS.md` invariants are preserved: subscription OAuth env isolation, atomic `bus/tmp` -> `bus/outbox` handoffs, bounded retries, SQLite WAL mode, `127.0.0.1` loopback binding, and least-privilege read-only auditors.

## 3. State & Governance Diagrams

### 3.1 Project Setup 12-State Lifecycle
```mermaid
stateDiagram-v2
    [*] --> Created
    Created --> Discovery
    Discovery --> AwaitingUserInput: "Awaiting User Input"
    AwaitingUserInput --> Discovery
    Discovery --> RequirementsReview: "Requirements Review"
    RequirementsReview --> ArchitectureReview: "Architecture Review"
    ArchitectureReview --> BacklogGeneration: "Backlog Generation"
    BacklogGeneration --> SprintPlanning: "Sprint Planning"
    SprintPlanning --> AwaitingProjectApproval: "Awaiting Project Approval"
    AwaitingProjectApproval --> Approved
    Approved --> Completed
    Discovery --> Paused
    Paused --> Discovery
    Created --> Cancelled
```

### 3.2 3-Gate Governance Flow
```mermaid
flowchart LR
    Draft["PlanVersion (draft)"] -->|Approve Plan| Approved["PlanVersion (approved, immutable=true)"]
    Approved -->|Publish Backlog| Published["PlanVersion (published, idempotent)"]
    Published -->|Authorize Development| Authorized["development_authorized=true"]
    Draft -->|Optional Combined| Authorized
```

### 3.3 Sprint 8-State Lifecycle
```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> Planned
    Planned --> Ready
    Ready --> Active
    Active --> Paused
    Paused --> Active
    Active --> Review
    Review --> Completed
    Draft --> Cancelled
```

### 3.4 Change Request Flow
```mermaid
flowchart LR
    CRDraft["CR (draft)"] -->|Assess Impact| CRAssessed["CR (assessed, Completed Work Preserved)"]
    CRAssessed -->|Approve| CRApproved["CR (approved)"]
    CRApproved -->|Apply Transactionally| CRApplied["CR (applied + new PlanVersion)"]
    CRAssessed -->|Defer| CRDeferred["CR (deferred)"]
```

## 4. Dynamic Control Plane & Authorization Integration
- **Capability-Based Selection**: `ProjectPlannerEngine` records `required_capabilities` and `recommended_role` on `WorkItem`s; `Orchestrator.start` resolves actual providers/models at execution time via `DynamicControlPlane`.
- **Non-Executable `ProjectSetup` Guard**: `is_task_development_authorized(task_id)` returns `(False, reason)` for any `work_item_type == "project_setup"` or any task with `development_authorized == False`. Enforced in `server.py`, `cli.py`, and `Orchestrator.start`.
- **Authoritative Leases & Honest Usage**: Plan approval/publish/authorize gates check `authoritative_leases` fence tokens, and resource/sprint estimates use `DataConfidence` (`verified | estimated | unknown | unavailable`).
