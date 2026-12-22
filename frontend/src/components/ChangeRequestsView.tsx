import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Check, Clock, LoaderCircle, Play, Plus, RefreshCw, Search } from 'lucide-react';
import { api } from '../api';
import type { ChangeRequest } from '../types';

export default function ChangeRequestsView({ projectId }: { projectId: string }) {
  const [requests, setRequests] = useState<ChangeRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showCreate, setShowCreate] = useState(false);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const list = await api.projects.listChangeRequests(projectId);
      setRequests(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load change requests.');
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    setBusy(true);
    setError('');
    try {
      await api.projects.createChangeRequest(projectId, {
        title: title.trim(),
        description: description.trim(),
      });
      setTitle('');
      setDescription('');
      setShowCreate(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create change request.');
    } finally {
      setBusy(false);
    }
  };

  const runAction = async (fn: () => Promise<ChangeRequest>) => {
    setBusy(true);
    setError('');
    try {
      await fn();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Change request action failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="panel" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span style={{ fontSize: 13, color: '#9c9eab' }}>{requests.length} change request(s)</span>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading || busy}>
            <RefreshCw size={14} /> Refresh
          </button>
          <button type="button" className="primary-button" onClick={() => setShowCreate(v => !v)}>
            <Plus size={14} /> New Change Request
          </button>
        </div>
      </div>

      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>Dismiss</button>
        </div>
      )}

      {showCreate && (
        <form className="panel" style={{ padding: 14, display: 'grid', gap: 10 }} onSubmit={e => void handleCreate(e)}>
          <input
            value={title}
            onChange={e => setTitle(e.target.value)}
            placeholder="Change request title..."
            required
          />
          <textarea
            rows={3}
            value={description}
            onChange={e => setDescription(e.target.value)}
            placeholder="Describe the requested scope, requirement, or constraint change..."
            required
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="secondary-button" onClick={() => setShowCreate(false)}>Cancel</button>
            <button type="submit" className="primary-button" disabled={busy}>Submit CR</button>
          </div>
        </form>
      )}

      {loading ? (
        <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
          <LoaderCircle size={16} className="spin" /> Loading change requests...
        </div>
      ) : requests.length === 0 ? (
        <div className="panel" style={{ padding: 24, color: '#8d8e9a', fontSize: 13 }}>
          No change requests submitted yet.
        </div>
      ) : (
        requests.map(cr => (
          <div key={cr.change_request_id} className="panel" style={{ padding: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, flexWrap: 'wrap' }}>
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <strong style={{ fontSize: 14 }}>{cr.title}</strong>
                  <span className="pill" style={{ fontSize: 10, color: '#c4b5fd' }}>{cr.status}</span>
                </div>
                <p style={{ fontSize: 12, color: '#9c9eab', marginTop: 4 }}>{cr.description}</p>
              </div>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {cr.status === 'proposed' && (
                  <button
                    type="button"
                    className="secondary-button"
                    style={{ padding: '4px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() => void runAction(() => api.projects.assessChangeRequest(projectId, cr.change_request_id))}
                  >
                    <Search size={12} /> Assess Impact
                  </button>
                )}
                {cr.status === 'assessed' && (
                  <button
                    type="button"
                    className="secondary-button"
                    style={{ padding: '4px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() => void runAction(() => api.projects.approveChangeRequest(projectId, cr.change_request_id))}
                  >
                    <Check size={12} /> Approve
                  </button>
                )}
                {cr.status === 'approved' && (
                  <button
                    type="button"
                    className="primary-button"
                    style={{ padding: '4px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() => void runAction(() => api.projects.applyChangeRequest(projectId, cr.change_request_id))}
                  >
                    <Play size={12} /> Apply Transactionally
                  </button>
                )}
                {cr.status !== 'applied' && cr.status !== 'deferred' && (
                  <button
                    type="button"
                    className="secondary-button"
                    style={{ padding: '4px 10px', fontSize: 11 }}
                    disabled={busy}
                    onClick={() => void runAction(() => api.projects.deferChangeRequest(projectId, cr.change_request_id))}
                  >
                    <Clock size={12} /> Defer
                  </button>
                )}
              </div>
            </div>

            {cr.impact && (
              <div style={{ marginTop: 12, padding: 10, borderRadius: 8, background: '#15161c', border: '1px solid #2b2d35', fontSize: 12 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                  <strong>Impact Assessment</strong>
                  <span className="pill" style={{ fontSize: 10, color: '#6ee7b7' }}>Completed Work Preserved</span>
                </div>
                <div style={{ color: '#9c9eab' }}>
                  Affected Requirements: {cr.impact.affected_requirements.join(', ') || 'None'} ·
                  Affected Work Items: {cr.impact.affected_work_items.join(', ') || 'None'} ·
                  Affected Sprints: {cr.impact.affected_sprints.join(', ') || 'None'}
                  {cr.impact.estimated_effort_delta ? ` · Effort Delta: ${cr.impact.estimated_effort_delta}` : ''}
                </div>
                {cr.impact.completed_work_preserved && cr.impact.completed_work_preserved.length > 0 && (
                  <div style={{ color: '#6ee7b7', marginTop: 4 }}>
                    Preserved Done Items: {cr.impact.completed_work_preserved.join(', ')}
                  </div>
                )}
                {cr.impact.risk_summary && <div style={{ color: '#fcd34d', marginTop: 4 }}>{cr.impact.risk_summary}</div>}
              </div>
            )}
          </div>
        ))
      )}
    </div>
  );
}
