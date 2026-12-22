# Implementation Roadmap & Workstream Ownership Matrix

This document defines the Phase 2+ implementation roadmap, workstream ownership, milestone dependencies, acceptance criteria, and verification gates for DAGGER's dynamic orchestration system.

## 1. Workstream Ownership Matrix

| # | Workstream | Accountable Owner | Primary Scope |
|---|---|---|---|
| 1 | Architecture & System Discovery | `docs-architect` / `lead_architect` | Baseline assessment, target architecture, API contracts, roadmap |
| 2 | Provider Integration | `backend-discovery` / `developer` | `provider_discovery.py`, confidence semantics, subscription-first policy |
| 3 | Resource & Quota Management | `developer` | `resource_manager.py`, allowance pools, reservations, forecasting |
| 4 | Model Capability Assessment | `developer` / `researcher` | `capability_registry.py`, 19-capability schema, benchmark & outcome refinement |
| 5 | Dynamic Assignment & Scheduling | `developer` / `technical_lead` | `assignment_engine.py`, 12+ roles, multi-factor scoring, overrides/exclusions |
| 6 | Context Management & Failover | `developer` | `failover.py`, `AsyncSqliteSaver` checkpoints, fencing-token leasing |
| 7 | Performance Analytics | `developer` | `analytics.py`, validated-outcome aggregation (`DOD_PASSED`/`DOD_FAILED`) |
| 8 | Dashboard & UX | `frontend-discovery` / `frontend-builder` | Phase 9 UI (`Resources`, capability matrix, forecasts, Kanban badges) |
| 9 | Security & Permissions | `security_reviewer` | `governance.py`, 6 Core Invariants, redaction, paid-consumption gates, audit log |
| 10 | Testing & QA | `qa-verifier` | Unit/integration tests (`uv run --no-sync python -m pytest -v`), `npm run build` |
| 11 | Documentation | `docs-architect` | `docs/dynamic-orchestration/*`, API & operator guides |

## 2. Milestone Dependencies

1. **Phase 1 (Complete)**: Existing system discovery (`#5`, `#6`) and baseline verification (`#8`: 262 pytest passing, `npm run build` passing).
2. **Phase 2 (Current)**: Foundation architecture docs (`01-existing-architecture-assessment.md`, `02-proposed-architecture.md`, `03-implementation-roadmap.md`).
3. **Phase 3**: Core data & discovery (`provider_discovery.py`, `capability_registry.py`, SQLite WAL schema migrations).
4. **Phase 4**: Resource & assignment (`resource_manager.py`, `assignment_engine.py`).
5. **Phase 5**: Failover, analytics & governance (`failover.py`, `analytics.py`, `governance.py`).
6. **Phase 6**: Control-plane integration (`Orchestrator`, `server.py` `/api/dynamic/*` endpoints).
7. **Phase 7**: Phase 9 Frontend UI & Kanban integration (`App.tsx`, `KanbanBoard.tsx`, `ContainerRegistry.tsx`).
8. **Phase 8**: Full QA, security invariant audit, and documentation finalization.

## 3. Acceptance Criteria & Verification Gates

- **All 6 Core Architectural Invariants** must pass `dagger-invariant-guard` review at every phase.
- **Backend Verification**: `uv run --no-sync python -m pytest -v` (all existing 262+ tests plus new unit/integration tests for `src/dagger/dynamic/`).
- **Frontend Verification**: `cd frontend && npm run build` (`tsc -b && vite build` exits 0 with zero TypeScript errors).
- **Governance Gate**: Zero silent `metered_api` failovers, zero leaked credentials in logs/API, and immutable audit entries verified for all assignment/failover events.
