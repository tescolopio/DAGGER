# Benchmarks, Known Limitations, and Future Recommendations

This document summarizes the Phase 11 end-to-end validation, the Phase 12 benchmark comparison (`scripts/benchmark_dynamic_orchestration.py`), known system limitations, and future development recommendations.

## 1. Benchmark Methodology (`scripts/benchmark_dynamic_orchestration.py`)

The benchmark simulates a representative multi-role software development project workflow comparing **DAGGER Dynamic Orchestration** against a **Static Baseline** (fixed role-to-model assignment without dynamic discovery, resource reservation, or fencing-token failover) using `SimulatedProviderAdapter` for deterministic, network-free execution.

### Measured Comparison (Dynamic vs Static Baseline)

| Metric | Dynamic | Static |
|---|---:|---:|
| Task completion rate (%) | 100.0 | 77.8 |
| Failover recovery rate (%) | 100.0 | 0.0 |
| Subscription & local utilization (%) | 100.0 | 33.3 |
| Metered paid API cost ($) | 0.0000 | 1.4500 |
| Validated quality score | 0.893 | 0.790 |
| Auditability & lease safety events | 10 | 0 |

## 2. Phase 11 End-to-End Validation (`tests/test_dynamic_e2e_validation.py`)

All 15 Phase 11 scenarios and the benchmark invocation are validated in `tests/test_dynamic_e2e_validation.py` (`uv run --no-sync python -m pytest -v tests/test_dynamic_e2e_validation.py` — 2 passed in 1.36s), covering:
- Provider discovery with `verified` / `estimated` / `unknown` confidence semantics
- Subscription-first and local-first routing without requiring API keys
- OAuth environment isolation (`sanitized_cli_env`)
- 19-capability profile persistence, benchmark updates, and validated-outcome refinement
- Multi-factor dynamic role assignment, overrides, exclusions, and critical-role reservations
- Single-authoritative leasing with monotonic fencing tokens and bounded failover
- Governance audit logging, credential redaction, and no-silent-paid-switch enforcement

## 3. Known Limitations

- **CLI Usage APIs**: CLI providers without public usage/quota APIs report `unknown` allowance and rely on conservative scheduling heuristics (`conservative_concurrency`, `conservative_remaining_ratio`).
- **Local CLI Dependencies**: Live provider quota and auth probing depends on local CLI installation and active authentication state on the host.
- **Frontend Test Runner**: The frontend (`frontend/package.json`) currently has no automated Jest/Vitest runner configured; verification relies on `tsc -b && vite build`.
- **Single-Host Leasing**: SQLite WAL authoritative leasing (`authoritative_leases`) is scoped to a single host/local filesystem rather than multi-region distributed consensus.

## 4. Future Development Recommendations

1. **Real-Time Provider Telemetry Webhooks**: Integrate streaming quota/rate-limit webhook or SSE feeds where providers expose them.
2. **Automated Frontend Test Suite**: Add Playwright end-to-end tests and Vitest unit tests for `DynamicOrchestrationDashboard.tsx` and `KanbanBoard.tsx`.
3. **Multi-Host Distributed Lease Backend**: Add an optional Redis/etcd or PostgreSQL advisory-lock backend for multi-host DAGGER deployments.
4. **Adaptive ML-Calibrated Estimators**: Calibrate token, latency, and burn-rate forecasts using historical `usage_events` regressions.
5. **Automated Shadow-Eval Capability Benchmarking**: Periodically run lightweight shadow evaluations to refresh `ModelCapabilityRegistry` scores across new model versions.
