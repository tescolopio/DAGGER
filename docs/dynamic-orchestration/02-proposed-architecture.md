# Proposed Architecture: Provider-Agnostic Dynamic Orchestration (`src/dagger/dynamic/`)

This document defines the target architecture for DAGGER's provider-agnostic dynamic orchestration system under `src/dagger/dynamic/`, designed to extend the existing control plane while preserving all six Core Architectural Invariants.

## 1. Standardized Provider Discovery (`src/dagger/dynamic/provider_discovery.py`)

- **Supported Providers**: OpenAI / Codex CLI, Anthropic / Claude Code CLI, Google Gemini CLI, GitHub Copilot CLI, Ollama, LM Studio, OpenRouter, local inference servers, and custom OpenAI-compatible endpoints.
- **Confidence Semantics**: Every discovered provider/model reports explicit confidence levels:
  - `verified`: Directly confirmed via live CLI auth check, API probe, or model list endpoint.
  - `estimated`: Inferred from local configuration, environment, or known catalog defaults.
  - `unknown`: Unreachable or unverified; excluded from critical-role assignment unless explicitly overridden.
- **Subscription-First & No-Silent-Paid-Switch Policy**:
  - Prioritize `flat_subscription` and `local_free` tiers over `metered_api`.
  - Never silently fail over from a subscription/free tier to a `metered_api` provider without explicit user/project authorization.

## 2. Persistent 19-Capability Model Registry (`src/dagger/dynamic/capability_registry.py`)

- **Composite Key**: `(provider_id, model_id, model_version, execution_config)`.
- **19-Capability Schema**: Tracks coding, reasoning, planning, architecture, review, security_audit, testing, documentation, tool_use, multi_file_edit, long_context, speed, cost_efficiency, instruction_following, json_structured_output, vision_multimodal, bash_execution, git_operations, and research_synthesis.
- **Refinement Lifecycle**:
  1. Seeded with documented defaults.
  2. Refined by benchmark baselines.
  3. Continuously updated from independently validated execution outcomes (e.g., `DOD_PASSED` / `DOD_FAILED`).
- **Backward Compatibility**: Extends `endpoint_capabilities` (`db.py:58-63`) with default values so existing `EndpointCapability` consumers continue to function.

## 3. Dynamic Role Assignment Engine (`src/dagger/dynamic/assignment_engine.py`)

- **Supported Roles (12+ + Aliases & Custom)**:
  - Core & specialized: `orchestrator`, `project_manager`, `lead_architect`, `technical_lead`, `developer`, `researcher`, `reviewer`, `quality_assurance`, `security_reviewer`, `documentation_specialist`, `visual_operator`.
  - Legacy aliases: `planner`, `worker`, `auditor`, `intake`, `backlog`.
  - Custom roles defined per project/workflow.
- **Multi-factor Scoring & Constraints**:
  - Evaluates capability match, current availability, quota/allowance headroom, rate-limit status, cost tier, latency, historical validated success rate, context window fit, tool-use reliability, concurrency load, subscription-first policy, and failover resilience.
  - Honors explicit user overrides, role preferences, provider/model exclusions, and critical-role reservations.

## 4. Centralized Resource Manager (`src/dagger/dynamic/resource_manager.py`)

- **Shared Allowance Pools**: Tracks concurrent slots, token budgets, and rate-limit windows across providers, wrapping `BaseProvider.semaphore` and `usage_events`.
- **Critical-Role Reservations**: Reserves capacity for `orchestrator`, `project_manager`, and `quality_assurance` / `security_reviewer` so worker bursts cannot starve control-plane roles.
- **Forecasting & Waste Prevention**:
  - Tracks burn rate, reset windows, and spending limits.
  - Emits exhaustion warnings before hard rate limits hit.
  - Prevents waste by halting/downshifting redundant retries and honoring `no-silent-paid-switch`.

## 5. Automatic Failover & Single-Authoritative Leasing (`src/dagger/dynamic/failover.py`)

- **Execution Checkpoints**: Integrates with LangGraph `AsyncSqliteSaver` (`server.py:367`) and `Orchestrator._validate_checkpoint` (`orchestrator.py:1280-1305`).
- **Single-Authoritative Leasing**: Uses SQLite/file-backed leases with monotonic **fencing tokens** for `orchestrator` and `project_manager` reassignments to prevent split-brain execution.
- **Bounded Failover Loops**: Enforces strict retry/hop bounds (`max_remediations`, `max_hops`) and duplicate-failure fail-fast escalation.

## 6. Performance Analytics (`src/dagger/dynamic/analytics.py`)

- Aggregates `usage_events` and `graph_events` (`DOD_PASSED`, `DOD_FAILED`, `FALLBACK`).
- **Validated Outcomes First**: Prioritizes independently verified outcomes (DoD audit pass, test suite pass, security scan pass) over self-reported agent success when updating capability scores.

## 7. Security & Governance (`src/dagger/dynamic/governance.py`)

Preserves all **six DAGGER Core Architectural Invariants**:
1. **Subscription OAuth env isolation**: Never mix subscription CLI OAuth credentials with metered API keys.
2. **Atomic filesystem handoffs**: Stage bus writes to `bus/tmp` and promote to `bus/outbox` via `os.replace`.
3. **Loop/hop bounds**: Bounded retries, hop counters, and duplicate-failure fail-fast escalation.
4. **SQLite WAL mode**: `PRAGMA journal_mode=WAL` on all SQLite connections.
5. **Loopback-only server defaults**: Bind HTTP/API servers to `127.0.0.1` by default.
6. **Least-privilege read-only auditors**: Auditors restricted to `allowed_tools: [read, search]` with PM-authorized artifact materialization.

Additional governance controls:
- **Credential Redaction**: Scrub secrets/tokens from logs, telemetry, and API responses.
- **Project Provider Restrictions**: Allow projects to whitelist/blacklist providers and models.
- **Explicit Paid-Consumption Authorization**: Require explicit approval before switching to or consuming `metered_api` quota.
- **Immutable Audit Logging**: Append-only SQLite audit log table for all assignment, failover, leasing, and paid-consumption decisions.

## 8. REST API (`/api/dynamic/*`) & Phase 9 Frontend Integration

- **Backend Endpoints (`src/dagger/server.py`)**:
  - `GET /api/dynamic/providers` (discovery + confidence + reset countdowns)
  - `GET /api/dynamic/capabilities` (19-capability matrix)
  - `POST /api/dynamic/assign` & `GET /api/dynamic/assignments` (role assignment + rationale)
  - `GET /api/dynamic/resources` (pools, reservations, burn-rate forecasts)
  - `GET /api/dynamic/analytics` (validated outcome metrics & failover history)
  - `GET /api/dynamic/audit` (immutable governance audit log)
- **Frontend UI & Kanban Integration (`frontend/src/`)**:
  - Add `Resources` / `Telemetry` / `Scheduling` views in `App.tsx`.
  - Extend `ContainerRegistry.tsx` with reset countdowns and capability matrix.
  - Extend `KanbanBoard.tsx` cards and `TaskDetailModal.tsx` with assigned provider/model badges, failover indicators, and inline reassignment controls.
