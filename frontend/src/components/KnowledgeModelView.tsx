import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { AlertTriangle, Check, LoaderCircle, Plus, RefreshCw, ShieldAlert } from 'lucide-react';
import { api } from '../api';
import type { KnowledgeItem, KnowledgeItemKind, KnowledgeProvenance } from '../types';

const KIND_OPTIONS: { value: KnowledgeItemKind | ''; label: string }[] = [
  { value: '', label: 'All Kinds' },
  { value: 'requirement', label: 'Requirements (REQ)' },
  { value: 'nfr', label: 'Non-Functional (NFR)' },
  { value: 'decision', label: 'Decisions (DEC)' },
  { value: 'risk', label: 'Risks (RISK)' },
  { value: 'assumption', label: 'Assumptions (ASM)' },
  { value: 'architecture_decision', label: 'ADRs (ADR)' },
  { value: 'constraint', label: 'Constraints' },
];

function provenanceColor(provenance: KnowledgeProvenance): string {
  switch (provenance) {
    case 'user_explicit':
      return '#6ee7b7';
    case 'user_approved_recommendation':
      return '#93c5fd';
    case 'ai_recommendation':
      return '#c4b5fd';
    case 'working_assumption':
      return '#fcd34d';
    case 'technical_constraint':
      return '#fca5a5';
    case 'deferred':
    case 'rejected':
      return '#9ca3af';
    default:
      return '#d1d5db';
  }
}

