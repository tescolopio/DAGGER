# Provider Integration Guide

This guide explains DAGGER's standardized provider discovery architecture (`src/dagger/dynamic/provider_discovery.py`), built-in adapters, confidence semantics, OAuth isolation, and how to add custom providers.

## 1. Provider Adapter Interface

All provider integrations implement `ProviderAdapter` (`src/dagger/dynamic/provider_discovery.py:144`) and register with `ProviderRegistry` (`provider_discovery.py:713`):

- `provider_id`: Unique string identifier (e.g., `"openai_codex"`, `"anthropic_claude"`, `"ollama"`).
- `display_name`: Human-readable label for the dashboard.
- `category`: `ProviderCategory` (`flat_subscription`, `local_free`, `metered_api`).
- `shared_allowance_group`: Identifier linking providers that share a quota or rate-limit pool.
- `async def discover(...) -> ProviderDescriptor`: Probes auth status, availability, models, rate limits, reset windows, and concurrency limits.

For deterministic testing and benchmarking without network calls, use `SimulatedProviderAdapter` (`provider_discovery.py:639`).

## 2. Built-in Providers

- **`OpenAICodexAdapter`** (`provider_discovery.py:230`): Codex CLI subscription + OpenAI API.
- **`AnthropicClaudeAdapter`** (`provider_discovery.py:241`): Claude Code CLI subscription + Anthropic API.
- **`GoogleGeminiAdapter`** (`provider_discovery.py:252`): Gemini CLI / AGY subscription + Gemini API.
- **`GitHubCopilotAdapter`** (`provider_discovery.py:263`): Copilot CLI local auth / token.
- **`OllamaAdapter`** (`provider_discovery.py:274`): Local inference at `http://127.0.0.1:11434` (zero API cost).
- **`LMStudioAdapter`** (`provider_discovery.py:343`): Local inference at `http://127.0.0.1:1234/v1` (zero API cost).
- **`LocalInferenceAdapter`** (`provider_discovery.py:412`): Configurable loopback OpenAI-compatible local server.
- **`OpenRouterAdapter`** (`provider_discovery.py:468`): Aggregator, explicitly marked `metered_api` with `requires_paid_opt_in=True`.
- **`CustomProviderAdapter`** (`provider_discovery.py:550`): User-configured OpenAI-compatible endpoints.

### Subscription CLI executable resolution

Discovery and CLI execution check `DAGGER_<PROVIDER>_EXECUTABLE` first (for
example, `DAGGER_CODEX_EXECUTABLE`), then `PATH`. An explicit value must be an
absolute path to an executable file; an invalid value does not fall back.
For Claude, Codex, Copilot, and Gemini, a missing PATH entry also triggers
searches of `NVM_BIN`, `NVM_DIR/current/bin`, and installed Node versions
under `NVM_DIR/versions/node` (defaulting to `~/.nvm`). The newest numeric
version is tried first after the active locations. Relative NVM paths are
ignored. For Gemini, DAGGER checks that the resolved executable matches the
`gemini` entry in an `@google/gemini-cli` npm package before executing it.
An unrelated PATH entry is skipped in favor of a compatible NVM installation.
Explicit Gemini overrides must also point to that package entry; standalone
wrappers or binaries without matching npm metadata are not currently supported.
Package metadata is an identity check, not a guarantee of trust or safety.
DAGGER adds the selected
binary directory to the subprocess PATH for `env`-based Node shebangs; it
does not modify the parent shell.

A version or model-list probe does not establish model entitlement or
operation-specific suitability. Cached entitlement and model health are not
yet separate routing gates; see the
[operational readiness assessment](../project-lifecycle/07-operational-readiness.md).

### Automated and live provider tests

The normal pytest run isolates provider credentials, substitutes default CLI
discovery probes, and intercepts known provider subprocesses and in-process
TCP connections. This is a test safeguard, not an operating-system sandbox.
Tests that exercise discovery should supply fake probe responses or mock
transports. A test marked `live_provider` is skipped unless explicitly
run with `uv run pytest --run-live-providers`; that option permits real provider
and network access for marked tests and should be used only with authorization.

## 3. Confidence Semantics (`DataConfidence`)

Every discovered `ProviderDescriptor` and `DiscoveredModel` tags its fields with `DataConfidence`:

- `verified`: Directly confirmed via live CLI auth check, API probe, or model list endpoint.
- `estimated`: Inferred from local configuration, environment, or known catalog defaults.
- `unknown`: Unreachable or unverified; `ResourceManager` and `DynamicAssignmentEngine` apply conservative scheduling defaults (`conservative_concurrency`, `conservative_remaining_ratio`) when allowance is `unknown`.

## 4. Subscription OAuth Env Isolation

- `sanitized_cli_env()` (`provider_discovery.py:29`) strips metered API keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GITHUB_TOKEN`, `GH_TOKEN`, `COPILOT_GITHUB_TOKEN`) from subscription CLI subprocess environments.
- DAGGER **never** requires API keys when an authorized subscription-based CLI or local inference provider is available.

## 5. Shared Allowance Pools

Providers that share underlying rate limits or quotas are grouped via `shared_allowance_group` into an `AllowancePool` (`src/dagger/dynamic/models.py:170`). `ResourceManager` tracks concurrent slots and burn rate across the entire pool rather than per-adapter in isolation.

## 6. Adding a Custom Provider

1. Subclass `ProviderAdapter` in `src/dagger/dynamic/provider_discovery.py` (or configure `CustomProviderAdapter` with your endpoint URL and auth header).
2. Implement `async def discover(...) -> ProviderDescriptor` with accurate `DataConfidence` tags and `requires_paid_opt_in=True` if metered.
3. Register the adapter instance with `ProviderRegistry`.
4. Seed or let `ModelCapabilityRegistry.ensure_profiles_for_providers()` (`src/dagger/dynamic/capability_registry.py`) create conservative default 19-capability profiles for newly discovered models.
