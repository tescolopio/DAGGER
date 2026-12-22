"""Phase 3: Standardized Provider Discovery & Adapter Registry for DAGGER."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.governance import redact_secrets
from dagger.dynamic.models import (
    AuthStatus,
    DataConfidence,
    DiscoveredModel,
    ProviderCategory,
    ProviderDescriptor,
)
from dagger.providers.discovery import (
    CLI_PROBE_STRIPPED_ENV,
    DiscoveryResult,
    _sanitized_cli_env,
    discover_provider_models,
)
from dagger.schema import CostTier


def sanitized_cli_env() -> dict[str, str]:
    """Return a subprocess environment stripped of metered API keys for subscription CLI isolation."""
    return _sanitized_cli_env()


def _map_auth_status(raw_status: str | None, *, requires_auth: bool = True) -> AuthStatus:
    if not requires_auth:
        return "not_required"
    if not raw_status:
        return "unknown"
    norm = raw_status.strip().lower()
    if norm in {"authenticated", "logged_in", "ready", "ok", "valid"}:
        return "authenticated"
    if norm in {"unauthenticated", "logged_out", "missing", "missing_key"}:
        return "unauthenticated"
    if norm in {"expired", "token_expired"}:
        return "expired"
    if norm in {"not_required", "none"}:
        return "not_required"
    return "unknown"


def _build_provider_metadata(
    *,
    shared_allowance_group: str | None,
    execution_methods: list[str],
    subscription_type: str | None = None,
    auth_confidence: DataConfidence = "unknown",
    availability_confidence: DataConfidence = "unknown",
    models_confidence: DataConfidence = "unknown",
    allowance_confidence: DataConfidence = "unknown",
    remaining_allowance: float | None = None,
    rate_limits: dict[str, Any] | None = None,
    reset_windows: dict[str, Any] | None = None,
    concurrent_execution_limits: int = 2,
    supported_tools: list[str] | None = None,
    context_capacity: int = 0,
    estimated_execution_cost: float = 0.0,
    historical_reliability: float = 0.9,
    current_workload: int = 0,
    requires_paid_opt_in: bool = False,
    confidence_map: dict[str, DataConfidence] | None = None,
) -> dict[str, Any]:
    """Construct standardized confidence-tagged metadata for a ProviderDescriptor."""
    is_unknown_allowance = allowance_confidence == "unknown" or remaining_allowance is None
    conservative_concurrency = 1 if is_unknown_allowance else max(1, concurrent_execution_limits)
    conservative_remaining_ratio = 0.25 if is_unknown_allowance else 1.0

    base_conf: dict[str, DataConfidence] = {
        "auth_status": auth_confidence,
        "service_availability": availability_confidence,
        "available_models": models_confidence,
        "remaining_allowance": allowance_confidence,
        "rate_limits": "estimated" if rate_limits else "unknown",
        "reset_windows": "estimated" if reset_windows else "unknown",
        "concurrent_execution_limits": "estimated",
        "supported_tools": "estimated",
        "context_capacity": "verified" if context_capacity > 0 else "unknown",
        "estimated_execution_cost": "verified" if estimated_execution_cost == 0.0 else "estimated",
        "historical_reliability": "estimated",
        "current_workload": "verified",
    }
    if confidence_map:
        base_conf.update(confidence_map)

    return {
        "shared_allowance_group": shared_allowance_group,
        "execution_methods": execution_methods,
        "subscription_type": subscription_type,
        "remaining_allowance": remaining_allowance,
        "rate_limits": rate_limits or {},
        "reset_windows": reset_windows or {},
        "concurrent_execution_limits": concurrent_execution_limits,
        "supported_tools": supported_tools or ["bash", "read", "write", "search"],
        "context_capacity": context_capacity,
        "estimated_execution_cost": estimated_execution_cost,
        "historical_reliability": historical_reliability,
        "current_workload": current_workload,
        "requires_paid_opt_in": requires_paid_opt_in,
        "conservative_concurrency": conservative_concurrency,
        "conservative_remaining_ratio": conservative_remaining_ratio,
        "confidence": base_conf,
        "stripped_env_keys": sorted(CLI_PROBE_STRIPPED_ENV),
    }


def _convert_discovery_models(
    provider_id: str,
    result: DiscoveryResult,
    *,
    cost_tier: CostTier,
    default_cost_per_1k: float = 0.0,
    auth_status: str | None = None,
) -> list[DiscoveredModel]:
    models: list[DiscoveredModel] = []
    source = getattr(result, "discovery_status", "static")
    is_authed = auth_status in {"authenticated", "not_required"} if auth_status is not None else True
    for m in result.models:
        mid = getattr(m, "model_id", None) or getattr(m, "id", "")
        raw_avail = getattr(m, "available", True)
        avail = bool(raw_avail) and is_authed
        reported_model_developer = (
            getattr(m, "model_developer", None)
            or getattr(m, "service_provider", None)
        )
        model_developer = (
            redact_secrets(reported_model_developer)
            if reported_model_developer
            else "unknown"
        )
        model_developer_confidence = (
            getattr(m, "model_developer_confidence", "estimated")
            if reported_model_developer
            else "unknown"
        )
        model_developer_source = (
            getattr(m, "model_developer_source", None)
            or (source if reported_model_developer else "unknown")
        )
        if model_developer == "[REDACTED]":
            model_developer = "unknown"
            model_developer_confidence = "unknown"
            model_developer_source = "unknown"
        model_developer_source = redact_secrets(model_developer_source)
        if model_developer_source == "[REDACTED]":
            model_developer_source = "unknown"
        model_version = getattr(m, "model_version", None) or getattr(m, "version", None)
        execution_config = getattr(m, "execution_config", None)
        model_version_confidence = getattr(m, "model_version_confidence", None)
        execution_config_confidence = getattr(m, "execution_config_confidence", None)
        models.append(
            DiscoveredModel(
                provider_id=provider_id,
                model_id=mid,
                display_name=getattr(m, "label", None) or getattr(m, "name", None) or mid,
                model_version=model_version or "default",
                model_version_confidence=(
                    model_version_confidence
                    or ("estimated" if model_version else "unknown")
                ),
                execution_config=execution_config or "default",
                execution_config_confidence=(
                    execution_config_confidence
                    or ("estimated" if execution_config else "unknown")
                ),
                model_developer=model_developer,
                model_developer_confidence=model_developer_confidence,
                model_developer_source=model_developer_source,
                available=avail,
                is_llm=getattr(m, "is_llm", True),
                context_window=getattr(m, "context_window", None) or 128000,
                supports_tools=getattr(m, "supports_tools", True) if getattr(m, "supports_tools", None) is not None else True,
                supports_vision=bool(getattr(m, "supports_vision", False)),
                cost_tier=cost_tier,
                estimated_cost_per_1k_tokens=default_cost_per_1k,
                discovery_source=source,
            )
        )
    return models


class ProviderAdapter(ABC):
    """Standardized async provider discovery interface."""

    provider_id: str
    display_name: str
    category: ProviderCategory
    shared_allowance_group: str | None = None

    @abstractmethod
    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        """Probe provider availability, auth status, models, and resource metadata."""


class _SubscriptionCLIAdapter(ProviderAdapter):
    """Base adapter for subscription-backed CLI providers with strict OAuth/API env isolation."""

    cli_discovery_id: str
    binary_name: str
    subscription_type: str
    api_key_env: str | None = None

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        try:
            res = await discover_provider_models(self.cli_discovery_id, timeout=timeout)
        except Exception as exc:
            return ProviderDescriptor(
                provider_id=self.provider_id,
                display_name=self.display_name,
                category=self.category,
                cost_tier="flat_subscription",
                auth_status="unknown",
                enabled=True,
                healthy=False,
                binary_path=self.binary_name,
                api_key_env=self.api_key_env,
                models=[],
                metadata=_build_provider_metadata(
                    shared_allowance_group=self.shared_allowance_group,
                    execution_methods=["cli_subscription"],
                    subscription_type=self.subscription_type,
                    auth_confidence="unknown",
                    availability_confidence="verified",
                    models_confidence="unknown",
                    allowance_confidence="unknown",
                    requires_paid_opt_in=False,
                )
                | {"error": redact_secrets(str(exc))},
            )

        raw_status = "authenticated" if res.status in {"ready", "authenticated", "configured"} else res.status
        auth_status = _map_auth_status(raw_status, requires_auth=True)
        models = _convert_discovery_models(
            self.provider_id,
            res,
            cost_tier="flat_subscription",
            default_cost_per_1k=0.0,
            auth_status=auth_status,
        )
        max_ctx = max((m.context_window for m in models), default=128000)
        healthy = bool(res.status in {"ready", "authenticated", "configured"} and auth_status == "authenticated")
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier="flat_subscription",
            auth_status=auth_status,
            enabled=True,
            healthy=healthy,
            binary_path=self.binary_name,
            api_key_env=self.api_key_env,
            models=models,
            metadata=_build_provider_metadata(
                shared_allowance_group=self.shared_allowance_group,
                execution_methods=["cli_subscription"],
                subscription_type=self.subscription_type,
                auth_confidence=(
                    "unknown"
                    if res.status in {"missing_binary", "unknown"}
                    else "verified"
                ),
                availability_confidence="verified",
                models_confidence="verified" if res.discovery_status == "verified" else "estimated",
                allowance_confidence="unknown",
                remaining_allowance=None,
                concurrent_execution_limits=3,
                context_capacity=max_ctx,
                estimated_execution_cost=0.0,
                requires_paid_opt_in=False,
            ),
        )


class OpenAICodexAdapter(_SubscriptionCLIAdapter):
    provider_id = "codex"
    display_name = "OpenAI Codex CLI"
    category: ProviderCategory = "subscription_cli"
    shared_allowance_group = "openai_chatgpt_sub"
    cli_discovery_id = "codex"
    binary_name = "codex"
    subscription_type = "chatgpt_pro_plus"
    api_key_env = None


class AnthropicClaudeAdapter(_SubscriptionCLIAdapter):
    provider_id = "claude"
    display_name = "Anthropic Claude Code CLI"
    category: ProviderCategory = "subscription_cli"
    shared_allowance_group = "anthropic_claude_sub"
    cli_discovery_id = "claude"
    binary_name = "claude"
    subscription_type = "claude_pro_max"
    api_key_env = None


class GoogleGeminiAdapter(_SubscriptionCLIAdapter):
    provider_id = "gemini"
    display_name = "Google Gemini CLI / AGY"
    category: ProviderCategory = "subscription_cli"
    shared_allowance_group = "google_gemini_sub"
    cli_discovery_id = "gemini"
    binary_name = "gemini"
    subscription_type = "google_ai_ultra"
    api_key_env = None


class GitHubCopilotAdapter(_SubscriptionCLIAdapter):
    provider_id = "copilot"
    display_name = "GitHub Copilot CLI"
    category: ProviderCategory = "subscription_cli"
    shared_allowance_group = "github_copilot_sub"
    cli_discovery_id = "copilot"
    binary_name = "copilot"
    subscription_type = "github_copilot"
    api_key_env = None


class OllamaAdapter(ProviderAdapter):
    provider_id = "ollama"
    display_name = "Ollama Local Inference"
    category: ProviderCategory = "local_inference"
    shared_allowance_group = "local_ollama"

    def __init__(self, base_url: str = "http://127.0.0.1:11434") -> None:
        self.base_url = base_url.rstrip("/")

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        models: list[DiscoveredModel] = []
        healthy = False
        err: str | None = None
        try:
            async with httpx.AsyncClient(timeout=timeout or 3.0) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                resp.raise_for_status()
                payload = resp.json()
                for item in payload.get("models", []):
                    name = item.get("name") or item.get("model")
                    if name:
                        models.append(
                            DiscoveredModel(
                                provider_id=self.provider_id,
                                model_id=name,
                                display_name=name,
                                available=True,
                                is_llm=True,
                                context_window=32768,
                                supports_tools=True,
                                cost_tier="local_free",
                                estimated_cost_per_1k_tokens=0.0,
                                discovery_source="live",
                            )
                        )
                healthy = True
        except Exception as exc:
            err = redact_secrets(str(exc))

        if not healthy:
            models = []
        meta = _build_provider_metadata(
            shared_allowance_group=self.shared_allowance_group,
            execution_methods=["local_http"],
            subscription_type="local_free",
            auth_confidence="verified",
            availability_confidence="verified" if healthy else "unknown",
            models_confidence="verified" if healthy else "unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
            concurrent_execution_limits=2,
            context_capacity=32768,
            estimated_execution_cost=0.0,
            requires_paid_opt_in=False,
        )
        if err:
            meta["error"] = err
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier="local_free",
            auth_status="not_required",
            enabled=True,
            healthy=healthy,
            base_url=self.base_url,
            models=models,
            metadata=meta,
        )


class LMStudioAdapter(ProviderAdapter):
    provider_id = "lmstudio"
    display_name = "LM Studio Local Inference"
    category: ProviderCategory = "local_inference"
    shared_allowance_group = "local_lmstudio"

    def __init__(self, base_url: str = "http://127.0.0.1:1234/v1") -> None:
        self.base_url = base_url.rstrip("/")

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        models: list[DiscoveredModel] = []
        healthy = False
        err: str | None = None
        try:
            async with httpx.AsyncClient(timeout=timeout or 3.0) as client:
                resp = await client.get(f"{self.base_url}/models")
                resp.raise_for_status()
                payload = resp.json()
                for item in payload.get("data", []):
                    mid = item.get("id")
                    if mid:
                        models.append(
                            DiscoveredModel(
                                provider_id=self.provider_id,
                                model_id=mid,
                                display_name=mid,
                                available=True,
                                is_llm=True,
                                context_window=32768,
                                supports_tools=True,
                                cost_tier="local_free",
                                estimated_cost_per_1k_tokens=0.0,
                                discovery_source="live",
                            )
                        )
                healthy = True
        except Exception as exc:
            err = redact_secrets(str(exc))

        if not healthy:
            models = []
        meta = _build_provider_metadata(
            shared_allowance_group=self.shared_allowance_group,
            execution_methods=["local_http"],
            subscription_type="local_free",
            auth_confidence="verified",
            availability_confidence="verified" if healthy else "unknown",
            models_confidence="verified" if healthy else "unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
            concurrent_execution_limits=2,
            context_capacity=32768,
            estimated_execution_cost=0.0,
            requires_paid_opt_in=False,
        )
        if err:
            meta["error"] = err
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier="local_free",
            auth_status="not_required",
            enabled=True,
            healthy=healthy,
            base_url=self.base_url,
            models=models,
            metadata=meta,
        )


class LocalInferenceAdapter(ProviderAdapter):
    """Configurable loopback OpenAI-compatible local inference server."""

    provider_id = "local"
    display_name = "Local OpenAI-Compatible Server"
    category: ProviderCategory = "local_inference"
    shared_allowance_group = "local_inference"

    def __init__(self, base_url: str = "http://127.0.0.1:8080/v1") -> None:
        self.base_url = base_url.rstrip("/")

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        try:
            res = await discover_provider_models(
                "local", base_url=self.base_url, timeout=timeout or 3.0
            )
            healthy = bool(res.status in {"ready", "authenticated", "configured"})
            models = (
                _convert_discovery_models(
                    self.provider_id,
                    res,
                    cost_tier="local_free",
                    default_cost_per_1k=0.0,
                    auth_status="not_required" if healthy else "unauthenticated",
                )
                if healthy
                else []
            )
            err = redact_secrets(res.discovery_error) if res.discovery_error else None
        except Exception as exc:
            models = []
            healthy = False
            err = redact_secrets(str(exc))

        meta = _build_provider_metadata(
            shared_allowance_group=self.shared_allowance_group,
            execution_methods=["local_http"],
            subscription_type="local_free",
            auth_confidence="verified",
            availability_confidence="verified" if healthy else "unknown",
            models_confidence="verified" if healthy else "unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
            concurrent_execution_limits=2,
            context_capacity=32768,
            estimated_execution_cost=0.0,
            requires_paid_opt_in=False,
        )
        if err:
            meta["error"] = err
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier="local_free",
            auth_status="not_required",
            enabled=True,
            healthy=healthy,
            base_url=self.base_url,
            models=models,
            metadata=meta,
        )


class OpenRouterAdapter(ProviderAdapter):
    """OpenRouter metered API aggregator — explicitly requires paid opt-in."""

    provider_id = "openrouter"
    display_name = "OpenRouter API Aggregator"
    category: ProviderCategory = "aggregator"
    shared_allowance_group = "openrouter_metered"

    def __init__(
        self,
        base_url: str = "https://openrouter.ai/api/v1",
        api_key_env: str = "OPENROUTER_API_KEY",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        api_key = os.environ.get(self.api_key_env)
        auth_status: AuthStatus = "authenticated" if api_key else "unauthenticated"
        models: list[DiscoveredModel] = []
        healthy = False
        err: str | None = None
        if api_key:
            try:
                async with httpx.AsyncClient(timeout=timeout or 5.0) as client:
                    resp = await client.get(
                        f"{self.base_url}/models",
                        headers={"Authorization": f"Bearer {api_key}"},
                    )
                    resp.raise_for_status()
                    for item in resp.json().get("data", [])[:50]:
                        mid = item.get("id")
                        if mid:
                            models.append(
                                DiscoveredModel(
                                    provider_id=self.provider_id,
                                    model_id=mid,
                                    display_name=item.get("name") or mid,
                                    available=True,
                                    is_llm=True,
                                    context_window=int(item.get("context_length") or 128000),
                                    supports_tools=True,
                                    cost_tier="metered_api",
                                    estimated_cost_per_1k_tokens=0.005,
                                    discovery_source="live",
                                )
                            )
                    healthy = True
            except Exception as exc:
                err = redact_secrets(str(exc))

        meta = _build_provider_metadata(
            shared_allowance_group=self.shared_allowance_group,
            execution_methods=["metered_api"],
            subscription_type="metered_api",
            auth_confidence="verified",
            availability_confidence="verified" if api_key else "unknown",
            models_confidence="verified" if healthy else "unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
            concurrent_execution_limits=5,
            context_capacity=128000,
            estimated_execution_cost=0.005,
            requires_paid_opt_in=True,
        )
        if err:
            meta["error"] = err
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier="metered_api",
            auth_status=auth_status,
            enabled=True,
            healthy=healthy,
            base_url=self.base_url,
            api_key_env=self.api_key_env,
            models=models,
            metadata=meta,
        )


class CustomProviderAdapter(ProviderAdapter):
    """User-configured OpenAI-compatible or custom endpoint."""

    def __init__(
        self,
        provider_id: str,
        display_name: str,
        base_url: str,
        *,
        category: ProviderCategory = "custom",
        cost_tier: CostTier = "metered_api",
        api_key_env: str | None = None,
        shared_allowance_group: str | None = None,
        requires_paid_opt_in: bool | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.display_name = display_name
        self.category = category
        self.base_url = base_url.rstrip("/")
        self.cost_tier = cost_tier
        self.api_key_env = api_key_env
        self.shared_allowance_group = shared_allowance_group or f"custom_{provider_id}"
        self.requires_paid_opt_in = (
            requires_paid_opt_in if requires_paid_opt_in is not None else (cost_tier == "metered_api")
        )

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        api_key = os.environ.get(self.api_key_env) if self.api_key_env else None
        auth_status: AuthStatus = (
            "not_required"
            if not self.api_key_env
            else ("authenticated" if api_key else "unauthenticated")
        )
        models: list[DiscoveredModel] = []
        healthy = False
        err: str | None = None
        try:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            async with httpx.AsyncClient(timeout=timeout or 5.0) as client:
                resp = await client.get(f"{self.base_url}/models", headers=headers)
                resp.raise_for_status()
                for item in resp.json().get("data", []):
                    mid = item.get("id")
                    if mid:
                        models.append(
                            DiscoveredModel(
                                provider_id=self.provider_id,
                                model_id=mid,
                                display_name=mid,
                                available=True,
                                is_llm=True,
                                context_window=128000,
                                supports_tools=True,
                                cost_tier=self.cost_tier,
                                estimated_cost_per_1k_tokens=0.002 if self.cost_tier == "metered_api" else 0.0,
                                discovery_source="live",
                            )
                        )
                healthy = True
        except Exception as exc:
            err = redact_secrets(str(exc))

        meta = _build_provider_metadata(
            shared_allowance_group=self.shared_allowance_group,
            execution_methods=["metered_api" if self.cost_tier == "metered_api" else "local_http"],
            subscription_type=self.cost_tier,
            auth_confidence="verified",
            availability_confidence="verified",
            models_confidence="verified" if healthy else "unknown",
            allowance_confidence="unknown",
            requires_paid_opt_in=self.requires_paid_opt_in,
        )
        if err:
            meta["error"] = err
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier=self.cost_tier,
            auth_status=auth_status,
            enabled=True,
            healthy=healthy,
            base_url=self.base_url,
            api_key_env=self.api_key_env,
            models=models,
            metadata=meta,
        )


class SimulatedProviderAdapter(ProviderAdapter):
    """Deterministic in-memory adapter for testing & benchmarking without network calls."""

    def __init__(
        self,
        provider_id: str = "sim_provider",
        display_name: str = "Simulated Provider",
        category: ProviderCategory = "subscription_cli",
        cost_tier: CostTier = "flat_subscription",
        auth_status: AuthStatus = "authenticated",
        healthy: bool = True,
        shared_allowance_group: str | None = None,
        models: list[DiscoveredModel] | None = None,
        allowance_confidence: DataConfidence = "verified",
        remaining_allowance: float | None = 100000.0,
        requires_paid_opt_in: bool = False,
    ) -> None:
        self.provider_id = provider_id
        self.display_name = display_name
        self.category = category
        self.cost_tier = cost_tier
        self.auth_status = auth_status
        self.healthy = healthy
        self.shared_allowance_group = shared_allowance_group or f"sim_{provider_id}"
        self._models = models or [
            DiscoveredModel(
                provider_id=provider_id,
                model_id=f"{provider_id}-model-1",
                display_name=f"{display_name} Model 1",
                available=True,
                is_llm=True,
                context_window=128000,
                supports_tools=True,
                cost_tier=cost_tier,
                estimated_cost_per_1k_tokens=0.0 if cost_tier != "metered_api" else 0.01,
                discovery_source="simulated",
            )
        ]
        self.allowance_confidence = allowance_confidence
        self.remaining_allowance = remaining_allowance
        self.requires_paid_opt_in = requires_paid_opt_in

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        exec_method = (
            "cli_subscription"
            if self.category == "subscription_cli"
            else ("local_http" if self.category == "local_inference" else "metered_api")
        )
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier=self.cost_tier,
            auth_status=self.auth_status,
            enabled=True,
            healthy=self.healthy,
            models=self._models,
            updated_at=datetime.now(timezone.utc),
            metadata=_build_provider_metadata(
                shared_allowance_group=self.shared_allowance_group,
                execution_methods=[exec_method],
                subscription_type="simulated",
                auth_confidence="verified",
                availability_confidence="verified",
                models_confidence="verified",
                allowance_confidence=self.allowance_confidence,
                remaining_allowance=self.remaining_allowance,
                context_capacity=max((m.context_window for m in self._models), default=128000),
                estimated_execution_cost=0.0 if self.cost_tier != "metered_api" else 0.01,
                requires_paid_opt_in=self.requires_paid_opt_in,
            ),
        )


class AgyAdapter(_SubscriptionCLIAdapter):
    provider_id = "agy"
    display_name = "Antigravity CLI (AGY)"
    category = "subscription_cli"
    cli_discovery_id = "agy"
    binary_name = "agy"
    subscription_type = "subscription_cli"


class GroqAdapter(ProviderAdapter):
    provider_id = "groq"
    display_name = "Groq API"
    category = "metered_api"

    def __init__(self, *, api_key_env: str = "GROQ_API_KEY") -> None:
        self.api_key_env = api_key_env

    async def discover(self, *, timeout: float | None = None) -> ProviderDescriptor:
        api_key = os.environ.get(self.api_key_env, "").strip()
        models: list[DiscoveredModel] = []
        healthy = False
        err: str | None = None
        if api_key:
            try:
                res = await discover_provider_models("groq", timeout=timeout or 5.0)
                healthy = bool(res.status in {"ready", "authenticated", "configured"})
                models = _convert_discovery_models(
                    self.provider_id,
                    res,
                    cost_tier="metered_api",
                    default_cost_per_1k=0.001,
                    auth_status="authenticated" if healthy else "unauthenticated",
                )
                err = redact_secrets(res.discovery_error) if res.discovery_error else None
            except Exception as exc:
                err = redact_secrets(str(exc))
        auth_status: AuthStatus = "authenticated" if (api_key and healthy) else "unauthenticated"
        meta = _build_provider_metadata(
            shared_allowance_group=None,
            execution_methods=["metered_api"],
            subscription_type="metered_api",
            auth_confidence="verified" if api_key else "unknown",
            availability_confidence="verified" if healthy else "unknown",
            models_confidence="verified" if (healthy and models) else "unknown",
            allowance_confidence="unknown",
            remaining_allowance=None,
            concurrent_execution_limits=5,
            context_capacity=max((m.context_window for m in models), default=128000),
            estimated_execution_cost=0.001,
            requires_paid_opt_in=True,
        )
        if err:
            meta["error"] = err
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            category=self.category,
            cost_tier="metered_api",
            auth_status=auth_status,
            enabled=True,
            healthy=healthy,
            models=models,
            metadata=meta,
        )


class ProviderRegistry:
    """Extensible registry of built-in and custom ProviderAdapters."""

    def __init__(self, *, register_defaults: bool = True) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        if register_defaults:
            for adapter in (
                OpenAICodexAdapter(),
                AnthropicClaudeAdapter(),
                GoogleGeminiAdapter(),
                GitHubCopilotAdapter(),
                AgyAdapter(),
                OllamaAdapter(),
                LMStudioAdapter(),
                LocalInferenceAdapter(),
                OpenRouterAdapter(),
                GroqAdapter(),
            ):
                self.register(adapter)

    def register(self, adapter: ProviderAdapter) -> None:
        self._adapters[adapter.provider_id] = adapter

    def unregister(self, provider_id: str) -> None:
        self._adapters.pop(provider_id, None)

    def get(self, provider_id: str) -> ProviderAdapter | None:
        return self._adapters.get(provider_id)

    def list_adapters(self) -> list[ProviderAdapter]:
        return list(self._adapters.values())

    async def discover_all(self, *, timeout: float | None = None) -> list[ProviderDescriptor]:
        results: list[ProviderDescriptor] = []
        for adapter in self._adapters.values():
            results.append(await adapter.discover(timeout=timeout))
        return results

    async def discover_and_persist(
        self, db: DatabaseManager, *, timeout: float | None = None
    ) -> list[ProviderDescriptor]:
        descriptors = await self.discover_all(timeout=timeout)
        persisted: list[ProviderDescriptor] = []
        for desc in descriptors:
            persisted.append(await db.upsert_dynamic_provider(desc))
        return persisted
