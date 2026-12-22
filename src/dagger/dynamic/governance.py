"""Security, secret redaction, and governance guardrails for dynamic orchestration."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from dagger.dynamic.models import GovernanceAuditEvent, ProjectProviderPolicy
from dagger.schema import CostTier

if TYPE_CHECKING:
    from dagger.db import DatabaseManager

_REDACTED = "[REDACTED]"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9\-_]{10,}"),
    re.compile(r"sk-[A-Za-z0-9\-_]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"gho_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    re.compile(r"tvly-[A-Za-z0-9\-_]{16,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"eyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(
        r"([A-Z0-9_]*(?:API_KEY|SECRET|PASSWORD|CREDENTIAL)[A-Z0-9_]*\s*[=:]\s*)([^\s,;\"']+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"([A-Z0-9_]*TOKEN[A-Z0-9_]*\s*=\s*)([^\s,;\"']+)",
        re.IGNORECASE,
    ),
)

_SENSITIVE_KEY_RE = re.compile(
    r"(?:api_key|secret|token|password|credential|authorization)", re.IGNORECASE
)

_DATA_CLASSIFICATION_RANK: dict[str, int] = {
    "public": 0,
    "internal": 1,
    "confidential": 2,
    "restricted": 3,
}


def redact_secrets(value: Any) -> Any:
    """Recursively scrub API keys, bearer tokens, and secret env patterns."""
    if isinstance(value, str):
        scrubbed = value
        for pattern in _SECRET_PATTERNS:
            if pattern.groups >= 2:
                scrubbed = pattern.sub(rf"\1{_REDACTED}", scrubbed)
            else:
                scrubbed = pattern.sub(_REDACTED, scrubbed)
        return scrubbed
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and _SENSITIVE_KEY_RE.search(k) and isinstance(v, str) and v:
                result[k] = _REDACTED
            else:
                result[k] = redact_secrets(v)
        return result
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_secrets(item) for item in value)
    return value


class GovernanceGuard:
    """Enforces project provider policies, explicit paid-consumption gating, and audit logging."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    async def is_provider_authorized(
        self,
        project_id: str,
        provider_id: str,
        cost_tier: CostTier,
        data_classification: str = "internal",
    ) -> tuple[bool, str]:
        policy = await self.db.get_project_provider_policy(project_id)
        if policy is None:
            if cost_tier == "metered_api":
                return False, "Paid metered_api consumption requires explicit authorization"
            return True, "Default policy allows non-metered provider"

        if provider_id in policy.blocked_providers:
            return False, f"Provider '{provider_id}' is blocked for project '{project_id}'"

        if policy.allowed_providers and provider_id not in policy.allowed_providers:
            return False, f"Provider '{provider_id}' is not in allowed_providers for project '{project_id}'"

        if cost_tier == "metered_api" and not policy.paid_consumption_authorized:
            return False, "Paid metered_api consumption is not authorized for this project"

        if cost_tier not in policy.allowed_cost_tiers:
            return False, f"Cost tier '{cost_tier}' is not allowed for project '{project_id}'"

        if data_classification not in _DATA_CLASSIFICATION_RANK:
            return False, f"Unknown data classification '{data_classification}'"
        req_rank = _DATA_CLASSIFICATION_RANK[data_classification]
        max_rank = _DATA_CLASSIFICATION_RANK.get(policy.data_classification_max, 1)
        if req_rank > max_rank:
            return (
                False,
                f"Data classification '{data_classification}' exceeds project max '{policy.data_classification_max}'",
            )

        return True, "Authorized"

    async def authorize_paid_consumption(
        self,
        project_id: str,
        authorized_by: str,
        max_usd: float,
        reason: str,
    ) -> ProjectProviderPolicy:
        existing = await self.db.get_project_provider_policy(project_id)
        if existing is None:
            allowed_tiers: list[CostTier] = ["flat_subscription", "local_free", "metered_api"]
            policy = ProjectProviderPolicy(
                project_id=project_id,
                allowed_cost_tiers=allowed_tiers,
                paid_consumption_authorized=True,
                paid_authorized_by=authorized_by,
                paid_max_usd=max_usd,
                paid_reason=redact_secrets(reason),
            )
        else:
            tiers = list(existing.allowed_cost_tiers)
            if "metered_api" not in tiers:
                tiers.append("metered_api")
            policy = existing.model_copy(
                update={
                    "allowed_cost_tiers": tiers,
                    "paid_consumption_authorized": True,
                    "paid_authorized_by": authorized_by,
                    "paid_max_usd": max_usd,
                    "paid_reason": redact_secrets(reason),
                }
            )
        saved = await self.db.upsert_project_provider_policy(policy)
        await self.record_audit_event(
            project_id=project_id,
            actor=authorized_by,
            action="authorize_paid_consumption",
            allowed=True,
            reason=reason,
            details={"max_usd": max_usd},
        )
        return saved

    async def revoke_paid_consumption(
        self,
        project_id: str,
        revoked_by: str,
        reason: str = "",
    ) -> ProjectProviderPolicy:
        existing = await self.db.get_project_provider_policy(project_id)
        if existing is None:
            policy = ProjectProviderPolicy(
                project_id=project_id,
                allowed_cost_tiers=["flat_subscription", "local_free"],
                paid_consumption_authorized=False,
                paid_authorized_by=revoked_by,
                paid_max_usd=0.0,
                paid_reason=redact_secrets(reason),
            )
        else:
            tiers = [t for t in existing.allowed_cost_tiers if t != "metered_api"]
            policy = existing.model_copy(
                update={
                    "allowed_cost_tiers": tiers,
                    "paid_consumption_authorized": False,
                    "paid_reason": redact_secrets(reason),
                }
            )
        saved = await self.db.upsert_project_provider_policy(policy)
        await self.record_audit_event(
            project_id=project_id,
            actor=revoked_by,
            action="revoke_paid_consumption",
            allowed=True,
            reason=reason,
        )
        return saved

    async def is_paid_consumption_allowed(self, project_id: str, provider_id: str) -> bool:
        policy = await self.db.get_project_provider_policy(project_id)
        if policy is None:
            return False
        if not policy.paid_consumption_authorized:
            return False
        if provider_id in policy.blocked_providers:
            return False
        if policy.allowed_providers and provider_id not in policy.allowed_providers:
            return False
        return "metered_api" in policy.allowed_cost_tiers

    async def record_audit_event(
        self,
        *,
        project_id: str,
        actor: str,
        action: str,
        provider_id: str | None = None,
        allowed: bool = True,
        reason: str = "",
        details: dict[str, Any] | None = None,
    ) -> GovernanceAuditEvent:
        event = GovernanceAuditEvent(
            project_id=project_id,
            actor=actor,
            action=action,
            provider_id=provider_id,
            allowed=allowed,
            reason=redact_secrets(reason),
            details=redact_secrets(details or {}),
        )
        return await self.db.append_governance_audit_event(event)

    async def list_audit_events(
        self, project_id: str | None = None, *, limit: int = 200
    ) -> list[GovernanceAuditEvent]:
        return await self.db.list_governance_audit_events(project_id, limit=limit)
