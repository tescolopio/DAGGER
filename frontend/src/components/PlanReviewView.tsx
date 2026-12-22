import { useCallback, useEffect, useState } from 'react';
import {
  CheckCircle2,
  Download,
  Edit3,
  LoaderCircle,
  Lock,
  Play,
  RefreshCw,
  Sparkles,
  UploadCloud,
} from 'lucide-react';
import { api } from '../api';
import type { PlanVersion, ProjectPlanSnapshot, ProjectRecord } from '../types';
import SemanticReviewPanel from './SemanticReviewPanel';

export default function PlanReviewView({
  projectId,
  onPublished,
  onAuthorized,
}: {
  projectId: string;
  onPublished?: () => void;
  onAuthorized?: () => void;
}) {
  const [plans, setPlans] = useState<PlanVersion[]>([]);
  const [project, setProject] = useState<ProjectRecord | null>(null);
  const [selectedId, setSelectedId] = useState<string>('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [expenditureApproved, setExpenditureApproved] = useState(false);
  const [approvalEligible, setApprovalEligible] = useState<boolean | null>(null);
  const [editingDraft, setEditingDraft] = useState(false);
  const [draftSummary, setDraftSummary] = useState('');
  const [draftMvp, setDraftMvp] = useState('');

  const loadPlans = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [list, projectRecord] = await Promise.all([
        api.projects.listPlans(projectId),
        api.projects.getProject(projectId),
      ]);
      setPlans(list);
      setProject(projectRecord);
      if (list.length > 0 && !list.some(p => p.plan_version_id === selectedId)) {
        setSelectedId(list[0].plan_version_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load project plans.');
    } finally {
      setLoading(false);
    }
  }, [projectId, selectedId]);

  useEffect(() => {
    void loadPlans();
  }, [loadPlans]);

  const activePlan = plans.find(p => p.plan_version_id === selectedId) ?? plans[0] ?? null;
  const isDraft = activePlan?.status === 'draft' && !activePlan.immutable;
  const needsIndependentReview = Boolean(
    activePlan?.generation_provenance?.mode === 'AI_DRIVEN'
    || (!activePlan?.generation_provenance && project?.ai_mode === 'AI_DRIVEN'),
  );

  useEffect(() => {
    setApprovalEligible(null);
  }, [activePlan?.plan_version_id]);

  const handleApprovalEligibilityChange = useCallback((eligible: boolean) => {
    setApprovalEligible(eligible);
  }, []);

  const startEdit = () => {
    if (!activePlan) return;
    setDraftSummary(activePlan.snapshot.executive_summary);
    setDraftMvp(activePlan.snapshot.mvp_scope.join('\n'));
    setEditingDraft(true);
  };

  const handleSaveDraft = async () => {
    if (!activePlan) return;
    setBusy(true);
    setError('');
    try {
      const patch: Partial<ProjectPlanSnapshot> = {
        executive_summary: draftSummary.trim(),
        mvp_scope: draftMvp
          .split('\n')
          .map(s => s.trim())
          .filter(Boolean),
      };
      await api.projects.updatePlanDraft(projectId, activePlan.plan_version_id, patch);
      setEditingDraft(false);
      setNotice('Draft plan updated.');
      await loadPlans();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update draft.');
    } finally {
      setBusy(false);
    }
  };

  const handleGenerate = async () => {
    setBusy(true);
    setError('');
    try {
      const created = await api.projects.generatePlan(projectId);
      setSelectedId(created.plan_version_id);
      setNotice(`Generated plan v${created.version_number}.`);
      await loadPlans();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to generate plan.');
    } finally {
      setBusy(false);
    }
  };

  const runAction = async (
    fn: () => Promise<PlanVersion>,
    successMsg: string,
    after?: () => void,
  ) => {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await fn();
      setNotice(successMsg);
      await loadPlans();
      after?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Plan action failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleExport = async () => {
    if (!activePlan) return;
    setBusy(true);
    setError('');
    try {
      const res = await api.projects.exportPlan(projectId, activePlan.plan_version_id);
      const blob = new Blob([res.content], {
        type: res.format === 'json' ? 'application/json' : 'text/markdown',
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `plan-v${activePlan.version_number}.${res.format === 'json' ? 'json' : 'md'}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to export plan.');
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return (
      <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
        <LoaderCircle size={16} className="spin" /> Loading project plans...
      </div>
    );
  }

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="panel" style={{ padding: 16, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <select
            aria-label="Plan version"
            value={activePlan?.plan_version_id ?? ''}
            onChange={e => setSelectedId(e.target.value)}
            disabled={plans.length === 0}
          >
            {plans.map(p => (
              <option key={p.plan_version_id} value={p.plan_version_id}>
                v{p.version_number} · {p.status.toUpperCase()} {p.immutable ? '(Immutable)' : ''}
              </option>
            ))}
          </select>
          {activePlan?.immutable && (
            <span className="pill" style={{ fontSize: 11, color: '#93c5fd' }}>
              <Lock size={11} /> Immutable Version
            </span>
          )}
          {activePlan?.development_authorized && (
            <span className="pill" style={{ fontSize: 11, background: 'rgba(16, 185, 129, 0.16)', color: '#6ee7b7' }}>
              Development Authorized
            </span>
          )}
          {project && (
            <span className="pill" style={{ fontSize: 11 }}>Mode: {project.ai_mode}</span>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="secondary-button" onClick={() => void loadPlans()} disabled={busy}>
            <RefreshCw size={14} /> Refresh
          </button>
          {project?.ai_mode !== 'MANUAL' && (
            <button type="button" className="secondary-button" onClick={() => void handleGenerate()} disabled={busy}>
              <Sparkles size={14} /> Generate New Draft
            </button>
          )}
          {activePlan && (
            <button type="button" className="secondary-button" onClick={() => void handleExport()} disabled={busy}>
              <Download size={14} /> Export
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>Dismiss</button>
        </div>
      )}
      {notice && (
        <div className="panel" style={{ padding: '10px 14px', borderColor: 'rgba(16, 185, 129, 0.4)', color: '#6ee7b7', fontSize: 13 }}>
          {notice}
        </div>
      )}

      {!activePlan ? (
        <div className="panel" style={{ padding: 24, textAlign: 'center' }}>
          <p style={{ color: '#9c9eab', fontSize: 13, marginBottom: 12 }}>
            {project?.ai_mode === 'MANUAL'
              ? 'Manual mode is active. Manage project knowledge, backlog items, releases, and sprints directly.'
              : 'No plan versions generated yet.'}
          </p>
          {project?.ai_mode !== 'MANUAL' && (
            <button type="button" className="primary-button" onClick={() => void handleGenerate()} disabled={busy}>
              <Sparkles size={14} /> Generate Initial Plan
            </button>
          )}
        </div>
      ) : (
        <>
          {/* Governance Action Bar */}
          <div className="panel" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              {Boolean(activePlan.snapshot.expenditure_items?.length) && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, margin: 0 }}>
                  <input
                    type="checkbox"
                    checked={expenditureApproved || Boolean(activePlan.expenditure_approved)}
                    disabled={Boolean(activePlan.expenditure_approved)}
                    onChange={e => setExpenditureApproved(e.target.checked)}
                  />
                  Approve Estimated Incremental Expenditure ({activePlan.snapshot.expenditure_items?.length})
                </label>
              )}
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {isDraft && !editingDraft && (
                <button type="button" className="secondary-button" onClick={startEdit} disabled={busy}>
                  <Edit3 size={14} /> Edit Draft
                </button>
              )}
              {activePlan.status === 'draft' && (
                <button
                  type="button"
                  className="secondary-button"
                  disabled={busy || (needsIndependentReview && approvalEligible !== true)}
                  onClick={() =>
                    void runAction(
                      () =>
                        api.projects.approvePlan(projectId, activePlan.plan_version_id, {
                          expenditure_approved: expenditureApproved,
                        }),
                      'Project plan approved.',
                    )
                  }
                >
                  <CheckCircle2 size={14} /> Approve Project Plan
                </button>
              )}
              {(activePlan.status === 'approved' || activePlan.status === 'published') && (
                <button
                  type="button"
                  className="secondary-button"
                  disabled={busy}
                  onClick={() =>
                    void runAction(
                      () => api.projects.publishBacklog(projectId, activePlan.plan_version_id),
                      'Backlog published.',
                      onPublished,
                    )
                  }
                >
                  <UploadCloud size={14} /> Publish Backlog
                </button>
              )}
              {(activePlan.status === 'approved' || activePlan.status === 'published') && !activePlan.development_authorized && (
                <button
                  type="button"
                  className="secondary-button"
                  disabled={busy}
                  onClick={() =>
                    void runAction(
                      () =>
                        api.projects.authorizeDevelopment(projectId, activePlan.plan_version_id, {
                          expenditure_approved: expenditureApproved,
                        }),
                      'Development execution authorized.',
                      onAuthorized,
                    )
                  }
                >
                  <Play size={14} /> Authorize Development Execution
                </button>
              )}
            </div>
          </div>

          <SemanticReviewPanel
            key={`${projectId}:${activePlan.plan_version_id}`}
            projectId={projectId}
            planVersionId={activePlan.plan_version_id}
            onEligibilityChange={handleApprovalEligibilityChange}
            onCorrectivePlanCreated={planVersionId => {
              setSelectedId(planVersionId);
              void loadPlans();
            }}
          />

          {/* Plan Snapshot Content */}
          <div className="panel" style={{ padding: 18, display: 'grid', gap: 16 }}>
            {activePlan.generation_provenance && (
              <div className="pill" style={{ width: 'fit-content', fontSize: 11 }}>
                {activePlan.generation_provenance.source === 'provider_model'
                  ? `AI_DRIVEN · ${activePlan.generation_provenance.provider_id} / ${activePlan.generation_provenance.model} · ${activePlan.generation_provenance.attempts.at(-1)?.generation_method ?? 'unknown'} · usage ${activePlan.generation_provenance.usage_confidence}`
                  : `${activePlan.generation_provenance.mode} · deterministic template`}
              </div>
            )}
            {editingDraft ? (
              <div style={{ display: 'grid', gap: 10 }}>
                <label>Executive Summary</label>
                <textarea rows={3} value={draftSummary} onChange={e => setDraftSummary(e.target.value)} />
                <label>MVP Scope (one item per line)</label>
                <textarea rows={5} value={draftMvp} onChange={e => setDraftMvp(e.target.value)} />
                <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
                  <button type="button" className="secondary-button" onClick={() => setEditingDraft(false)}>Cancel</button>
                  <button type="button" className="primary-button" onClick={() => void handleSaveDraft()} disabled={busy}>
                    Save Draft
                  </button>
                </div>
              </div>
            ) : (
              <>
                <div>
                  <h3 style={{ fontSize: 15, marginBottom: 6 }}>Executive Summary</h3>
                  <p style={{ fontSize: 13, color: '#b8bac4', lineHeight: 1.5 }}>{activePlan.snapshot.executive_summary}</p>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 14 }}>
                  <div style={{ padding: 12, borderRadius: 8, background: '#15161c', border: '1px solid #2b2d35' }}>
                    <h4 style={{ fontSize: 13, marginBottom: 6 }}>Objectives</h4>
                    <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#9c9eab' }}>
                      {activePlan.snapshot.objectives.map((o, i) => <li key={i}>{o}</li>)}
                    </ul>
                  </div>
                  <div style={{ padding: 12, borderRadius: 8, background: '#15161c', border: '1px solid #2b2d35' }}>
                    <h4 style={{ fontSize: 13, marginBottom: 6 }}>MVP Scope</h4>
                    <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#6ee7b7' }}>
                      {activePlan.snapshot.mvp_scope.map((m, i) => <li key={i}>{m}</li>)}
                    </ul>
                  </div>
                  <div style={{ padding: 12, borderRadius: 8, background: '#15161c', border: '1px solid #2b2d35' }}>
                    <h4 style={{ fontSize: 13, marginBottom: 6 }}>Out of Scope</h4>
                    <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#8d8e9a' }}>
                      {activePlan.snapshot.out_of_scope.map((o, i) => <li key={i}>{o}</li>)}
                    </ul>
                  </div>
                </div>

                <div>
                  <h4 style={{ fontSize: 13, marginBottom: 6 }}>Tech Stack &amp; Architecture</h4>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 8 }}>
                    {activePlan.snapshot.tech_stack.map(t => (
                      <span key={t} className="pill" style={{ fontSize: 11 }}>{t}</span>
                    ))}
                  </div>
                  <p style={{ fontSize: 12, color: '#9c9eab', lineHeight: 1.5 }}>{activePlan.snapshot.architecture_overview}</p>
                </div>

                {activePlan.snapshot.mermaid_diagrams && Object.keys(activePlan.snapshot.mermaid_diagrams).length > 0 && (
                  <div>
                    <h4 style={{ fontSize: 13, marginBottom: 6 }}>Architecture Diagrams (Mermaid)</h4>
                    {Object.entries(activePlan.snapshot.mermaid_diagrams).map(([name, src]) => (
                      <pre
                        key={name}
                        style={{
                          padding: 12,
                          borderRadius: 8,
                          background: '#101116',
                          border: '1px solid #2b2d35',
                          fontSize: 11,
                          overflowX: 'auto',
                          color: '#c4b5fd',
                        }}
                      >
                        {src}
                      </pre>
                    ))}
                  </div>
                )}

                {activePlan.snapshot.tradeoffs && activePlan.snapshot.tradeoffs.length > 0 && (
                  <div>
                    <h4 style={{ fontSize: 13, marginBottom: 6 }}>Architecture Tradeoffs</h4>
                    <div style={{ display: 'grid', gap: 8 }}>
                      {activePlan.snapshot.tradeoffs.map((tr, i) => (
                        <div key={i} style={{ padding: 10, borderRadius: 8, background: '#15161c', border: '1px solid #2b2d35', fontSize: 12 }}>
                          <strong>{tr.topic}:</strong> Chose <span style={{ color: '#c4b5fd' }}>{tr.chosen_option}</span> (vs {tr.alternatives.join(', ')}) — {tr.rationale}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}
