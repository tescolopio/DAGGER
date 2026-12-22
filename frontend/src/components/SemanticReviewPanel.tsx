import { useEffect, useRef, useState } from 'react';
import { LoaderCircle, RefreshCw, ShieldAlert, Sparkles, XCircle } from 'lucide-react';
import { api } from '../api';
import type {
  RequirementCoverageRecord,
  ReviewRevisionRequirementEvidence,
  ReviewRevisionSprintEvidence,
  ReviewRevisionWorkItemEvidence,
  SemanticReview,
  SemanticReviewDetail,
  SemanticReviewFinding,
} from '../types/project';

type CoverageFilter = 'all' | 'missing' | 'partial' | 'conflicting';

interface TraceabilityRow {
  requirement: ReviewRevisionRequirementEvidence;
  coverage?: RequirementCoverageRecord;
  workItems: ReviewRevisionWorkItemEvidence[];
  epics: ReviewRevisionWorkItemEvidence[];
  sprints: ReviewRevisionSprintEvidence[];
  findings: SemanticReviewFinding[];
}

interface TraceabilityFilters {
  coverage: CoverageFilter;
  blockingFindings: boolean;
  outstandingDecisions: boolean;
  kind: string;
  epic: string;
  sprint: string;
}

const EMPTY_TRACEABILITY_FILTERS: TraceabilityFilters = {
  coverage: 'all',
  blockingFindings: false,
  outstandingDecisions: false,
  kind: 'all',
  epic: 'all',
  sprint: 'all',
};

function formatLabel(value: string): string {
  return value.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, character => character.toUpperCase());
}

function formatTimestamp(value?: string | null): string {
  if (!value) return 'Time unavailable';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function getEpicAncestors(
  workItem: ReviewRevisionWorkItemEvidence,
  workItemsById: Map<string, ReviewRevisionWorkItemEvidence>,
): ReviewRevisionWorkItemEvidence[] {
  const epics: ReviewRevisionWorkItemEvidence[] = [];
  const visited = new Set<string>();
  let current: ReviewRevisionWorkItemEvidence | undefined = workItem;
  while (current && !visited.has(current.work_item_id)) {
    visited.add(current.work_item_id);
    if (current.item_type.toLowerCase() === 'epic') epics.push(current);
    current = current.parent_id ? workItemsById.get(current.parent_id) : undefined;
  }
  return epics;
}

function buildTraceabilityRows(detail: SemanticReviewDetail): TraceabilityRow[] {
  const requirements = detail.evidence?.content.requirements;
  if (!requirements) return [];

  const reviewId = detail.review.review_id;
  const evidenceWorkItems = detail.evidence?.content.work_items;
  const planWorkItems = (evidenceWorkItems ?? []).filter(item => item.in_plan);
  const workItemsById = new Map(planWorkItems.map(item => [item.work_item_id, item]));
  const planSprints = (detail.evidence?.content.sprints ?? []).filter(sprint => sprint.in_plan);
  const findings = detail.findings.filter(finding => finding.review_id === reviewId);
  const coverage = detail.coverage.filter(record => record.review_id === reviewId);

  return requirements.map(requirement => {
    const aliases = new Set([requirement.knowledge_id, requirement.ref_code]);
    const record = coverage.find(
      item => item.requirement_id === requirement.knowledge_id
        && item.requirement_revision === requirement.revision,
    );
    const relatedFindings = findings.filter(finding => aliases.has(finding.requirement_ref));
    const associatedIds = new Set([
      ...(record?.work_item_ids ?? []),
      ...relatedFindings.flatMap(finding => finding.work_item_ids),
    ]);
    const workItems = planWorkItems.filter(item =>
      associatedIds.has(item.work_item_id)
      || item.related_requirements.some(reference => aliases.has(reference)),
    );
    const epicIds = new Set(workItems.flatMap(item =>
      getEpicAncestors(item, workItemsById).map(epic => epic.work_item_id),
    ));
    const itemIds = new Set(workItems.map(item => item.work_item_id));
    const sprints = planSprints.filter(sprint =>
      workItems.some(item => item.sprint_id === sprint.sprint_id)
      || sprint.work_item_ids.some(id => itemIds.has(id)),
    );

    return {
      requirement,
      coverage: record,
      workItems,
      epics: [...epicIds].flatMap(id => {
        const epic = workItemsById.get(id);
        return epic ? [epic] : [];
      }),
      sprints,
      findings: relatedFindings,
    };
  });
}

function isOutstandingDecision(row: TraceabilityRow): boolean {
  return row.coverage?.requires_user_decision === true
    || row.coverage?.semantic_coverage === 'REQUIRES_USER_DECISION'
    || row.findings.some(finding =>
      finding.requires_user_decision === true && finding.resolution_status === 'OPEN',
    );
}

function matchesCoverageFilter(row: TraceabilityRow, filter: CoverageFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'missing') {
    return !row.coverage
      || row.coverage.reference_coverage === 'MISSING'
      || row.coverage.semantic_coverage === 'MISSING_COVERAGE';
  }
  if (filter === 'partial') {
    return row.coverage?.semantic_coverage === 'PARTIAL_COVERAGE'
      || row.coverage?.semantic_coverage === 'INSUFFICIENT_COVERAGE';
  }
  return row.coverage?.semantic_coverage === 'CONFLICTING';
}

