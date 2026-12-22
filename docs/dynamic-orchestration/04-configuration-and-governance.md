# Configuration and Governance Reference

This document details the configuration options, scheduling strategies, role and project policies, resource limits, and security/governance controls for DAGGER's dynamic orchestration system (`src/dagger/dynamic/`).

## 1. Scheduling Strategies

`DynamicAssignmentEngine` (`src/dagger/dynamic/assignment_engine.py`) evaluates candidate `(provider_id, model_id, model_version, execution_config)` profiles using `SchedulingStrategy` (`src/dagger/dynamic/models.py`):

- `subscription_first` (default): Prioritizes `flat_subscription` and `local_free` providers before considering `metered_api` providers.
- `local_first`: Prioritizes local inference (`OllamaAdapter`, `LMStudioAdapter`, `LocalInferenceAdapter`) with zero API cost.
- `quality_first`: Maximizes weighted capability match across the 19 `CAPABILITY_DIMENSIONS` and independently validated historical reliability.
- `balanced`: Balances capability quality, remaining quota/allowance headroom, latency, and cost tier.
- `cost_minimization`: Minimizes estimated execution cost, preferring free/subscription tiers and lower-cost models.
- `latency_first`: Prioritizes speed and low-latency models with available concurrency slots.

## 2. Role Policies & Custom Roles

`RolePolicy` (`src/dagger/dynamic/models.py`) configures per-role assignment behavior across all 12 `STANDARD_ROLES` (`orchestrator`, `project_manager`, `lead_architect`, `technical_lead`, `developer`, `researcher`, `reviewer`, `quality_assurance`, `security_reviewer`, `documentation_specialist`, `visual_operator`, plus `LEGACY_ROLE_ALIASES` such as `planner`, `worker`, `auditor`, `intake`, `backlog`) and custom roles:

- **Preferences**: Preferred `provider_id` / `model_id` pairs that receive scoring bonuses.
- **Exclusions**: Explicit provider or model exclusions for a role.
- **Reservations**: Critical-role capacity reservations managed by `ResourceManager` (`src/dagger/dynamic/resource_manager.py`) so worker bursts cannot starve `orchestrator`, `project_manager`, `quality_assurance`, or `security_reviewer`.
- **Manual Overrides**: Explicit pinning of a role or task to a specific provider/model, persisted via `PUT /api/dynamic/policies/role/{role}`.

## 3. Project Provider Policies & Paid-API Authorization

`ProjectProviderPolicy` (`src/dagger/dynamic/models.py`) and `GovernanceGuard` (`src/dagger/dynamic/governance.py`) enforce project-level boundaries:

- **Allowlist / Denylist**: Restrict which providers/models a project may use (`is_provider_authorized`).
- **Data Classification Boundaries**: Prevent sensitive or restricted workloads from routing to unauthorized external or metered endpoints.
- **Explicit Paid-API Consumption Authorization**: `metered_api` providers (such as `OpenRouterAdapter` or metered API fallbacks) require explicit opt-in (`authorize_paid_consumption`, `is_paid_consumption_allowed`). DAGGER will never silently fail over from a subscription/local provider to a paid API.

## 4. Spending Limits & Critical-Role Capacity Reserve

`SpendingLimitConfig` (`src/dagger/dynamic/models.py`) and `ResourceManager` (`src/dagger/dynamic/resource_manager.py`):

- Configure per-project/per-provider spending caps, token budgets, and exhaustion warning thresholds.
- Track `AllowancePool` and `ResourceReservation` records, computing `ConsumptionForecast` and emitting `ResourceExhaustionWarning` before hard limits are reached.
- Configurable via `PUT /api/dynamic/resources/limits`.

## 5. SQLite WAL Migrations & Persistence

`DatabaseManager._run_dynamic_migrations` (`src/dagger/db.py`) runs idempotently during `initialize()` while preserving `PRAGMA journal_mode=WAL` and `PRAGMA foreign_keys=ON`. It creates 14 dynamic tables:
`schema_migrations`, `dynamic_providers`, `model_capability_profiles`, `dynamic_role_policies`, `allowance_pools`, `resource_reservations`, `spending_limits`, `execution_checkpoints`, `authoritative_leases`, `failover_events`, `assignment_decisions`, `performance_outcomes`, `project_provider_policies`, and `governance_audit_log`.

## 6. Credential Redaction & Audit Log Governance

- **Credential Redaction**: `redact_secrets(value)` (`src/dagger/dynamic/governance.py:44`) scrubs API keys, bearer tokens, and OAuth secrets from logs, telemetry, and API responses.
- **Immutable Audit Log**: `GovernanceGuard.record_audit_event` and `list_audit_events` persist append-only `GovernanceAuditEvent` records to `governance_audit_log`, exposed via `GET /api/dynamic/audit`.
