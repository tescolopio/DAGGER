"""OpenAI-compatible HTTP execution."""

import os
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from dagger.schema import UsageEvent
from dagger.vault import get_vault_credential, validate_base_url

from .base import (
    BaseProvider,
    ProviderError,
    ProviderRateLimitError,
    _RATE_MARKERS,
    estimate_cost_usd,
    estimate_tokens,
)


_DEFAULT_PROVIDER_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "local": "http://127.0.0.1:8080/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}

_ALLOWED_API_KEY_ENVS: frozenset[str] = frozenset({
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "DAGGER_API_KEY",
    "DAGGER_LOCAL_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "TEST_API_KEY",
})


def _resolve_allowed_api_key(env_name: str | None) -> str | None:
    if not env_name:
        return None
    if env_name not in _ALLOWED_API_KEY_ENVS:
        raise ProviderError(f"Disallowed api_key_env: {env_name}")
    return os.getenv(env_name) or get_vault_credential(env_name)


def _raise_api_error(message: str, detail: str = "") -> None:
    # Upstream errors can echo credentials or URLs, so use them only to classify.
    if any(marker in (message + " " + detail).lower() for marker in _RATE_MARKERS):
        raise ProviderRateLimitError(message) from None
    raise ProviderError(message) from None


class OpenAICompatibleApiRunner(BaseProvider):
    def __init__(self, *, timeout: float = 120.0, max_concurrency: int | None = None) -> None:
        super().__init__("api", max_concurrency=max_concurrency)
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.timeout = timeout

    async def run(
        self, container, task, *, usage_context: dict[str, Any] | None = None
    ) -> str:
        is_groq = container.provider == "groq" or (
            container.base_url and "api.groq.com" in container.base_url
        )
        is_local = (
            container.provider in ("ollama", "lmstudio", "local")
            or getattr(container, "cost_tier", "metered_api") == "local_free"
        )
        if container.base_url:
            base_url = container.base_url
        elif container.provider in _DEFAULT_PROVIDER_BASE_URLS:
            base_url = _DEFAULT_PROVIDER_BASE_URLS[container.provider]
        elif is_groq:
            base_url = _DEFAULT_PROVIDER_BASE_URLS["groq"]
        elif is_local:
            base_url = _DEFAULT_PROVIDER_BASE_URLS["local"]
        else:
            base_url = (
                get_vault_credential("DAGGER_API_BASE_URL")
                or _DEFAULT_PROVIDER_BASE_URLS["local"]
            )
        try:
            base_url = validate_base_url(base_url)
            host = (urlsplit(base_url).hostname or "").lower()
            if host.startswith("169.254.") or host in ("metadata.google.internal", "0.0.0.0"):
                raise ValueError("link-local or metadata host is blocked")
        except ValueError as exc:
            raise ProviderError(f"Invalid API base URL: {exc}") from None
        if not container.model:
            raise ProviderError("API model is not configured")
        headers = {}
        if container.api_key_env and container.provider in ("api", "groq", "openrouter", "ollama", "lmstudio", "local"):
            api_key = _resolve_allowed_api_key(container.api_key_env)
        elif is_groq:
            api_key = get_vault_credential("GROQ_API_KEY")
        elif container.provider == "openrouter":
            api_key = os.getenv("OPENROUTER_API_KEY") or get_vault_credential("OPENROUTER_API_KEY")
        elif container.provider == "api" and not is_local:
            api_key = get_vault_credential("DAGGER_API_KEY")
        else:
            api_key = None
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
        messages = []
        if container.system_prompt:
            messages.append({"role": "system", "content": container.system_prompt})
        messages.append({"role": "user", "content": task.prompt})
        started = time.monotonic()
        success = False
        result_text = ""
        in_tok = estimate_tokens(
            (container.system_prompt + "\n" if container.system_prompt else "") + task.prompt
        )
        out_tok = 0
        ctx = usage_context if usage_context is not None else {}
        request_body: dict[str, Any] = {"model": container.model, "messages": messages}
        structured_output_schema = getattr(task, "structured_output_schema", None)
        if container.provider == "ollama" and structured_output_schema is not None:
            request_body["temperature"] = 0
            if getattr(task, "structured_output_mode", "auto") == "json_object":
                request_body["response_format"] = {"type": "json_object"}
                ctx["generation_method"] = "native_json_object"
            else:
                request_body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "dagger_project_response",
                        "schema": structured_output_schema,
                    },
                }
                ctx["generation_method"] = "native_json_schema"
        elif structured_output_schema is not None:
            ctx["generation_method"] = "prompt_json"
        try:
            async with self.semaphore(container.max_concurrency):
                try:
                    async with httpx.AsyncClient(timeout=self.timeout) as client:
                        response = await client.post(
                            f"{base_url.rstrip('/')}/chat/completions",
                            headers=headers,
                            json=request_body,
                        )
                    if response.is_error:
                        _raise_api_error(f"API provider returned HTTP {response.status_code}", response.text)
                    raw_headers = getattr(response, "headers", None)
                    rl_headers = (
                        {
                            k.lower(): v
                            for k, v in raw_headers.items()
                            if k.lower().startswith("x-ratelimit-")
                        }
                        if hasattr(raw_headers, "items")
                        else {}
                    )
                    if rl_headers:
                        self.last_ratelimit_headers = rl_headers
                        if isinstance(usage_context, dict):
                            usage_context["ratelimit_headers"] = rl_headers
                    payload = response.json()
                    if payload.get("error"):
                        _raise_api_error("API provider returned an error", str(payload["error"]))
                    usage_obj = payload.get("usage")
                    if isinstance(usage_obj, dict):
                        if isinstance(usage_obj.get("prompt_tokens"), int):
                            in_tok = usage_obj["prompt_tokens"]
                        if isinstance(usage_obj.get("completion_tokens"), int):
                            out_tok = usage_obj["completion_tokens"]
                    result = payload["choices"][0]["message"]["content"]
                    finish_reason = payload["choices"][0].get("finish_reason")
                    if finish_reason in {"stop", "length", "content_filter", "tool_calls"}:
                        ctx["finish_reason"] = finish_reason
                    if not isinstance(result, str):
                        raise ValueError("response content is not text")
                    result_text = result
                    if out_tok == 0:
                        out_tok = estimate_tokens(result_text)
                    success = True
                    return result_text
                except httpx.HTTPError as exc:
                    _raise_api_error(f"API provider request failed ({type(exc).__name__})", str(exc))
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    raise ProviderError("Invalid API provider response") from None
        finally:
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
            cost_tier = ctx.get("cost_tier") or getattr(container, "cost_tier", "metered_api")
            await self._emit_usage(
                UsageEvent(
                    run_id=ctx.get("run_id", getattr(task, "run_id", None)),
                    kanban_id=ctx.get("kanban_id", getattr(task, "kanban_id", None)),
                    container_id=ctx.get("container_id", getattr(container, "container_id", None)),
                    provider="groq" if is_groq else container.provider,
                    model=container.model,
                    cost_tier=cost_tier,
                    duration_ms=duration_ms,
                    input_tokens_est=in_tok,
                    output_tokens_est=out_tok,
                    estimated_cost_usd=estimate_cost_usd(cost_tier, in_tok, out_tok),
                    success=success,
                )
            )
