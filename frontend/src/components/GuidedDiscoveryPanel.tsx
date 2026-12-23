import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Edit3,
  HelpCircle,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  Send,
  Sparkles,
} from 'lucide-react';
import { api } from '../api';
import type {
  DiscoveryAnswerDisposition,
  DiscoveryAnswerInput,
  DiscoveryInvalidation,
  DiscoveryQuestion,
  DiscoveryTurn,
  ProjectLifecycleStatus,
  ProjectRecord,
  ReadinessAssessment,
} from '../types';

const LIFECYCLE_STEPS: ProjectLifecycleStatus[] = [
  'Created',
  'Discovery',
  'Awaiting User Input',
  'Requirements Review',
  'Architecture Review',
  'Backlog Generation',
  'Sprint Planning',
  'Awaiting Project Approval',
  'Approved',
  'Completed',
];

export default function GuidedDiscoveryPanel({
  project,
  onProjectUpdated,
  onPlanGenerated,
}: {
  project: ProjectRecord;
  onProjectUpdated?: (project: ProjectRecord) => void;
  onPlanGenerated?: () => void;
}) {
  const [turns, setTurns] = useState<DiscoveryTurn[]>([]);
  const [invalidations, setInvalidations] = useState<DiscoveryInvalidation[]>([]);
  const [readiness, setReadiness] = useState<ReadinessAssessment | null>(null);
  const [draftAnswers, setDraftAnswers] = useState<Record<string, unknown>>({});
  const [dispositions, setDispositions] = useState<Record<string, DiscoveryAnswerDisposition>>({});
  const [editingQuestionId, setEditingQuestionId] = useState<string | null>(null);
  const [userMessage, setUserMessage] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const clearDrafts = (questionIds: string[]) => {
    setDraftAnswers(prev => Object.fromEntries(
      Object.entries(prev).filter(([id]) => !questionIds.includes(id)),
    ));
    setDispositions(prev => Object.fromEntries(
      Object.entries(prev).filter(([id]) => !questionIds.includes(id)),
    ));
  };

  const setAnswer = (questionId: string, value: unknown) => {
    setDraftAnswers(prev => ({ ...prev, [questionId]: value }));
    setDispositions(prev => ({ ...prev, [questionId]: 'answered' }));
  };

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [discRes, readyRes] = await Promise.all([
        api.projects.getDiscovery(project.project_id),
        api.projects.getReadiness(project.project_id),
      ]);
      setTurns(discRes.turns ?? []);
      setInvalidations(discRes.invalidations ?? []);
      setReadiness(readyRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load discovery state.');
    } finally {
      setLoading(false);
    }
  }, [project.project_id]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleStartTurn = async () => {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api.projects.startDiscoveryTurn(
        project.project_id,
        project.ai_mode === 'AI_DRIVEN' ? { user_message: userMessage.trim() } : undefined,
      );
      setUserMessage('');
      await loadAll();
      const summary = res.turn.questions.length
        ? `Generated ${res.turn.questions.length} discovery question(s).`
        : 'No new discovery questions were generated; review the AI response below.';
      setNotice([summary, ...(res.warnings ?? [])].join(' '));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start discovery turn.');
    } finally {
      setBusy(false);
    }
  };

  const handleSubmitAnswers = async (turnId?: string) => {
    const targetTurn = turnId ? turns.find(t => t.turn_id === turnId) : turns[turns.length - 1];
    if (!targetTurn) return;

    const answers: DiscoveryAnswerInput[] = [];
    for (const q of targetTurn.questions) {
      const disp = dispositions[q.question_id];
      const val = draftAnswers[q.question_id];
      if (disp || val !== undefined) {
        answers.push({
          question_id: q.question_id,
          answer_value: val ?? q.answer_value ?? null,
          disposition: disp ?? 'answered',
        });
      }
    }
    if (answers.length === 0) {
      setError('Select or enter at least one answer or disposition before submitting.');
      return;
    }

    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api.projects.submitDiscoveryAnswers(project.project_id, {
        turn_id: targetTurn.turn_id,
        answers,
      });
      clearDrafts(answers.map(answer => answer.question_id));
      if (res.invalidations?.length) {
        setInvalidations(prev => [...res.invalidations!, ...prev]);
      }
      if (res.readiness) setReadiness(res.readiness);
      await loadAll();
      setNotice('Answers saved and readiness updated.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not submit answers.');
    } finally {
      setBusy(false);
    }
  };

  const handleEditAnswer = async (q: DiscoveryQuestion) => {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api.projects.editDiscoveryAnswer(project.project_id, q.question_id, {
        answer_value: draftAnswers[q.question_id] ?? q.answer_value,
        disposition: dispositions[q.question_id] ?? q.disposition ?? 'answered',
      });
      clearDrafts([q.question_id]);
      if (res.invalidations?.length) {
        setInvalidations(prev => [...res.invalidations!, ...prev]);
        setNotice(`Answer updated with ${res.invalidations.length} downstream invalidation(s).`);
      } else {
        setNotice('Answer updated.');
      }
      if (res.readiness) setReadiness(res.readiness);
      setEditingQuestionId(null);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not edit answer.');
    } finally {
      setBusy(false);
    }
  };

  const handleApproveAssumptions = async () => {
    if (!readiness?.approved_assumptions.length) return;
    setBusy(true);
    setError('');
    try {
      const updated = await api.projects.approveAssumptions(project.project_id, readiness.approved_assumptions);
      setReadiness(updated);
      setNotice('Documented assumptions approved.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not approve assumptions.');
    } finally {
      setBusy(false);
    }
  };

  const handleReopenSetup = async () => {
    setBusy(true);
    setError('');
    try {
      await api.projects.reopenSetup(project.project_id, 'User reopened setup from Guided Discovery');
      const updatedProject = await api.projects.getProject(project.project_id);
      onProjectUpdated?.(updatedProject);
      setNotice('Project setup reopened.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reopen setup.');
    } finally {
      setBusy(false);
    }
  };

  const handleGeneratePlan = async () => {
    setBusy(true);
    setError('');
    try {
      await api.projects.generatePlan(project.project_id);
      setNotice('Project plan draft generated.');
      onPlanGenerated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not generate project plan.');
    } finally {
      setBusy(false);
    }
  };

  const setQuickDisposition = (q: DiscoveryQuestion, disposition: DiscoveryAnswerDisposition, value?: unknown) => {
    setDispositions(prev => ({ ...prev, [q.question_id]: disposition }));
    if (value !== undefined) {
      setDraftAnswers(prev => ({ ...prev, [q.question_id]: value }));
    }
  };

  const canReopen = ['Completed', 'Paused', 'Cancelled'].includes(project.lifecycle_status);
  const currentStepIdx = LIFECYCLE_STEPS.indexOf(project.lifecycle_status);
  const blockingQuestions = turns.flatMap(turn => turn.questions).filter(
    q => q.importance === 'blocking' && q.disposition !== 'answered' && q.disposition !== 'recommended_accepted',
  );

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      {/* Lifecycle Progress Bar */}
      <div className="panel" style={{ padding: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <div>
            <h3 style={{ fontSize: 14 }}>Project Setup Lifecycle</h3>
            <p style={{ fontSize: 12, color: '#8d8e9a', marginTop: 2 }}>
              Current stage: <strong style={{ color: '#c4b5fd' }}>{project.lifecycle_status}</strong>
            </p>
            <span className="pill" style={{ fontSize: 11, marginTop: 6, display: 'inline-flex' }}>
              Operating mode: {project.ai_mode}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            {canReopen && (
              <button type="button" className="secondary-button" onClick={() => void handleReopenSetup()} disabled={busy}>
                <RotateCcw size={14} /> Reopen Setup
              </button>
            )}
            <button type="button" className="secondary-button" onClick={() => void loadAll()} disabled={loading || busy}>
              <RefreshCw size={14} /> Refresh
            </button>
          </div>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
          {LIFECYCLE_STEPS.map((step, idx) => {
            const done = currentStepIdx > idx;
            const active = currentStepIdx === idx;
            return (
              <span
                key={step}
                className="pill"
                style={{
                  fontSize: 11,
                  background: active
                    ? 'rgba(196, 181, 253, 0.2)'
                    : done
                      ? 'rgba(16, 185, 129, 0.14)'
                      : '#15161c',
                  border: `1px solid ${active ? '#c4b5fd' : done ? 'rgba(16, 185, 129, 0.4)' : '#2b2d35'}`,
                  color: active ? '#e9ebef' : done ? '#6ee7b7' : '#797b88',
                }}
              >
                {step}
              </span>
            );
          })}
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

      {/* Readiness Banner */}
      {readiness && (
        <div className="panel" style={{ padding: 16 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
            <div style={{ flex: 1, minWidth: 260 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <h3 style={{ fontSize: 15 }}>Discovery Readiness: {Math.round(readiness.score)} / 100</h3>
                <span
                  className="pill"
                  style={{
                    background: readiness.ready_for_planning ? 'rgba(16, 185, 129, 0.16)' : 'rgba(245, 158, 11, 0.16)',
                    color: readiness.ready_for_planning ? '#6ee7b7' : '#fcd34d',
                    fontSize: 11,
                  }}
                >
                  {readiness.ready_for_planning ? 'Ready for Planning' : 'Not Ready'}
                </span>
              </div>
              <p style={{ fontSize: 12, color: '#9c9eab', marginTop: 6 }}>{readiness.score_formula_explanation}</p>
              <div style={{ display: 'flex', gap: 12, marginTop: 10, fontSize: 12, color: '#b8bac4', flexWrap: 'wrap' }}>
                <span>Blocking: <strong>{readiness.blocking_count}</strong></span>
                <span>Important: <strong>{readiness.important_count}</strong></span>
                <span>Optional: <strong>{readiness.optional_count}</strong></span>
                <span>Deferred: <strong>{readiness.deferred_count}</strong></span>
                <span>Contradictions: <strong>{readiness.contradiction_count}</strong></span>
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {readiness.approved_assumptions.length > 0 && (
                <button
                  type="button"
                  className="secondary-button"
                  onClick={() => void handleApproveAssumptions()}
                  disabled={busy}
                >
                  <CheckCircle2 size={14} /> Approve Documented Assumptions
                </button>
              )}
              {project.ai_mode !== 'MANUAL' ? (
                <button
                  type="button"
                  className="primary-button"
                  onClick={() => void handleGeneratePlan()}
                  disabled={busy || !readiness.ready_for_planning}
                  title={!readiness.ready_for_planning ? 'Resolve blocking items and contradictions first' : 'Generate Project Plan'}
                >
                  <Sparkles size={14} /> Generate Project Plan
                </button>
              ) : (
                <span style={{ fontSize: 12, color: '#9c9eab', alignSelf: 'center' }}>
                  Manual mode: create and manage project work directly.
                </span>
              )}
            </div>
          </div>

          {readiness.blockers.length > 0 && (
            <div style={{ marginTop: 12, padding: 10, borderRadius: 8, background: 'rgba(244, 63, 94, 0.1)', border: '1px solid rgba(244, 63, 94, 0.3)' }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: '#fda4af', marginBottom: 4 }}>Unresolved Blockers</div>
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#fecdd3' }}>
                {readiness.blockers.map((b, i) => (
                  <li key={i}>{b}</li>
                ))}
              </ul>
              {blockingQuestions.length > 0 && (
                <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 12, color: '#fecdd3' }}>
                  {blockingQuestions.map(q => (
                    <li key={q.question_id}>{q.prompt} ({q.disposition ?? 'unanswered'})</li>
                  ))}
                </ul>
              )}
              {readiness.contradiction_count > 0 && (
                <p style={{ margin: '8px 0 0', fontSize: 12, color: '#fecdd3' }}>
                  Review contradiction details and any invalid findings in the Requirements tab.
                </p>
              )}
            </div>
          )}
        </div>
      )}

      {/* Invalidation Alerts */}
      {invalidations.length > 0 && (
        <div className="panel" style={{ padding: 14, borderColor: 'rgba(245, 158, 11, 0.45)', background: 'rgba(245, 158, 11, 0.08)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#fcd34d', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
            <AlertTriangle size={15} /> Downstream Invalidation Alerts ({invalidations.length})
          </div>
          <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#fde68a' }}>
            {invalidations.map(inv => (
              <li key={inv.invalidation_id}>
                {inv.reason} (questions: {inv.affected_question_ids.join(', ') || 'none'}, knowledge: {inv.affected_knowledge_ids.join(', ') || 'none'})
              </li>
            ))}
          </ul>
        </div>
      )}

      {project.ai_mode === 'AI_DRIVEN' && (
        <div className="panel" style={{ padding: 16, display: 'grid', gap: 8 }}>
          <label htmlFor="discovery-message" style={{ fontSize: 13, fontWeight: 600 }}>
            Discuss discovery with AI
          </label>
          <p style={{ fontSize: 12, color: '#9c9eab', margin: 0 }}>
            Ask about missing information or conflicting findings. The AI uses the project&apos;s
            authorized provider; sending a message does not approve changes or clear blockers.
            Edit an earlier answer or review a finding to record your decision.
          </p>
          <textarea
            id="discovery-message"
            rows={3}
            maxLength={12000}
            value={userMessage}
            onChange={event => setUserMessage(event.target.value)}
            placeholder="What would you like to clarify? Leave blank to request follow-up questions."
            disabled={busy}
          />
          <div>
            <button type="button" className="primary-button" onClick={() => void handleStartTurn()} disabled={busy || loading}>
              {busy ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}
              Ask AI about discovery
            </button>
          </div>
        </div>
      )}

      {/* Discovery Turns */}
      {loading ? (
        <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
          <LoaderCircle size={16} className="spin" /> Loading discovery session...
        </div>
      ) : turns.length === 0 ? (
        <div className="panel" style={{ padding: 24, textAlign: 'center' }}>
          <p style={{ color: '#9c9eab', fontSize: 13, marginBottom: 14 }}>
            {project.ai_mode === 'MANUAL'
              ? 'Manual mode is active. Add requirements and work items directly; no discovery template will be generated.'
              : 'No discovery questions generated yet. Start a discovery turn using the selected operating mode.'}
          </p>
          {project.ai_mode === 'ASSISTED_TEMPLATE' && (
            <button type="button" className="primary-button" onClick={() => void handleStartTurn()} disabled={busy}>
              {busy && <LoaderCircle size={14} className="spin" />}
              Start Template Discovery
            </button>
          )}
        </div>
      ) : (
        turns.map(turn => (
          <div key={turn.turn_id} className="panel" style={{ padding: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <h3 style={{ fontSize: 14 }}>Turn {turn.turn_index}</h3>
            </div>
            {turn.user_message && (
              <p style={{ fontSize: 12, whiteSpace: 'pre-wrap', color: '#d3c8ff' }}>
                <strong>You:</strong> {turn.user_message}
              </p>
            )}
            {turn.assistant_summary && (
              <p style={{ fontSize: 12, whiteSpace: 'pre-wrap', color: '#d1d5db', marginBottom: 12 }}>
                <strong>Assistant:</strong> {turn.assistant_summary}
              </p>
            )}
            {turn.generation_provenance && (
              <p style={{ fontSize: 11, color: '#8d8e9a', margin: '-4px 0 12px' }}>
                {turn.generation_provenance.source === 'provider_model'
                  ? `Model-backed · ${turn.generation_provenance.provider_id} / ${turn.generation_provenance.model} · ${turn.generation_provenance.attempts.at(-1)?.generation_method ?? 'unknown'} · usage ${turn.generation_provenance.usage_confidence}`
                  : 'Deterministic template · ASSISTED_TEMPLATE'}
              </p>
            )}
            <div style={{ display: 'grid', gap: 14 }}>
              {turn.questions.map(q => {
                const isAnswered = Boolean(q.disposition) && editingQuestionId !== q.question_id;
                const currentVal = draftAnswers[q.question_id] ?? q.answer_value ?? '';
                return (
                  <div
                    key={q.question_id}
                    style={{
                      padding: 14,
                      borderRadius: 8,
                      background: '#15161c',
                      border: '1px solid #2b2d35',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, marginBottom: 6 }}>
                      <strong style={{ fontSize: 13 }}>{q.prompt}</strong>
                      <span className="pill" style={{ fontSize: 10, flexShrink: 0 }}>{q.importance}</span>
                    </div>
                    {(q.why_it_matters || q.rationale) && (
                      <p style={{ fontSize: 12, color: '#8d8e9a', marginBottom: 10 }}>{q.why_it_matters || q.rationale}</p>
                    )}

                    {isAnswered ? (
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
                        <div style={{ fontSize: 12, color: '#d3c8ff' }}>
                          <span className="pill" style={{ marginRight: 8 }}>{q.disposition}</span>
                          {typeof q.answer_value === 'string' ? q.answer_value : JSON.stringify(q.answer_value)}
                        </div>
                        <button
                          type="button"
                          className="secondary-button"
                          style={{ padding: '4px 10px', fontSize: 11 }}
                          onClick={() => setEditingQuestionId(q.question_id)}
                        >
                          <Edit3 size={12} /> Edit answer
                        </button>
                      </div>
                    ) : (
                      <>
                        {q.question_type === 'single_select' && q.options ? (
                          <select
                            value={String(currentVal)}
                            onChange={e => setAnswer(q.question_id, e.target.value)}
                            style={{ width: '100%', marginBottom: 8 }}
                          >
                            <option value="">Select an option...</option>
                            {q.options.map(opt => (
                              <option key={opt} value={opt}>{opt}</option>
                            ))}
                          </select>
                        ) : q.question_type === 'multi_select' && q.options ? (
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 8 }}>
                            {q.options.map(opt => {
                              const arr = Array.isArray(currentVal) ? (currentVal as string[]) : [];
                              const checked = arr.includes(opt);
                              return (
                                <label key={opt} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, margin: 0 }}>
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() => {
                                      const next = checked ? arr.filter(x => x !== opt) : [...arr, opt];
                                      setAnswer(q.question_id, next);
                                    }}
                                  />
                                  {opt}
                                </label>
                              );
                            })}
                          </div>
                        ) : q.question_type === 'yes_no' ? (
                          <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
                            {['Yes', 'No'].map(choice => (
                              <button
                                key={choice}
                                type="button"
                                className={currentVal === choice ? 'primary-button' : 'secondary-button'}
                                style={{ padding: '5px 12px', fontSize: 12 }}
                                onClick={() => setAnswer(q.question_id, choice)}
                              >
                                {choice}
                              </button>
                            ))}
                          </div>
                        ) : q.question_type === 'numeric' ? (
                          <input
                            type="number"
                            value={String(currentVal)}
                            onChange={e => setAnswer(q.question_id, Number(e.target.value))}
                            style={{ width: '100%', marginBottom: 8 }}
                          />
                        ) : q.question_type === 'file_attachment' ? (
                          <input
                            type="file"
                            onChange={async e => {
                              const file = e.target.files?.[0];
                              if (file) {
                                const text = await file.text();
                                setAnswer(q.question_id, `${file.name}: ${text.slice(0, 500)}`);
                              }
                            }}
                            style={{ marginBottom: 8 }}
                          />
                        ) : (
                          <textarea
                            rows={2}
                            value={typeof currentVal === 'string' ? currentVal : JSON.stringify(currentVal)}
                            onChange={e => setAnswer(q.question_id, e.target.value)}
                            placeholder={q.question_type === 'ranked' ? 'Enter ranked preferences...' : 'Enter your answer...'}
                            style={{ width: '100%', marginBottom: 8 }}
                          />
                        )}

                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                          {q.recommended_answer !== undefined && (
                            <button
                              type="button"
                              className="secondary-button"
                              style={{ padding: '4px 8px', fontSize: 11 }}
                              onClick={() => setQuickDisposition(q, 'recommended_accepted', q.recommended_answer)}
                            >
                              Use recommendation
                            </button>
                          )}
                          <button
                            type="button"
                            className="secondary-button"
                            style={{ padding: '4px 8px', fontSize: 11 }}
                            onClick={() => setQuickDisposition(q, 'delegated', 'Decide from my infrastructure')}
                          >
                            Decide from my infrastructure
                          </button>
                          <button
                            type="button"
                            className="secondary-button"
                            style={{ padding: '4px 8px', fontSize: 11 }}
                            onClick={() => setQuickDisposition(q, 'deferred', 'Deferred to later release')}
                          >
                            Defer to later release
                          </button>
                          <button
                            type="button"
                            className="secondary-button"
                            style={{ padding: '4px 8px', fontSize: 11 }}
                            onClick={() => setQuickDisposition(q, 'unknown', "I don't know")}
                          >
                            <HelpCircle size={11} /> I don't know
                          </button>
                          {editingQuestionId === q.question_id && (
                            <button
                              type="button"
                              className="primary-button"
                              style={{ padding: '4px 10px', fontSize: 11 }}
                              onClick={() => void handleEditAnswer(q)}
                              disabled={busy}
                            >
                              Save Edit
                            </button>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                );
              })}
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
              <button
                type="button"
                className="secondary-button"
                onClick={() => void handleSubmitAnswers(turn.turn_id)}
                disabled={busy}
              >
                <Send size={13} /> Submit Answers
              </button>
              {project.ai_mode === 'ASSISTED_TEMPLATE' && (
                <button
                  type="button"
                  className="primary-button"
                  onClick={() => void handleStartTurn()}
                  disabled={busy}
                >
                  Next Questions <ChevronRight size={14} />
                </button>
              )}
            </div>
          </div>
        ))
      )}
    </div>
  );
}
