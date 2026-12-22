import { useCallback, useEffect, useState } from 'react';
import { Check, Clock, HelpCircle, LoaderCircle, RefreshCw, RotateCcw, Send, UserCheck } from 'lucide-react';
import { api } from '../api';
import type { UserDecisionItem } from '../types';

export default function DecisionsInbox({ projectId }: { projectId?: string }) {
  const [decisions, setDecisions] = useState<UserDecisionItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>('pending');
  const [answerText, setAnswerText] = useState<Record<string, string>>({});
  const [selectedOption, setSelectedOption] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const list = await api.projects.listDecisions(projectId, statusFilter || undefined);
      setDecisions(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load user decisions.');
    } finally {
      setLoading(false);
    }
  }, [projectId, statusFilter]);

  useEffect(() => {
    void load();
  }, [load]);

  const resolve = async (
    decisionId: string,
    action: 'answer' | 'accept' | 'delegate' | 'defer' | 'reopen',
    payload?: Record<string, unknown>,
  ) => {
    setBusy(true);
    setError('');
    try {
      await api.projects.resolveDecision(decisionId, action, payload);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to ${action} decision.`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="panel" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <select aria-label="Filter decisions" value={statusFilter} onChange={e => setStatusFilter(e.target.value)}>
            <option value="pending">Pending</option>
            <option value="">All Statuses</option>
            <option value="resolved">Resolved</option>
            <option value="deferred">Deferred</option>
            <option value="cancelled">Cancelled</option>
          </select>
          <span style={{ fontSize: 12, color: '#8d8e9a' }}>{decisions.length} decision(s)</span>
        </div>
        <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading || busy}>
          <RefreshCw size={14} /> Refresh
        </button>
      </div>

      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>Dismiss</button>
        </div>
      )}

      {loading ? (
        <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
          <LoaderCircle size={16} className="spin" /> Loading decisions inbox...
        </div>
      ) : decisions.length === 0 ? (
        <div className="panel" style={{ padding: 24, color: '#8d8e9a', fontSize: 13 }}>
          No decisions in this view.
        </div>
      ) : (
        decisions.map(d => (
          <div key={d.decision_id} className="panel" style={{ padding: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10, marginBottom: 8 }}>
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <strong style={{ fontSize: 14 }}>{d.title}</strong>
                  <span className="pill" style={{ fontSize: 10 }}>{d.status}</span>
                  {d.blocking && (
                    <span className="pill" style={{ fontSize: 10, color: '#fda4af', background: 'rgba(244, 63, 94, 0.16)' }}>
                      Blocking
                    </span>
                  )}
                  {d.project_name && <span className="pill" style={{ fontSize: 10 }}>{d.project_name}</span>}
                </div>
                <p style={{ fontSize: 12, color: '#9c9eab', marginTop: 4 }}>{d.description}</p>
              </div>
            </div>

            {d.options && d.options.length > 0 && (
              <div style={{ display: 'grid', gap: 6, marginBottom: 10 }}>
                {d.options.map(opt => (
                  <label
                    key={opt.option_id}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      gap: 8,
                      padding: '8px 10px',
                      borderRadius: 6,
                      background: '#15161c',
                      border: `1px solid ${selectedOption[d.decision_id] === opt.option_id ? '#c4b5fd' : '#2b2d35'}`,
                      margin: 0,
                      cursor: 'pointer',
                    }}
                  >
                    <input
                      type="radio"
                      name={`dec-${d.decision_id}`}
                      checked={(selectedOption[d.decision_id] ?? d.selected_option_id) === opt.option_id}
                      onChange={() => setSelectedOption(prev => ({ ...prev, [d.decision_id]: opt.option_id }))}
                    />
                    <div style={{ fontSize: 12 }}>
                      <strong>{opt.label}</strong>
                      {opt.recommended && (
                        <span className="pill" style={{ marginLeft: 6, fontSize: 10, color: '#c4b5fd' }}>Recommended</span>
                      )}
                      {opt.description && <div style={{ color: '#8d8e9a', marginTop: 2 }}>{opt.description}</div>}
                    </div>
                  </label>
                ))}
              </div>
            )}

            {d.status === 'pending' ? (
              <div style={{ display: 'grid', gap: 8 }}>
                <input
                  value={answerText[d.decision_id] ?? ''}
                  onChange={e => setAnswerText(prev => ({ ...prev, [d.decision_id]: e.target.value }))}
                  placeholder="Optional answer or rationale..."
                />
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  <button
                    type="button"
                    className="primary-button"
                    style={{ padding: '5px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() =>
                      void resolve(d.decision_id, 'answer', {
                        selected_option_id: selectedOption[d.decision_id],
                        resolution_notes: answerText[d.decision_id],
                      })
                    }
                  >
                    <Send size={12} /> Answer
                  </button>
                  {(d.recommended_option_id || d.options?.some(o => o.recommended)) && (
                    <button
                      type="button"
                      className="secondary-button"
                      style={{ padding: '5px 10px', fontSize: 11 }}
                      disabled={busy}
                      onClick={() => void resolve(d.decision_id, 'accept')}
                    >
                      <Check size={12} /> Accept Recommendation
                    </button>
                  )}
                  <button
                    type="button"
                    className="secondary-button"
                    style={{ padding: '5px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() => void resolve(d.decision_id, 'delegate', { delegated_to: 'Project Manager' })}
                  >
                    <UserCheck size={12} /> Delegate
                  </button>
                  <button
                    type="button"
                    className="secondary-button"
                    style={{ padding: '5px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() => void resolve(d.decision_id, 'defer')}
                  >
                    <Clock size={12} /> Defer
                  </button>
                  <button
                    type="button"
                    className="secondary-button"
                    style={{ padding: '5px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() =>
                      void resolve(d.decision_id, 'answer', {
                        answer_text: 'Please explain the available options and tradeoffs.',
                      })
                    }
                  >
                    <HelpCircle size={12} /> Request Explanation
                  </button>
                </div>
              </div>
            ) : (
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, color: '#9c9eab' }}>
                <span>Resolution: {d.resolution_notes || d.selected_option_id || d.status}</span>
                <button
                  type="button"
                  className="secondary-button"
                  style={{ padding: '4px 10px', fontSize: 11 }}
                  disabled={busy}
                  onClick={() => void resolve(d.decision_id, 'reopen')}
                >
                  <RotateCcw size={12} /> Reopen
                </button>
              </div>
            )}
          </div>
        ))
      )}
    </div>
  );
}
