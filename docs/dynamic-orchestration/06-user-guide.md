# Operator User Guide: Dynamic Orchestration Dashboard & API

This guide covers the Phase 9 Dynamic Orchestration Dashboard (`frontend/src/components/DynamicOrchestrationDashboard.tsx`), Kanban Board integration (`KanbanBoard.tsx`, `TaskDetailModal.tsx`), and the `/api/dynamic/*` REST API (`src/dagger/server.py`, `frontend/src/api.ts`).

## 1. Phase 9 Orchestration Dashboard

The Dynamic Orchestration Dashboard provides seven integrated operator views:

1. **Provider Availability**: Displays discovered providers, authentication status, and model availability. Quota, allowance, workload, and reset details are shown only when the provider reports them; unavailable information remains `unknown`. Includes a **Discover Providers** trigger (`POST /api/dynamic/providers/discover`).
2. **19-Capability Matrix**: Displays `ModelCapabilityProfile` scores across all 19 `CAPABILITY_DIMENSIONS` keyed by `(provider_id, model_id, model_version, execution_config)`, with inline profile inspection/updates (`PATCH /api/dynamic/capabilities/{profileKey}`).
3. **Resource Consumption & Forecasts**: Visualizes `AllowancePool` utilization, `ResourceReservation` allocations for critical roles, `ConsumptionForecast` burn rates, `ResourceExhaustionWarning` alerts, and `SpendingLimitConfig` controls (`PUT /api/dynamic/resources/limits`).
4. **Assignment Explanations & Leases**: Shows assignment role and responsibility, access provider, model identifier, reported underlying model developer and confidence/source, model version, execution configuration, and applicable resource-pool ID/confidence. Unknown identity or configuration is shown as unreported, not inferred from the access provider. Decision factors include task/model suitability, availability and pool headroom, historical reliability, scheduling strategy, and user preferences; active `AuthoritativeLease` records and `fence_token` values are also shown.
5. **Strategy & Paid-API Controls**: Allows operators to configure `SchedulingStrategy` (`subscription_first`, `local_first`, `quality_first`, `balanced`, `cost_minimization`, `latency_first`), role preferences for providers/models/model developers, and `RolePolicy` capability requirements (`PUT /api/dynamic/policies/role/{role}`). Assignment requests can also specify task-specific required and preferred capabilities. Paid API use remains a separate explicit opt-in (`PUT /api/dynamic/policies/project/{projectId}`).
6. **Performance Comparisons**: Surfaces `PerformanceSummary` metrics from `PerformanceAnalytics` (`src/dagger/dynamic/analytics.py`), prioritizing independently validated outcomes (`DOD_PASSED` / `DOD_FAILED`) over self-reported success.
7. **Failover History**: Lists `FailoverEvent` records with `FailoverReason`, source/target models, and checkpoint recovery status (`GET /api/dynamic/failovers`).

## 2. Kanban Board Integration

- **Provider & Model Badges**: `KanbanBoard.tsx` task cards display the assigned access provider and model identifier. `TaskDetailModal.tsx` exposes the full persisted assignment provenance, including responsibility, developer identity confidence, version/configuration confidence, and resource pool.
- **Failover Warnings**: Cards that experienced a failover display a warning badge indicating the fallback transition.
- **Inline Manual Reassignment & Inspection**: Operators can trigger manual reassignment (`POST /api/dynamic/assignments/reassign`) directly from the board or inspect full assignment rationale, logs, and checkpoints inside `TaskDetailModal.tsx`.

## 3. `/api/dynamic/*` REST API Reference

| Method & Path | Purpose |
|---|---|
| `GET /api/dynamic/providers` | List persisted `ProviderDescriptor`s and `last_discovered_at` |
| `POST /api/dynamic/providers/discover` | Run live provider discovery and persist results |
| `GET /api/dynamic/capabilities` | List all 19 `dimensions` and `ModelCapabilityProfile`s |
| `PATCH /api/dynamic/capabilities/{profileKey}` | Update a capability profile |
| `GET /api/dynamic/resources?project_id=...` | Fetch `ResourceOverview` (pools, reservations, forecasts, warnings) |
| `PUT /api/dynamic/resources/limits` | Update `SpendingLimitConfig` |
| `GET /api/dynamic/assignments?project_id=...&limit=...` | List recent `AssignmentDecision`s |
| `POST /api/dynamic/assignments/evaluate` | Evaluate and persist an `AssignmentDecision` |
| `POST /api/dynamic/assignments/reassign` | Manually reassign a task/role (returns `decision` + `failover`) |
| `GET /api/dynamic/policies?project_id=...` | Fetch `RolePolicy` and `ProjectProviderPolicy` |
| `PUT /api/dynamic/policies/role/{role}` | Update a `RolePolicy` |
| `PUT /api/dynamic/policies/project/{projectId}` | Update a `ProjectProviderPolicy` |
| `GET /api/dynamic/analytics` | Fetch `PerformanceSummary` metrics |
| `GET /api/dynamic/failovers` | List `FailoverEvent`s and `AuthoritativeLease`s |
| `GET /api/dynamic/audit?project_id=...&limit=...` | List immutable `GovernanceAuditEvent`s |

`AssignmentRequest` accepts `responsibility`, `required_capabilities`, and
`preferred_capabilities`. Its persisted `AssignmentDecision` records the role,
responsibility, provider/model identity, confidence-tagged model developer,
version and execution configuration, and selected resource pool. Provider
identity fields default to `unknown` unless discovery explicitly supplies
them; `default` version/configuration values are placeholders when their
confidence is `unknown`.
