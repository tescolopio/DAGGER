"""Tests for Phase 3 (Provider Discovery) and Phase 4 (Model Capability Registry)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from dagger.db import DatabaseManager
from dagger.dynamic.capability_registry import ModelCapabilityRegistry
from dagger.dynamic.models import (
    CAPABILITY_DIMENSIONS,
    LEGACY_ROLE_ALIASES,
    STANDARD_ROLES,
    AssignmentOutcomeRecord,
    DiscoveredModel,
    ModelCapabilityProfile,
    ProviderDescriptor,
)
from dagger.dynamic.provider_discovery import (
    AnthropicClaudeAdapter,
    CustomProviderAdapter,
    GitHubCopilotAdapter,
    GoogleGeminiAdapter,
    LMStudioAdapter,
    LocalInferenceAdapter,
    OllamaAdapter,
    OpenAICodexAdapter,
    OpenRouterAdapter,
    ProviderRegistry,
    SimulatedProviderAdapter,
    sanitized_cli_env,
)
from dagger.providers.discovery import AvailableModel, DiscoveryResult


def _mock_discovery_result(provider_id: str, model_id: str) -> DiscoveryResult:
    return DiscoveryResult(
        provider_id=provider_id,
        status="authenticated",
        discovery_status="ok",
        models=[
            AvailableModel(
                provider_id=provider_id,
                model_id=model_id,
                is_llm=True,
                context_window=128000,
            )
        ],
    )


def test_oauth_env_isolation_strips_metered_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-secret")
    monkeypatch.setenv("PATH", "/usr/bin")

    env = sanitized_cli_env()
    assert "OPENAI_API_KEY" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert "GEMINI_API_KEY" not in env
    assert env["PATH"] == "/usr/bin"


@pytest.mark.asyncio
async def test_subscription_adapters_without_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GITHUB_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    async def fake_discover(pid: str, **_kwargs):
        return _mock_discovery_result(pid, f"{pid}-default-model")

    with patch(
        "dagger.dynamic.provider_discovery.discover_provider_models",
        side_effect=fake_discover,
    ):
        for adapter, expected_group in [
            (OpenAICodexAdapter(), "openai_chatgpt_sub"),
            (AnthropicClaudeAdapter(), "anthropic_claude_sub"),
            (GoogleGeminiAdapter(), "google_gemini_sub"),
            (GitHubCopilotAdapter(), "github_copilot_sub"),
        ]:
            desc = await adapter.discover()
            assert desc.auth_status == "authenticated"
            assert desc.healthy is True
            assert desc.cost_tier == "flat_subscription"
            assert desc.metadata["shared_allowance_group"] == expected_group
            assert desc.metadata["requires_paid_opt_in"] is False
            # Unknown usage triggers conservative scheduling defaults
            assert desc.metadata["confidence"]["remaining_allowance"] == "unknown"
            assert desc.metadata["conservative_concurrency"] == 1
            assert desc.metadata["conservative_remaining_ratio"] == 0.25
            assert desc.models[0].model_developer == "unknown"
            assert desc.models[0].model_developer_confidence == "unknown"


@pytest.mark.asyncio
async def test_missing_subscription_cli_does_not_claim_verified_authentication() -> None:
    async def missing_binary(provider_id: str, **_kwargs):
        return DiscoveryResult(
            provider_id=provider_id,
            status="missing_binary",
            discovery_status="unverified",
            models=[],
        )

    with patch(
        "dagger.dynamic.provider_discovery.discover_provider_models",
        side_effect=missing_binary,
    ):
        descriptor = await OpenAICodexAdapter().discover()

    assert descriptor.auth_status == "unknown"
    assert descriptor.healthy is False
    assert descriptor.metadata["confidence"]["auth_status"] == "unknown"


@pytest.mark.asyncio
async def test_provider_discovery_preserves_reported_model_identity() -> None:
    async def discover(provider_id: str, **_kwargs):
        return DiscoveryResult(
            provider_id=provider_id,
            status="authenticated",
            discovery_status="ok",
            models=[
                AvailableModel(
                    provider_id=provider_id,
                    model_id="reported-model",
                    model_developer="Model Developer",
                    model_developer_confidence="verified",
                    model_developer_source="provider_catalog",
                    model_version="v3",
                    model_version_confidence="verified",
                    execution_config="reasoning-high",
                    execution_config_confidence="verified",
                ),
                AvailableModel(
                    provider_id=provider_id,
                    model_id="redacted-model",
                    model_developer="Bearer my.secret.token",
                    model_developer_confidence="verified",
                ),
            ],
        )

    with patch(
        "dagger.dynamic.provider_discovery.discover_provider_models",
        side_effect=discover,
    ):
        provider = await OpenAICodexAdapter().discover()

    model = provider.models[0]
    assert model.model_developer == "Model Developer"
    assert model.model_developer_confidence == "verified"
    assert model.model_developer_source == "provider_catalog"
    assert model.model_version == "v3"
    assert model.model_version_confidence == "verified"
    assert model.execution_config == "reasoning-high"
    assert model.execution_config_confidence == "verified"
    redacted_model = provider.models[1]
    assert redacted_model.model_developer == "unknown"
    assert redacted_model.model_developer_confidence == "unknown"


@pytest.mark.asyncio
async def test_capability_profile_enrichment_keeps_model_identity_separate_from_provider(
    tmp_path: Path,
) -> None:
    async with DatabaseManager(tmp_path / "model-identity.db", seed_path=False) as db:
        registry = ModelCapabilityRegistry(db)
        key = ModelCapabilityProfile.make_key("access-cli", "model-x", "v2", "default")
        await db.upsert_capability_profile(
            ModelCapabilityProfile(
                profile_key=key,
                provider_id="access-cli",
                model_id="model-x",
                model_version="v2",
                execution_config="default",
                capabilities={"code_generation": 0.8},
                confidence="estimated",
            )
        )
        provider = ProviderDescriptor(
            provider_id="access-cli",
            display_name="Access CLI",
            category="subscription_cli",
            auth_status="authenticated",
            models=[
                DiscoveredModel(
                    provider_id="access-cli",
                    model_id="model-x",
                    model_version="v2",
                    model_version_confidence="verified",
                    model_developer="Model Developer",
                    model_developer_confidence="verified",
                    model_developer_source="provider_catalog",
                )
            ],
        )

        await registry.ensure_profiles_for_providers([provider])
        profile = await registry.get_profile("access-cli", "model-x", "v2", "default")

    assert profile is not None
    assert profile.provider_id == "access-cli"
    assert profile.model_developer == "Model Developer"
    assert profile.model_developer_confidence == "verified"
    assert profile.model_developer_source == "provider_catalog"
    assert profile.model_version_confidence == "verified"


@pytest.mark.asyncio
async def test_local_and_openrouter_and_custom_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    # Mock httpx.AsyncClient for Ollama, LMStudio, OpenRouter, Custom
    def make_mock_client(payload: dict):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = MagicMock(return_value=payload)
        client = AsyncMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.get = AsyncMock(return_value=resp)
        return client

    with patch(
        "dagger.dynamic.provider_discovery.httpx.AsyncClient",
        return_value=make_mock_client({"models": [{"name": "qwen2.5-coder:32b"}]}),
    ):
        ollama_desc = await OllamaAdapter().discover()
        assert ollama_desc.healthy is True
        assert ollama_desc.auth_status == "not_required"
        assert ollama_desc.cost_tier == "local_free"
        assert ollama_desc.models[0].model_id == "qwen2.5-coder:32b"

    with patch(
        "dagger.dynamic.provider_discovery.httpx.AsyncClient",
        return_value=make_mock_client({"data": [{"id": "deepseek-r1:32b"}]}),
    ):
        lms_desc = await LMStudioAdapter().discover()
        assert lms_desc.healthy is True
        assert lms_desc.cost_tier == "local_free"
        assert lms_desc.models[0].model_id == "deepseek-r1:32b"

    with patch(
        "dagger.dynamic.provider_discovery.discover_provider_models",
        AsyncMock(return_value=_mock_discovery_result("local", "local-llama")),
    ):
        local_desc = await LocalInferenceAdapter().discover()
        assert local_desc.healthy is True
        assert local_desc.cost_tier == "local_free"

    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test-key")
    with patch(
        "dagger.dynamic.provider_discovery.httpx.AsyncClient",
        return_value=make_mock_client({"data": [{"id": "openrouter/auto", "context_length": 128000}]}),
    ):
        or_desc = await OpenRouterAdapter().discover()
        assert or_desc.healthy is True
        assert or_desc.category == "aggregator"
        assert or_desc.cost_tier == "metered_api"
        assert or_desc.metadata["requires_paid_opt_in"] is True

    with patch(
        "dagger.dynamic.provider_discovery.httpx.AsyncClient",
        return_value=make_mock_client({"data": [{"id": "custom-model"}]}),
    ):
        custom_desc = await CustomProviderAdapter(
            "my_custom", "My Custom", "http://127.0.0.1:9000/v1"
        ).discover()
        assert custom_desc.healthy is True
        assert custom_desc.metadata["requires_paid_opt_in"] is True


@pytest.mark.asyncio
async def test_simulated_registry_and_db_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "dagger.db"
    db = DatabaseManager(db_path)
    await db.initialize()

    registry = ProviderRegistry(register_defaults=False)
    registry.register(SimulatedProviderAdapter("sim_sub", "Sim Sub"))
    registry.register(
        SimulatedProviderAdapter(
            "sim_unknown",
            "Sim Unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
        )
    )

    persisted = await registry.discover_and_persist(db)
    assert len(persisted) == 2

    loaded = await db.list_dynamic_providers()
    assert len(loaded) == 2
    by_id = {p.provider_id: p for p in loaded}
    assert by_id["sim_sub"].metadata["confidence"]["remaining_allowance"] == "verified"
    assert by_id["sim_unknown"].metadata["conservative_concurrency"] == 1
    assert by_id["sim_unknown"].metadata["conservative_remaining_ratio"] == 0.25
    await db.close()


@pytest.mark.asyncio
async def test_capability_registry_persistence_versions_benchmarks_and_outcomes(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "cap.db"
    db = DatabaseManager(db_path)
    await db.initialize()

    cap_reg = ModelCapabilityRegistry(db)
    seeded = await cap_reg.seed_defaults()
    assert len(seeded) >= 10
    for prof in seeded:
        assert len(prof.capabilities) == len(CAPABILITY_DIMENSIONS)

    # Ensure profile separation by version and execution_config
    v1 = ModelCapabilityProfile(
        profile_key=ModelCapabilityProfile.make_key("codex", "gpt-5", "v1", "fast"),
        provider_id="codex",
        model_id="gpt-5",
        model_version="v1",
        execution_config="fast",
        capabilities={d: 0.8 for d in CAPABILITY_DIMENSIONS},
    )
    v2 = ModelCapabilityProfile(
        profile_key=ModelCapabilityProfile.make_key("codex", "gpt-5", "v2", "thorough"),
        provider_id="codex",
        model_id="gpt-5",
        model_version="v2",
        execution_config="thorough",
        capabilities={d: 0.9 for d in CAPABILITY_DIMENSIONS},
    )
    await cap_reg.upsert_profile(v1)
    await cap_reg.upsert_profile(v2)

    # Benchmark update
    bench_prof = await cap_reg.record_benchmark_result(
        v1.profile_key, {"code_generation": 0.95, "debugging": 0.90}, "swe-bench"
    )
    assert bench_prof.confidence == "verified"
    assert bench_prof.sample_count == 1
    assert bench_prof.capabilities["code_generation"] > 0.8

    # Validated vs self-reported outcome refinement
    self_rep_outcome = AssignmentOutcomeRecord(
        decision_id="dec-1",
        run_id="run-1",
        task_id="task-1",
        role="developer",
        provider_id="codex",
        model_id="gpt-5",
        profile_key=v1.profile_key,
        success=True,
        quality_score=1.0,
    )
    after_self = await cap_reg.refine_from_outcome(
        self_rep_outcome, independently_validated=False
    )
    # Self-reported-only should barely move reliability (capped target 0.75, alpha 0.03)
    assert abs(after_self.capabilities["reliability"] - 0.8) < 0.02

    # Independently validated failure with defects & retries should penalize reliability
    fail_outcome = AssignmentOutcomeRecord(
        decision_id="dec-2",
        run_id="run-1",
        task_id="task-2",
        role="developer",
        provider_id="codex",
        model_id="gpt-5",
        profile_key=v1.profile_key,
        success=False,
        quality_score=0.2,
    )
    after_fail = await cap_reg.refine_from_outcome(
        fail_outcome, independently_validated=True, defect_count=2, retry_count=1
    )
    assert after_fail.capabilities["reliability"] < after_self.capabilities["reliability"]

    # Role scoring across all standard roles and legacy aliases
    for role in STANDARD_ROLES:
        s = cap_reg.score_for_role(v2, role)
        assert 0.0 <= s <= 1.0
    for alias in LEGACY_ROLE_ALIASES:
        s = cap_reg.score_for_role(v2, alias)
        assert 0.0 <= s <= 1.0

    # Reopen DB and verify persistence
    await db.close()
    db2 = DatabaseManager(db_path)
    await db2.initialize()
    cap_reg2 = ModelCapabilityRegistry(db2)
    reloaded_v1 = await cap_reg2.get_profile("codex", "gpt-5", "v1", "fast")
    reloaded_v2 = await cap_reg2.get_profile("codex", "gpt-5", "v2", "thorough")
    assert reloaded_v1 is not None
    assert reloaded_v2 is not None
    assert reloaded_v1.profile_key != reloaded_v2.profile_key
    assert reloaded_v1.sample_count == 3
    await db2.close()
