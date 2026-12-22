# Existing Architecture Assessment

This document captures the Phase 1 baseline assessment of the DAGGER control plane, provider integrations, orchestration, persistence, and frontend UI, grounded in the codebase state at `main` (`2ac0455`).

## 1. Core Architecture & Persistence (SQLite/WAL)

- **CLI & Server Entrypoints**:
  - `src/dagger/cli.py`: Typer CLI entrypoint (`dagger`).
  - `src/dagger/server.py`: FastAPI application (`create_app`, `create_standalone_app`) with `127.0.0.1` loopback defaults, loopback-only WebSocket origin validation (`_trusted_websocket_origin`), and `AsyncSqliteSaver` checkpointer (`server.py:367`).
- **Database Layer (`src/dagger/db.py`)**:
  - `DatabaseManager` enforces `PRAGMA journal_mode=WAL` (`db.py:50`) and `PRAGMA foreign_keys=ON` (`db.py:51`).
  - Core tables (`db.py:54-141`): `agent_containers`, `endpoint_capabilities`, `role_assignments`, `provider_models`, `kanban_tasks`, `graph_events`, `usage_events`, `card_logs`, `intake_threads`, `intake_messages`.
- **Execution Graph & Bus**:
  - `src/dagger/graph.py`: `build_graph`, `DaggerState`, and `InMemorySaver` fallback (`graph.py:171`).
  - `src/dagger/bus.py`: `EventBus` and `FileBus` / `MessageBus`.

## 2. Provider Integrations & Failover

- **Schema (`src/dagger/schema.py:9`)**:
  - `ProviderType = Literal["claude", "codex", "gemini", "copilot", "agy", "api"]`
  - `CostTier = Literal["flat_subscription", "local_free", "metered_api"]`
- **Runners**:
  - `src/dagger/providers/base.py`: `BaseProvider`, `ProviderRateLimitError`, and per-provider `semaphore` (`providers/base.py:80-99`).
  - `src/dagger/providers/cli_runners.py`: `_CliRunner`, `ClaudeCliRunner`, `CodexCliRunner`, `GeminiCliRunner`, `CopilotCliRunner`, `AgyCliRunner`.
  - `src/dagger/providers/api_runner.py`: `OpenAICompatibleApiRunner`.
- **Discovery (`src/dagger/providers/discovery.py`)**:
  - `discover_provider_models` (`discovery.py:1366`) delegates to `_discover_agy`, `_discover_gemini`, `_discover_copilot`, `_discover_subscription_cli`, `_discover_groq`, `_discover_custom_api`, `_discover_local`, and `_discover_tavily`.
- **Failover & Downshift**:
  - `Orchestrator` (`src/dagger/agents/orchestrator.py:735-790, 944-990`) iterates `fallback_providers` and `write_candidates`, skipping `_rate_limited_providers`.
  - `server.py:1166` exposes `POST /api/containers/{container_id}/downshift` -> `generator.downshift_container`.

## 3. CLI Auth & OAuth Isolation

