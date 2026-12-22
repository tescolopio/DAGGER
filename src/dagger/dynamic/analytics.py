"""Phase 8: Performance Analytics & Validated Quality Scoring."""

from __future__ import annotations

import inspect
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from dagger.db import DatabaseManager
from dagger.dynamic.models import (
    AssignmentOutcomeRecord,
    DataConfidence,
    ModelCapabilityProfile,
    PerformanceSummary,
)


class PerformanceAnalytics:
    """Tracks assignment outcomes and computes validated, non-speed-biased quality scores."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def compute_validated_score(
        self,
        outcome: AssignmentOutcomeRecord,
        *,
        independently_validated: bool = False,
        acceptance_status: str = "accepted",
        defects_identified: int = 0,
        retry_count: int = 0,
        review_result: str | None = None,
        human_intervention: bool = False,
    ) -> float:
        """Compute a validated quality score that never rewards speed or self-reported success alone.

        - Requires ``independently_validated=True`` and ``acceptance_status == "accepted"`` for high scores.
        - Self-reported-only success is capped at <= 0.45.
        - Defects, retries, failed reviews, and human intervention reduce the score proportionally.
        """
        if not outcome.success or acceptance_status in ("rejected", "failed"):
            base = 0.15 if outcome.success else 0.0
        elif independently_validated and acceptance_status == "accepted":
            raw_q = outcome.quality_score if outcome.quality_score is not None else 0.90
            base = 0.85 + 0.15 * max(0.0, min(1.0, raw_q))
        else:
            # Self-reported or unvalidated success is strictly capped at 0.45
            raw_q = outcome.quality_score if outcome.quality_score is not None else 0.50
            base = min(0.45, 0.35 + 0.10 * max(0.0, min(1.0, raw_q)))

        penalty = 0.0
        penalty += max(0, defects_identified) * 0.12
        penalty += max(0, retry_count) * 0.08
        if review_result in ("changes_requested", "rejected", "failed"):
            penalty += 0.20
        if human_intervention:
            penalty += 0.15

        score = max(0.0, min(1.0, base - penalty))
        return round(score, 4)

    async def record_outcome(
        self,
        outcome: AssignmentOutcomeRecord,
        capability_refiner: Callable[[AssignmentOutcomeRecord], Any] | None = None,
        *,
        independently_validated: bool = False,
        acceptance_status: str = "accepted",
        defects_identified: int = 0,
        retry_count: int = 0,
        review_result: str | None = None,
        human_intervention: bool = False,
        reassignment_reason: str | None = None,
    ) -> AssignmentOutcomeRecord:
        """Persist an assignment outcome with its validated quality score and optionally refine capabilities."""
        validated_score = self.compute_validated_score(
            outcome,
            independently_validated=independently_validated,
            acceptance_status=acceptance_status,
            defects_identified=defects_identified,
            retry_count=retry_count,
            review_result=review_result,
            human_intervention=human_intervention,
        )
        updated = outcome.model_copy(update={"quality_score": validated_score})
        await self.db.record_performance_outcome(updated)

        if capability_refiner is not None:
            res = capability_refiner(updated)
            if inspect.isawaitable(res):
                await res

        return updated

    async def get_historical_performance(
        self,
        provider_id: str | None = None,
        model_id: str | None = None,
        role: str | None = None,
        task_category: str | None = None,
    ) -> list[PerformanceSummary]:
        """Aggregate historical performance summaries grouped by (profile_key, role)."""
        profile_key = (
            ModelCapabilityProfile.make_key(provider_id, model_id)
            if provider_id and model_id
            else None
        )
        outcomes = await self.db.list_performance_outcomes(
            profile_key=profile_key,
            role=role,
        )

        grouped: dict[tuple[str, str], list[AssignmentOutcomeRecord]] = defaultdict(list)
        for item in outcomes:
            if provider_id and item.provider_id != provider_id:
                continue
            if model_id and item.model_id != model_id:
                continue
            if role and item.role != role:
                continue
            grouped[(item.profile_key, item.role)].append(item)

        summaries: list[PerformanceSummary] = []
        for (pkey, r), items in grouped.items():
            total = len(items)
            successes = sum(1 for x in items if x.success)
            avg_lat = sum(x.latency_ms for x in items) / total
            total_cost = sum(x.estimated_cost_usd for x in items)
            scores = [x.quality_score for x in items if x.quality_score is not None]
            avg_q = round(sum(scores) / len(scores), 4) if scores else None
            summaries.append(
                PerformanceSummary(
                    profile_key=pkey,
                    role=r,
                    total_runs=total,
                    success_count=successes,
                    success_rate=round(successes / total, 4),
                    avg_latency_ms=round(avg_lat, 2),
                    avg_quality_score=avg_q,
                    total_cost_usd=round(total_cost, 6),
                )
            )
        return summaries

    async def get_model_reliability_score(
        self,
        provider_id: str,
        model_id: str,
        role: str | None = None,
    ) -> tuple[float, DataConfidence, int]:
        """Return (reliability_score, confidence, sample_count) for the Dynamic Assignment Engine."""
        profile_key = ModelCapabilityProfile.make_key(provider_id, model_id)
        outcomes = await self.db.list_performance_outcomes(
            profile_key=profile_key,
            role=role,
        )
        sample_count = len(outcomes)
        if sample_count == 0:
            return (0.5, "unknown", 0)

        scores = [
            x.quality_score if x.quality_score is not None else (0.45 if x.success else 0.0)
            for x in outcomes
        ]
        avg_score = round(sum(scores) / sample_count, 4)
        confidence: DataConfidence = "verified" if sample_count >= 5 else "estimated"
        return (avg_score, confidence, sample_count)

    async def compare_models(
        self,
        role: str | None = None,
        task_category: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return a ranked comparison table of models sorted by validated quality score."""
        summaries = await self.get_historical_performance(role=role, task_category=task_category)
        ranked = sorted(
            summaries,
            key=lambda s: (
                s.avg_quality_score if s.avg_quality_score is not None else 0.0,
                s.success_rate,
                s.total_runs,
            ),
            reverse=True,
        )
        return [
            {
                "rank": idx + 1,
                "profile_key": s.profile_key,
                "role": s.role,
                "total_runs": s.total_runs,
                "success_rate": s.success_rate,
                "avg_quality_score": s.avg_quality_score,
                "avg_latency_ms": s.avg_latency_ms,
                "total_cost_usd": s.total_cost_usd,
            }
            for idx, s in enumerate(ranked)
        ]