export default function SemanticReviewPanel({
  projectId,
  planVersionId,
  onCorrectivePlanCreated,
  onEligibilityChange,
}: {
  projectId: string;
  planVersionId: string;
  onCorrectivePlanCreated?: (planVersionId: string) => void;
  onEligibilityChange?: (eligible: boolean) => void;
}) {
  const [reviews, setReviews] = useState<SemanticReview[]>([]);
  const [selectedReviewId, setSelectedReviewId] = useState('');
  const [detail, setDetail] = useState<SemanticReviewDetail | null>(null);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [historyReload, setHistoryReload] = useState(0);
  const [detailReload, setDetailReload] = useState(0);
  const [traceabilityFilters, setTraceabilityFilters] = useState<TraceabilityFilters>(EMPTY_TRACEABILITY_FILTERS);
  const selectedReviewRef = useRef('');
  const requestKeyRef = useRef('');

  useEffect(() => {
    let active = true;
    setHistoryLoading(true);
    setError('');
    void api.projects.listSemanticReviews(projectId, planVersionId)
      .then(({ reviews: records }) => {
        if (!active) return;
        const ordered = [...records].sort(
          (left, right) => Date.parse(right.created_at) - Date.parse(left.created_at),
        );
        setReviews(ordered);
        const selected = ordered.find(review => review.review_id === selectedReviewRef.current)?.review_id
          ?? ordered[0]?.review_id
          ?? '';
        selectedReviewRef.current = selected;
        setSelectedReviewId(selected);
      })
      .catch(err => {
        if (active) setError(err instanceof Error ? err.message : 'Failed to load semantic review history.');
      })
      .finally(() => {
        if (active) setHistoryLoading(false);
      });
    return () => {
      active = false;
    };
  }, [projectId, planVersionId, historyReload]);

  useEffect(() => {
    if (!selectedReviewId) {
      setDetail(null);
      setDetailLoading(false);
      return;
    }

    let active = true;
    setDetail(current => current?.review.review_id === selectedReviewId ? current : null);
    setDetailLoading(true);
    void api.projects.getSemanticReview(projectId, selectedReviewId)
      .then(result => {
        if (active) {
          setDetail(result);
          setReviews(records => records.map(review =>
            review.review_id === result.review.review_id ? result.review : review,
          ));
        }
      })
      .catch(err => {
        if (active) setError(err instanceof Error ? err.message : 'Failed to load semantic review details.');
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [projectId, selectedReviewId, detailReload]);

  useEffect(() => {
    onEligibilityChange?.(Boolean(detail?.approval_eligible));
  }, [detail?.approval_eligible, onEligibilityChange]);

  useEffect(() => {
    const reviewPending =
      detail?.review.status === 'PENDING' || detail?.review.status === 'IN_PROGRESS';
    const correctionPending = ['PENDING', 'IN_PROGRESS', 'RECOVERABLE'].includes(
      detail?.correction_execution?.status ?? '',
    );
    if (!reviewPending && !correctionPending) return;
    const timer = window.setInterval(() => {
      setHistoryReload(value => value + 1);
      setDetailReload(value => value + 1);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [detail?.review.status, detail?.correction_execution?.status, selectedReviewId]);

  const handleRequestReview = async () => {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      requestKeyRef.current ||= newIdempotencyKey();
      const { review } = await api.projects.requestSemanticReview(
        projectId,
        planVersionId,
        requestKeyRef.current,
      );
      requestKeyRef.current = '';
      selectedReviewRef.current = review.review_id;
      setSelectedReviewId(review.review_id);
      setHistoryReload(value => value + 1);
      setNotice(`Review request accepted · ${formatLabel(review.status)}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to request a semantic review.');
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async () => {
    if (!detail) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { review } = await api.projects.cancelSemanticReview(projectId, detail.review.review_id);
      setNotice(`Review ${formatLabel(review.status).toLowerCase()}.`);
      setHistoryReload(value => value + 1);
      setDetailReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to cancel the semantic review.');
    } finally {
      setBusy(false);
    }
  };

  const handleCreateCorrectivePlan = async (resumeUncertain = false, retryFailed = false) => {
    if (!activeReview || activeReview.outcome !== 'CORRECTIONS_REQUIRED') return;
    if (
      resumeUncertain
      && !window.confirm(
        'The provider may have completed the previous request. Retrying can repeat subscription usage. Resume this correction anyway?',
      )
    ) return;
    if (
      retryFailed
      && !window.confirm(
        'The previous correction failed before producing a draft. Retry with the remaining correction attempt budget?',
      )
    ) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { plan, correction } = await api.projects.createCorrectivePlan(
        projectId,
        activeReview.review_id,
        resumeUncertain,
        retryFailed,
      );
      if (!plan) {
        setNotice(
          `Corrective workflow ${formatLabel(correction.status).toLowerCase()}. Refresh to inspect its recovery status.`,
        );
        setDetailReload(value => value + 1);
        return;
      }
      setNotice(`Corrective draft ${plan.version_number} created. It is not approved; request an independent review.`);
      setHistoryReload(value => value + 1);
      setDetailReload(value => value + 1);
      onCorrectivePlanCreated?.(plan.plan_version_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create a corrective draft.');
    } finally {
      setBusy(false);
    }
  };

  const handleRefresh = () => {
    setError('');
    setNotice('');
    setHistoryReload(value => value + 1);
    setDetailReload(value => value + 1);
  };

  const selectReview = (reviewId: string) => {
    selectedReviewRef.current = reviewId;
    setSelectedReviewId(reviewId);
  };

  const activeReview = detail?.review;
  const canCancel = activeReview?.status === 'PENDING' || activeReview?.status === 'IN_PROGRESS';
  const reviewFindings = detail?.findings.filter(finding => finding.review_id === activeReview?.review_id) ?? [];
  const traceabilityRows = detail ? buildTraceabilityRows(detail) : [];
  const evidenceContent = detail?.evidence?.content;
  const hasRequirementEvidence = Array.isArray(evidenceContent?.requirements);
  const hasWorkItemEvidence = Array.isArray(evidenceContent?.work_items);
  const hasSprintEvidence = Array.isArray(evidenceContent?.sprints);
  const evidenceEpics = (evidenceContent?.work_items ?? []).filter(
    item => item.in_plan && item.item_type.toLowerCase() === 'epic',
  );
  const evidenceSprints = (evidenceContent?.sprints ?? []).filter(sprint => sprint.in_plan);
  const filteredTraceabilityRows = traceabilityRows.filter(row =>
    matchesCoverageFilter(row, traceabilityFilters.coverage)
    && (!traceabilityFilters.blockingFindings
      || row.findings.some(finding => finding.blocking === true && finding.resolution_status === 'OPEN'))
    && (!traceabilityFilters.outstandingDecisions || isOutstandingDecision(row))
    && (traceabilityFilters.kind === 'all' || row.requirement.kind === traceabilityFilters.kind)
    && (traceabilityFilters.epic === 'all'
      || row.epics.some(epic => epic.work_item_id === traceabilityFilters.epic))
    && (traceabilityFilters.sprint === 'all'
      || row.sprints.some(sprint => sprint.sprint_id === traceabilityFilters.sprint)),
  );

  useEffect(() => {
    setTraceabilityFilters(EMPTY_TRACEABILITY_FILTERS);
  }, [activeReview?.review_id]);

  return (
    <section className="panel" aria-labelledby="semantic-review-heading" style={{ padding: 16, display: 'grid', gap: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h3 id="semantic-review-heading" style={{ fontSize: 14, margin: 0 }}>Semantic Review</h3>
          <p style={{ color: '#9c9eab', fontSize: 12, margin: '4px 0 0' }}>
            Independent requirement coverage and plan findings.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="secondary-button" onClick={handleRefresh} disabled={busy || historyLoading}>
            <RefreshCw size={14} /> Refresh
          </button>
          <button type="button" className="primary-button" onClick={() => void handleRequestReview()} disabled={busy}>
            {busy ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}
            Request Review
          </button>
          {activeReview?.status === 'COMPLETED'
            && activeReview.outcome === 'CORRECTIONS_REQUIRED'
            && detail?.fresh
            && !detail.correction_execution
            && <button type="button" className="secondary-button" onClick={() => void handleCreateCorrectivePlan()} disabled={busy}>
              {busy ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}
              Generate Corrective Draft
            </button>}
          {detail?.correction_execution?.status === 'INTERRUPTED'
            && <button
              type="button"
              className="secondary-button"
              onClick={() => void handleCreateCorrectivePlan(true)}
              disabled={busy}
            >
              {busy ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
              Resume Uncertain Correction
            </button>}
          {detail?.correction_execution?.status === 'FAILED'
            && detail.correction_execution.attempt_count < detail.correction_execution.attempt_budget
            && <button
              type="button"
              className="secondary-button"
              onClick={() => void handleCreateCorrectivePlan(false, true)}
              disabled={busy}
            >
              {busy ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
              Retry Failed Correction
            </button>}
        </div>
      </div>

      {error && <div className="error-banner" role="alert" style={{ margin: 0 }}>{error}</div>}
      {notice && <p role="status" aria-live="polite" style={{ color: '#6ee7b7', fontSize: 12, margin: 0 }}>{notice}</p>}
      {detail?.correction_execution && (
        <p role="status" aria-live="polite" style={{ color: '#fcd34d', fontSize: 11, margin: 0 }}>
          Corrective workflow: {formatLabel(detail.correction_execution.status)} · attempts{' '}
          {detail.correction_execution.attempt_count}/{detail.correction_execution.attempt_budget}
          {detail.correction_execution.failure_reason
            ? ` · ${detail.correction_execution.failure_reason}`
            : ''}
        </p>
      )}

      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <label htmlFor={`semantic-review-history-${planVersionId}`} style={{ fontSize: 12, margin: 0 }}>
          Review history
        </label>
        <select
          id={`semantic-review-history-${planVersionId}`}
          value={selectedReviewId}
          onChange={event => selectReview(event.target.value)}
          disabled={historyLoading || reviews.length === 0}
          style={{ minWidth: 240, maxWidth: '100%' }}
        >
          {reviews.length === 0 && <option value="">No reviews yet</option>}
          {reviews.map(review => {
            const displayed = detail?.review.review_id === review.review_id ? detail.review : review;
            return (
              <option key={review.review_id} value={review.review_id}>
                {formatLabel(displayed.status)} · {formatLabel(displayed.outcome)} · {formatTimestamp(displayed.created_at)}
              </option>
            );
          })}
        </select>
        {canCancel && (
          <button type="button" className="secondary-button" onClick={() => void handleCancel()} disabled={busy}>
            {busy ? <LoaderCircle size={14} className="spin" /> : <XCircle size={14} />}
            Cancel Review
          </button>
        )}
      </div>

      {historyLoading && (
        <p role="status" style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#9c9eab', fontSize: 12, margin: 0 }}>
          <LoaderCircle size={14} className="spin" /> Loading review history…
        </p>
      )}
      {!historyLoading && reviews.length === 0 && (
        <p style={{ color: '#9c9eab', fontSize: 12, margin: 0 }}>
          No semantic reviews exist for this plan version. Request one to evaluate requirement traceability.
        </p>
      )}

      {detailLoading && (
        <p role="status" style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#9c9eab', fontSize: 12, margin: 0 }}>
          <LoaderCircle size={14} className="spin" /> Loading review findings and coverage…
        </p>
      )}

      {activeReview && detail && (
        <>
          <div
            role="status"
            aria-live="polite"
            style={{
              display: 'flex',
              alignItems: 'flex-start',
              gap: 8,
              padding: 10,
              borderRadius: 7,
              border: `1px solid ${detail.fresh && detail.approval_eligible ? 'rgba(16, 185, 129, 0.4)' : 'rgba(245, 158, 11, 0.4)'}`,
              background: detail.fresh && detail.approval_eligible ? 'rgba(16, 185, 129, 0.08)' : 'rgba(245, 158, 11, 0.08)',
              color: detail.fresh && detail.approval_eligible ? '#6ee7b7' : '#fcd34d',
              fontSize: 12,
            }}
          >
            <ShieldAlert size={15} aria-hidden="true" />
            <span>
              {!detail.fresh
                ? 'This review is not fresh for the current plan and requirements and cannot support AI-plan approval.'
                : detail.approval_eligible
                  ? 'Backend reports this fresh review as approval-eligible. This is eligibility only, not plan approval.'
                  : 'AI-plan approval remains disabled until every governance gate is verified.'}
            </span>
          </div>
          {!detail.approval_eligible && (detail.approval_eligibility?.blocking_reasons ?? []).length > 0 && (
            <ul style={{ margin: 0, paddingLeft: 24, color: '#fcd34d', fontSize: 11 }}>
              {detail.approval_eligibility?.blocking_reasons.map(reason => <li key={reason}>{reason}</li>)}
            </ul>
          )}

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, color: '#b8bac4', fontSize: 11 }}>
            <span className="pill">{formatLabel(activeReview.status)}</span>
            <span className="pill">Outcome: {formatLabel(activeReview.outcome)}</span>
            <span className="pill">Independence: {formatLabel(activeReview.independence)}</span>
            <span className="pill">Assurance: {activeReview.achieved_assurance} / Required {activeReview.required_assurance}</span>
            <span className="pill">Model identity: {formatLabel(activeReview.reviewer_model_identity_confidence)}</span>
            <span className="pill">Provider isolation: {formatLabel(activeReview.provider_isolation_status)}</span>
            <span className="pill">{detail.fresh ? 'Fresh' : 'Stale / provisional'}</span>
            {activeReview.reviewer_provider && (
              <span className="pill">
                Reviewer: {activeReview.reviewer_provider}{activeReview.reviewer_model ? ` / ${activeReview.reviewer_model}` : ''}
              </span>
            )}
          </div>
          <p style={{ color: '#9c9eab', fontSize: 11, margin: 0 }}>
            Independence reflects recorded provider and model identifiers; the underlying model family is not independently verified.
          </p>
          {activeReview.invalidation_reason && (
            <p style={{ color: '#fcd34d', fontSize: 12, margin: 0 }}>
              Invalidation: {activeReview.invalidation_reason}
            </p>
          )}

          <section aria-labelledby="semantic-findings-heading">
            <h4 id="semantic-findings-heading" style={{ fontSize: 12, margin: '0 0 7px' }}>
              Findings ({reviewFindings.length}) · review outcome: {formatLabel(activeReview.outcome)}
            </h4>
            {reviewFindings.length === 0 ? (
              <p style={{ color: '#9c9eab', fontSize: 12, margin: 0 }}>No findings were returned for this review.</p>
            ) : (
              <div style={{ display: 'grid', gap: 7 }}>
                {reviewFindings.map(finding => (
                  <article key={finding.finding_id} style={{ padding: 9, borderRadius: 7, background: '#15161c', border: '1px solid #2b2d35' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', fontSize: 11 }}>
                      <strong>{finding.requirement_ref} · {formatLabel(finding.category)}</strong>
                      <span>
                        {formatLabel(finding.severity)} · {formatLabel(finding.resolution_status)}
                        {finding.blocking === undefined ? ' · blocking status unavailable' : finding.blocking ? ' · blocking' : ' · non-blocking'}
                        {finding.requires_user_decision ? ' · decision needed' : ''}
                      </span>
                    </div>
                    <p style={{ color: '#b8bac4', fontSize: 12, lineHeight: 1.45, margin: '6px 0' }}>{finding.description}</p>
                    {finding.rationale && <p style={{ color: '#9c9eab', fontSize: 11, margin: '4px 0' }}>Rationale: {finding.rationale}</p>}
                    {finding.corrective_action && <p style={{ color: '#c4b5fd', fontSize: 11, margin: '4px 0' }}>Suggested action: {finding.corrective_action}</p>}
                  </article>
                ))}
              </div>
            )}
          </section>

          <section aria-labelledby="semantic-coverage-heading" style={{ display: 'grid', gap: 10 }}>
            <div>
              <h4 id="semantic-coverage-heading" style={{ fontSize: 13, margin: '0 0 4px' }}>
                Requirements traceability
              </h4>
              <p style={{ color: '#9c9eab', fontSize: 11, margin: 0 }}>
                Historical snapshot · plan revision {detail.evidence?.plan_revision ?? 'unavailable'}.
                {' '}Only evidence captured for this review is used; current project records are not substituted.
              </p>
            </div>

            {!detail.evidence && (
              <p role="status" style={{ color: '#fcd34d', fontSize: 12, margin: 0 }}>
                Revision-bound evidence is unavailable for this review. Requirement, work item, epic, and sprint traceability cannot be shown.
              </p>
            )}
            {detail.evidence && !hasRequirementEvidence && (
              <p role="status" style={{ color: '#fcd34d', fontSize: 12, margin: 0 }}>
                The review evidence does not include a captured requirements list. No current requirements are substituted.
              </p>
            )}
            {hasRequirementEvidence && traceabilityRows.length === 0 && (
              <p style={{ color: '#9c9eab', fontSize: 12, margin: 0 }}>
                No requirements were captured in this review's revision-bound evidence.
              </p>
            )}
            {detail.evidence && !hasWorkItemEvidence && (
              <p role="status" style={{ color: '#fcd34d', fontSize: 11, margin: 0 }}>
                Revision-bound work item data is unavailable; work references, titles, and epic associations cannot be shown.
              </p>
            )}
            {detail.evidence && !hasSprintEvidence && (
              <p role="status" style={{ color: '#fcd34d', fontSize: 11, margin: 0 }}>
                Revision-bound sprint data is unavailable; sprint associations cannot be shown.
              </p>
            )}

            {hasRequirementEvidence && traceabilityRows.length > 0 && (
              <>
                <div style={{ display: 'flex', alignItems: 'end', flexWrap: 'wrap', gap: 8 }}>
                  <label htmlFor={`trace-coverage-${activeReview.review_id}`} style={{ fontSize: 11, margin: 0 }}>
                    Coverage
                    <select
                      id={`trace-coverage-${activeReview.review_id}`}
                      value={traceabilityFilters.coverage}
                      onChange={event => setTraceabilityFilters(filters => ({
                        ...filters,
                        coverage: event.target.value as CoverageFilter,
                      }))}
                      style={{ display: 'block', marginTop: 4 }}
                    >
                      <option value="all">All coverage states</option>
                      <option value="missing">Missing / no record</option>
                      <option value="partial">Partial / insufficient</option>
                      <option value="conflicting">Conflicting</option>
                    </select>
                  </label>
                  <label htmlFor={`trace-kind-${activeReview.review_id}`} style={{ fontSize: 11, margin: 0 }}>
                    Requirement kind
                    <select
                      id={`trace-kind-${activeReview.review_id}`}
                      value={traceabilityFilters.kind}
                      onChange={event => setTraceabilityFilters(filters => ({ ...filters, kind: event.target.value }))}
                      style={{ display: 'block', marginTop: 4 }}
                    >
                      <option value="all">All kinds</option>
                      {[...new Set(traceabilityRows.map(row => row.requirement.kind))].sort().map(kind => (
                        <option key={kind} value={kind}>{formatLabel(kind)}</option>
                      ))}
                    </select>
                  </label>
                  <label htmlFor={`trace-epic-${activeReview.review_id}`} style={{ fontSize: 11, margin: 0 }}>
                    Epic
                    <select
                      id={`trace-epic-${activeReview.review_id}`}
                      value={traceabilityFilters.epic}
                      onChange={event => setTraceabilityFilters(filters => ({ ...filters, epic: event.target.value }))}
                      disabled={!hasWorkItemEvidence || evidenceEpics.length === 0}
                      style={{ display: 'block', marginTop: 4 }}
                    >
                      <option value="all">All epics</option>
                      {evidenceEpics.map(epic => (
                        <option key={epic.work_item_id} value={epic.work_item_id}>{epic.ref_code} · {epic.title}</option>
                      ))}
                    </select>
                  </label>
                  <label htmlFor={`trace-sprint-${activeReview.review_id}`} style={{ fontSize: 11, margin: 0 }}>
                    Sprint
                    <select
                      id={`trace-sprint-${activeReview.review_id}`}
                      value={traceabilityFilters.sprint}
                      onChange={event => setTraceabilityFilters(filters => ({ ...filters, sprint: event.target.value }))}
                      disabled={!hasSprintEvidence || evidenceSprints.length === 0}
                      style={{ display: 'block', marginTop: 4 }}
                    >
                      <option value="all">All sprints</option>
                      {evidenceSprints.map(sprint => (
                        <option key={sprint.sprint_id} value={sprint.sprint_id}>
                          Sprint {sprint.sequence_number} · {sprint.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, margin: '0 2px 6px' }}>
                    <input
                      type="checkbox"
                      checked={traceabilityFilters.blockingFindings}
                      onChange={event => setTraceabilityFilters(filters => ({
                        ...filters,
                        blockingFindings: event.target.checked,
                      }))}
                    />
                    Open blocking findings
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, margin: '0 2px 6px' }}>
                    <input
                      type="checkbox"
                      checked={traceabilityFilters.outstandingDecisions}
                      onChange={event => setTraceabilityFilters(filters => ({
                        ...filters,
                        outstandingDecisions: event.target.checked,
                      }))}
                    />
                    Outstanding decision needed
                  </label>
                  <button
                    type="button"
                    className="secondary-button"
                    onClick={() => setTraceabilityFilters(EMPTY_TRACEABILITY_FILTERS)}
                    disabled={Object.entries(traceabilityFilters).every(([key, value]) =>
                      value === EMPTY_TRACEABILITY_FILTERS[key as keyof TraceabilityFilters],
                    )}
                  >
                    Reset filters
                  </button>
                </div>
                <p style={{ color: '#9c9eab', fontSize: 10, margin: '-5px 0 0' }}>
                  Decision filtering uses only review-bound coverage and finding signals; it does not query current decision records.
                </p>

                <p role="status" aria-live="polite" style={{ color: '#9c9eab', fontSize: 11, margin: 0 }}>
                  Showing {filteredTraceabilityRows.length} of {traceabilityRows.length} captured requirements.
                </p>
                {filteredTraceabilityRows.length === 0 ? (
                  <p style={{ color: '#9c9eab', fontSize: 12, margin: 0 }}>
                    No captured requirements match these filters.
                  </p>
                ) : (
                  <div style={{ display: 'grid', gap: 8 }}>
                    {filteredTraceabilityRows.map(row => (
                      <article
                        key={`${row.requirement.knowledge_id}-${row.requirement.revision}`}
                        style={{ padding: 11, borderRadius: 7, background: '#15161c', border: '1px solid #2b2d35', display: 'grid', gap: 8 }}
                      >
                        <div>
                          <strong style={{ fontSize: 12 }}>
                            {row.requirement.ref_code} · {row.requirement.title}
                          </strong>
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginTop: 5 }}>
                            <span className="pill">Kind: {formatLabel(row.requirement.kind)}</span>
                            <span className="pill">Requirement revision: {row.requirement.revision}</span>
                            {row.requirement.mvp && <span className="pill">MVP</span>}
                            <span className="pill">Review outcome: {formatLabel(activeReview.outcome)}</span>
                          </div>
                          {row.requirement.description && (
                            <p style={{ color: '#b8bac4', fontSize: 11, lineHeight: 1.45, margin: '6px 0 0' }}>
                              {row.requirement.description}
                            </p>
                          )}
                        </div>

                        <div>
                          <strong style={{ fontSize: 11 }}>Coverage</strong>
                          {row.coverage ? (
                            <>
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginTop: 5 }}>
                                <span className="pill">Reference: {formatLabel(row.coverage.reference_coverage)}</span>
                                <span className="pill">Semantic: {formatLabel(row.coverage.semantic_coverage)}</span>
                                <span className="pill">Implementation: {formatLabel(row.coverage.implementation_status)}</span>
                                <span className="pill">Verification: {formatLabel(row.coverage.verification_status)}</span>
                                <span className="pill">Acceptance: {formatLabel(row.coverage.acceptance_status)}</span>
                                {row.coverage.assessment_severity && (
                                  <span className="pill">Assessment: {formatLabel(row.coverage.assessment_severity)}</span>
                                )}
                                {row.coverage.requires_user_decision && <span className="pill">Decision needed</span>}
                              </div>
                              {row.coverage.assessment_rationale && (
                                <p style={{ color: '#9c9eab', fontSize: 11, margin: '5px 0 0' }}>
                                  Assessment: {row.coverage.assessment_rationale}
                                </p>
                              )}
                            </>
                          ) : (
                            <p style={{ color: '#fcd34d', fontSize: 11, margin: '4px 0 0' }}>
                              No coverage record exists for this captured requirement revision.
                            </p>
                          )}
                        </div>

                        <div>
                          <strong style={{ fontSize: 11 }}>Associated work items</strong>
                          {!hasWorkItemEvidence ? (
                            <p style={{ color: '#fcd34d', fontSize: 11, margin: '4px 0 0' }}>
                              Work item details are unavailable in this review's evidence.
                            </p>
                          ) : row.workItems.length === 0 ? (
                            <p style={{ color: '#9c9eab', fontSize: 11, margin: '4px 0 0' }}>
                              No in-plan work items were linked to this requirement in the captured evidence.
                            </p>
                          ) : (
                            <ul style={{ color: '#b8bac4', fontSize: 11, margin: '4px 0 0', paddingLeft: 17 }}>
                              {row.workItems.map(item => (
                                <li key={item.work_item_id}>
                                  <strong>{item.ref_code}</strong> · {item.title} ({formatLabel(item.item_type)})
                                </li>
                              ))}
                            </ul>
                          )}
                          {row.epics.length > 0 && (
                            <p style={{ color: '#b8bac4', fontSize: 11, margin: '4px 0 0' }}>
                              Epic: {row.epics.map(epic => `${epic.ref_code} · ${epic.title}`).join('; ')}
                            </p>
                          )}
                          {row.sprints.length > 0 && (
                            <p style={{ color: '#b8bac4', fontSize: 11, margin: '4px 0 0' }}>
                              Sprint: {row.sprints.map(sprint => `Sprint ${sprint.sequence_number} · ${sprint.name}`).join('; ')}
                            </p>
                          )}
                          {hasSprintEvidence && row.sprints.length === 0 && row.workItems.length > 0 && (
                            <p style={{ color: '#9c9eab', fontSize: 11, margin: '4px 0 0' }}>
                              {row.workItems.some(item => item.sprint_id)
                                ? 'A sprint ID is captured, but its sprint details are unavailable in this review evidence.'
                                : 'No sprint association was captured for these linked work items.'}
                            </p>
                          )}
                        </div>

                        <div>
                          <strong style={{ fontSize: 11 }}>Relevant findings ({row.findings.length})</strong>
                          {row.findings.length === 0 ? (
                            <p style={{ color: '#9c9eab', fontSize: 11, margin: '4px 0 0' }}>
                              No review findings reference this requirement.
                            </p>
                          ) : (
                            <ul style={{ color: '#b8bac4', fontSize: 11, margin: '4px 0 0', paddingLeft: 17 }}>
                              {row.findings.map(finding => (
                                <li key={finding.finding_id}>
                                  {formatLabel(finding.severity)} · {formatLabel(finding.category)} · {formatLabel(finding.resolution_status)}
                                  {finding.blocking === true ? ' · blocking' : finding.blocking === false ? ' · non-blocking' : ' · blocking status unavailable'}
                                  {finding.requires_user_decision ? ' · decision needed' : ''}
                                  {' — '}{finding.description}
                                </li>
                              ))}
                            </ul>
                          )}
                          {isOutstandingDecision(row) && (
                            <p style={{ color: '#fcd34d', fontSize: 11, margin: '4px 0 0' }}>
                              Review evidence indicates a user decision is still needed; no separate current decision record is inferred.
                            </p>
                          )}
                        </div>
                      </article>
                    ))}
                  </div>
                )}
              </>
            )}
          </section>
        </>
      )}
    </section>
  );
}