- `src/dagger/providers/cli_runners.py:32-36, 136-141, 268-373, 631-636`: `_CliRunner` strips metered API keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GITHUB_TOKEN`, `GH_TOKEN`, `COPILOT_GITHUB_TOKEN`) from subprocess `env` unless `container.use_token_auth` is `True` for `copilot`.
- `src/dagger/providers/discovery.py`: `_sanitized_cli_env` (`discovery.py:244`), `has_gemini_subscription_auth` (`discovery.py:300`), and `has_copilot_local_auth` (`discovery.py:335`).

## 4. Agent Creation, Roles & Assignment

- `src/dagger/db.py:22`: `ROLES = ("planner", "worker", "auditor", "intake", "backlog")`.
- Containers are seeded from `containers/seed_containers.yaml` (`db.py:23, 162-176`) and `containers/*.v*.yaml`.
- `role_assignments` table (`db.py:64-68`) maps each role to `(provider_id, model_id)`, initialized to `('codex', DEFAULT_CODEX_MODEL)` (`db.py:143-148`).
- `src/dagger/agents/generator.py` handles container generation/routing; `intake_agent.py` and `backlog_agent.py` handle intake and backlog readiness.

## 5. Orchestration, PM & MilestoneTask / DoD

- `src/dagger/agents/project_manager.py`: PM planning, `MilestoneTask` decomposition, and `QuestionTriageDecision`.
- `src/dagger/schema.py:107-135`: `DefinitionOfDone` (`acceptance_criteria`, `expected_artifacts`, `verification_commands`) and `MilestoneTask` (`milestone_id`, `required_skills`, `dod`, `allowed_write_paths`, `assigned_container_id`, `status`).
- `src/dagger/agents/orchestrator.py`: Executes `build_graph()` (`initialize_node`, `pm_plan_node`, `container_worker_node`, `dod_audit_node`, `final_audit_node`, `human_review_gate`, `finalize`) with `max_remediations=2` and `max_hops` bounds. Auditor outputs are materialized via `_materialize_read_only_output`.

## 6. Task Queues, Atomic Bus Handoffs & Kanban

- **Atomic Bus Handoffs**:
  - `FileBus.write` (`src/dagger/bus.py:205-218`) writes to `.handoff-<uuid>`, `fsync`s, and `os.replace`s.
  - `Orchestrator` (`orchestrator.py:58, 578, 800, 919`) stages writes in `bus/tmp` -> `bus/outbox` via `os.replace` and `inbox` -> `archive` via `os.replace`.
- **Kanban Board**:
  - `KanbanStatus = Literal["Backlog", "Planning", "Running", "DoD Audit", "Review", "Done", "Failed"]` (`schema.py:29`), persisted in `kanban_tasks` (`db.py:75-79`).
  - Frontend (`frontend/src/components/KanbanBoard.tsx`, `TaskDetailModal.tsx`) renders columns with drag-and-drop `onMove` (except into `Done`), `readiness` badge, milestone count, and `Approve` / `Terminal` / `Inspect` actions. Cards currently lack assigned agent/provider/model badges, failover indicators, and inline reassignment controls.

## 7. Checkpointing & Persistence

- LangGraph `AsyncSqliteSaver` in `server.py:367` (with `InMemorySaver` fallback in `graph.py:171`).
- `Orchestrator._validate_checkpoint` (`orchestrator.py:1280-1305`) validates checkpoint state, dependencies, and audit status.
- `card_logs` (`db.py:111-122`) and `graph_events` (`db.py:80-90`) persist execution traces.

## 8. Resource Monitoring, Quotas & Telemetry

- `BaseProvider.semaphore` (`providers/base.py:80-99`) enforces per-provider `max_concurrency`.
- `estimate_tokens` / `estimate_cost_usd` (`providers/base.py:18-33`) returns `0.0` for non-`metered_api` tiers.
- `usage_events` table (`db.py:91-110`) + `GET /api/usage/summary` (`server.py:1141`).
- `ProviderRateLimitError` (`providers/base.py:40`, `cli_runners.py:63`).

## 9. Frontend Tech Stack & API Surface

- **Stack (`frontend/package.json`)**: React `19.3.1`, TypeScript `5.9.3`, Vite `6.4.6`, Tailwind CSS `3.4.19`, `@xyflow/react` `12.12.1` (`LiveGraph`), `lucide-react` `0.577.0`.
- **Navigation (`frontend/src/App.tsx`)**: `View` state (`'intake' | 'tasks' | 'graph' | 'overview' | 'agents'`) with 15s polling (`refresh()`) + WebSocket `/ws/graph` for `GraphEvent` and `CARD_LOG` streaming.
- **API Client (`frontend/src/api.ts`, `frontend/src/types.ts`)**: `request<T>()` wrapper + `api` object covering `/api/tasks`, `/api/run`, `/api/containers`, `/api/roles`, `/api/providers/*`, `/api/models`, `/api/capabilities`, `/api/usage/summary`, `/api/rolodex`, `/api/skills`, `/api/health`, `/api/system/health-audit`, `/api/intake/*`, and WebSockets `/ws`, `/ws/graph`.

## 10. Hardcoded Provider/Model Dependencies

- `src/dagger/schema.py:9`: `ProviderType` literal restricts providers to 6 values (`claude`, `codex`, `gemini`, `copilot`, `agy`, `api`).
- `src/dagger/db.py:22, 143-148, 173-176`: `ROLES` tuple and `DEFAULT_CODEX_MODEL` hardcoded for all roles and seed codex containers.
- `src/dagger/providers/cli_runners.py:381-403+`: hardcoded AGY model catalog list.
- `src/dagger/diagnostics.py:281-286`: hardcoded `gemini-4-hydrogen-low` and `claude-sonnet-4.6` checks.
- `src/dagger/server.py:1267`: hardcoded `http://127.0.0.1:8080/v1` local fallback URL.
- `frontend/src/components/LiveGraph.tsx` & `CardTerminal.tsx`: hardcoded `PROVIDER_ORDER`, `PROVIDER_COLORS`, `PROVIDER_LABELS`, `resolveProvider()`.
- `frontend/src/components/ContainerRegistry.tsx:1503`: default OpenAI base URL fallback.

## 11. Extension Opportunities

1. **Provider Discovery**: Decouple `provider_id: str` from `ProviderType` in `schema.py:9` and extend `discovery.py:1366` with a plugin/adapter registry for OpenAI/Codex, Anthropic/Claude Code, Gemini, Copilot, Ollama, LM Studio, OpenRouter, and custom endpoints.
2. **Model Capability Registry**: Extend `endpoint_capabilities` (`db.py:58-63`, `schema.py:84-105`) with a 19-capability schema + measured performance columns while keeping `EndpointCapability` backward-compatible via defaults.
3. **Dynamic Role Assignment**: Replace static `role_assignments` (`db.py:64-68`) + `ROLES` (`db.py:22`) with a capability-scoring assignment engine supporting overrides, preferences, exclusions, and reservations.
4. **Centralized Resource Manager**: Wrap `BaseProvider.semaphore` and `usage_events` into a central `ResourceManager` tracking reservations, reset windows, shared allowance, and spending limits.
5. **Auto-Failover & Checkpointing**: Hook into `Orchestrator` (`orchestrator.py:735+`) and `AsyncSqliteSaver` (`server.py:367`) with single-authoritative leasing + fencing tokens for Orchestrator/PM handoffs.
6. **Performance Analytics & Governance**: Aggregate `usage_events` + `graph_events` (`DOD_PASSED`/`DOD_FAILED`) for validated outcomes; enforce credential isolation, project-specific provider restrictions, paid-consumption gates, and an immutable audit log table in `db.py`.
7. **Phase 9 Frontend**: Add `Resources` / `Telemetry` / `Scheduling` views, reset countdowns, capability matrix, spend/token burn-rate forecasts, assignment rationale panels, failover history, and Kanban card badges/reassignment controls.