export default function KnowledgeModelView({ projectId }: { projectId: string }) {
  const [items, setItems] = useState<KnowledgeItem[]>([]);
  const [contradictions, setContradictions] = useState<
    Array<{ item_a: string; item_b: string; reason: string; severity: string }>
  >([]);
  const [kindFilter, setKindFilter] = useState<KnowledgeItemKind | ''>('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showAdd, setShowAdd] = useState(false);
  const [newKind, setNewKind] = useState<KnowledgeItemKind>('requirement');
  const [newTitle, setNewTitle] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [newMvp, setNewMvp] = useState(true);
  const [dismissingId, setDismissingId] = useState<string | null>(null);
  const [dismissalReason, setDismissalReason] = useState('');

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [list, contra] = await Promise.all([
        api.projects.listKnowledge(projectId, kindFilter || undefined),
        api.projects.checkContradictions(projectId),
      ]);
      setItems(list);
      setContradictions(contra.contradictions ?? []);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load knowledge model.');
    } finally {
      setLoading(false);
    }
  }, [projectId, kindFilter]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim()) return;
    setBusy(true);
    setError('');
    try {
      await api.projects.createKnowledgeItem(projectId, {
        kind: newKind,
        title: newTitle.trim(),
        description: newDesc.trim(),
        provenance: 'user_explicit',
        validation_status: 'approved',
        mvp: newMvp,
      });
      setNewTitle('');
      setNewDesc('');
      setShowAdd(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create knowledge item.');
    } finally {
      setBusy(false);
    }
  };

  const handleUpdate = async (itemId: string, patch: Partial<KnowledgeItem>) => {
    setBusy(true);
    setError('');
    try {
      await api.projects.updateKnowledgeItem(projectId, itemId, patch);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update knowledge item.');
    } finally {
      setBusy(false);
    }
  };

  const handleDismissFinding = async (item: KnowledgeItem) => {
    const reason = dismissalReason.trim();
    if (!reason) return;
    setBusy(true);
    setError('');
    try {
      await api.projects.updateKnowledgeItem(projectId, item.knowledge_id, {
        validation_status: 'rejected',
        description: `${item.description}\n\nDismissed as invalid by user: ${reason}`,
      });
      setDismissingId(null);
      setDismissalReason('');
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to dismiss finding.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="panel" style={{ padding: 16, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <select
            aria-label="Filter by kind"
            value={kindFilter}
            onChange={e => setKindFilter(e.target.value as KnowledgeItemKind | '')}
          >
            {KIND_OPTIONS.map(opt => (
              <option key={opt.label} value={opt.value}>{opt.label}</option>
            ))}
          </select>
          <span style={{ fontSize: 12, color: '#8d8e9a' }}>{items.length} items</span>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="secondary-button" onClick={() => void loadAll()} disabled={loading || busy}>
            <RefreshCw size={14} /> Refresh
          </button>
          <button type="button" className="primary-button" onClick={() => setShowAdd(v => !v)}>
            <Plus size={14} /> Add Knowledge Item
          </button>
        </div>
      </div>

      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>Dismiss</button>
        </div>
      )}

      {contradictions.length > 0 && (
        <div className="panel" style={{ padding: 14, borderColor: 'rgba(244, 63, 94, 0.45)', background: 'rgba(244, 63, 94, 0.08)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#fda4af', fontWeight: 600, fontSize: 13, marginBottom: 6 }}>
            <ShieldAlert size={15} /> Contradictions Detected ({contradictions.length})
          </div>
          <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#fecdd3' }}>
            {contradictions.map((c, idx) => (
              <li key={idx}>
                <strong>{c.item_a}</strong> ↔ <strong>{c.item_b}</strong>: {c.reason} ({c.severity})
              </li>
            ))}
          </ul>
        </div>
      )}

      {showAdd && (
        <form className="panel" style={{ padding: 16, display: 'grid', gap: 10 }} onSubmit={e => void handleCreate(e)}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr', gap: 10 }}>
            <select value={newKind} onChange={e => setNewKind(e.target.value as KnowledgeItemKind)}>
              {KIND_OPTIONS.filter(k => k.value !== '').map(k => (
                <option key={k.value} value={k.value}>{k.label}</option>
              ))}
            </select>
            <input
              value={newTitle}
              onChange={e => setNewTitle(e.target.value)}
              placeholder="Title (e.g. Support offline SQLite WAL persistence)"
              required
            />
          </div>
          <textarea
            rows={2}
            value={newDesc}
            onChange={e => setNewDesc(e.target.value)}
            placeholder="Detailed specification or constraint..."
          />
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, margin: 0 }}>
              <input type="checkbox" checked={newMvp} onChange={e => setNewMvp(e.target.checked)} />
              Include in MVP
            </label>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="secondary-button" onClick={() => setShowAdd(false)}>Cancel</button>
              <button type="submit" className="primary-button" disabled={busy}>Save Item</button>
            </div>
          </div>
        </form>
      )}

      {loading ? (
        <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
          <LoaderCircle size={16} className="spin" /> Loading knowledge model...
        </div>
      ) : items.length === 0 ? (
        <div className="panel" style={{ padding: 24, color: '#8d8e9a', fontSize: 13 }}>
          No knowledge items match the current filter.
        </div>
      ) : (
        <div style={{ display: 'grid', gap: 10 }}>
          {items.map(item => (
            <div key={item.knowledge_id} className="panel" style={{ padding: 14 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, flexWrap: 'wrap' }}>
                <div style={{ flex: 1 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 4 }}>
                    <span className="pill" style={{ fontSize: 11, fontWeight: 700 }}>{item.ref_code}</span>
                    <strong style={{ fontSize: 14 }}>{item.title}</strong>
                    <span className="pill" style={{ fontSize: 10, color: provenanceColor(item.provenance) }}>
                      {item.provenance}
                    </span>
                    {item.validation_status && (
                      <span className="pill" style={{ fontSize: 10 }}>{item.validation_status}</span>
                    )}
                    {item.mvp && (
                      <span className="pill" style={{ fontSize: 10, background: 'rgba(196, 181, 253, 0.18)', color: '#d3c8ff' }}>
                        MVP
                      </span>
                    )}
                    {item.contradicts && item.contradicts.length > 0 && (
                      <span className="pill" style={{ fontSize: 10, color: '#fda4af' }}>
                        <AlertTriangle size={10} /> Contradicts {item.contradicts.join(', ')}
                      </span>
                    )}
                  </div>
                  <p style={{ fontSize: 12, color: '#9c9eab' }}>{item.description}</p>
                  {(item.related_decisions?.length || item.related_work_items?.length) ? (
                    <div style={{ fontSize: 11, color: '#797b88', marginTop: 6 }}>
                      Traceability:{' '}
                      {item.related_decisions?.length ? `Decisions: ${item.related_decisions.join(', ')} ` : ''}
                      {item.related_work_items?.length ? `Work Items: ${item.related_work_items.join(', ')}` : ''}
                    </div>
                  ) : null}
                </div>
                <div style={{ display: 'flex', gap: 6 }}>
                  {item.provenance === 'ai_recommendation' && (
                    <button
                      type="button"
                      className="secondary-button"
                      style={{ padding: '4px 10px', fontSize: 11 }}
                      disabled={busy}
                      onClick={() =>
                        void handleUpdate(item.knowledge_id, {
                          provenance: 'user_approved_recommendation',
                          validation_status: 'approved',
                        })
                      }
                    >
                      <Check size={12} /> Approve
                    </button>
                  )}
                  {item.kind === 'risk' && (item.contradicts?.length ?? 0) > 0 && (
                    item.validation_status === 'rejected' ? (
                      <button
                        type="button"
                        className="secondary-button"
                        style={{ padding: '4px 10px', fontSize: 11 }}
                        disabled={busy}
                        onClick={() => void handleUpdate(item.knowledge_id, { validation_status: 'needs_review' })}
                      >
                        Restore finding
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="secondary-button"
                        style={{ padding: '4px 10px', fontSize: 11 }}
                        disabled={busy}
                        onClick={() => {
                          setDismissingId(item.knowledge_id);
                          setDismissalReason('');
                        }}
                      >
                        Dismiss invalid finding
                      </button>
                    )
                  )}
                  {item.provenance !== 'deferred' && (
                    <button
                      type="button"
                      className="secondary-button"
                      style={{ padding: '4px 10px', fontSize: 11 }}
                      disabled={busy}
                      onClick={() => void handleUpdate(item.knowledge_id, { provenance: 'deferred' })}
                    >
                      Defer
                    </button>
                  )}
                </div>
              </div>
              {dismissingId === item.knowledge_id && (
                <div style={{ display: 'grid', gap: 8, marginTop: 12 }}>
                  <label htmlFor={`dismiss-${item.knowledge_id}`} style={{ fontSize: 12 }}>
                    Explain why this finding is invalid. Confirming dismisses its contradiction blockers.
                  </label>
                  <textarea
                    id={`dismiss-${item.knowledge_id}`}
                    value={dismissalReason}
                    onChange={event => setDismissalReason(event.target.value)}
                    rows={2}
                  />
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button
                      type="button"
                      className="secondary-button"
                      disabled={busy}
                      onClick={() => { setDismissingId(null); setDismissalReason(''); }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      className="primary-button"
                      disabled={busy || !dismissalReason.trim()}
                      onClick={() => void handleDismissFinding(item)}
                    >
                      Confirm dismissal
                    </button>
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
