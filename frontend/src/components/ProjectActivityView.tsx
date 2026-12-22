import { useCallback, useEffect, useState } from 'react';
import { LoaderCircle, RefreshCw, Shield } from 'lucide-react';
import { api } from '../api';
import type { ProjectAuditEvent } from '../types';

export default function ProjectActivityView({ projectId }: { projectId: string }) {
  const [events, setEvents] = useState<ProjectAuditEvent[]>([]);
  const [filterType, setFilterType] = useState('');
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const list = await api.projects.listActivity(projectId, 100);
      setEvents(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load project activity.');
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  const eventTypes = Array.from(new Set(events.map(e => e.event_type)));
  const visible = filterType ? events.filter(e => e.event_type === filterType) : events;

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="panel" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <select aria-label="Filter by event type" value={filterType} onChange={e => setFilterType(e.target.value)}>
            <option value="">All Event Types</option>
            {eventTypes.map(t => (
              <option key={t} value={t}>{t}</option>
            ))}
          </select>
          <span style={{ fontSize: 12, color: '#8d8e9a' }}>{visible.length} event(s)</span>
        </div>
        <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading}>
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
          <LoaderCircle size={16} className="spin" /> Loading audit history...
        </div>
      ) : visible.length === 0 ? (
        <div className="panel" style={{ padding: 24, color: '#8d8e9a', fontSize: 13 }}>
          No audit events recorded yet.
        </div>
      ) : (
        <div style={{ display: 'grid', gap: 8 }}>
          {visible.map(ev => {
            const isExpanded = expandedId === ev.event_id;
            const wasRedacted = Boolean(ev.details && 'redacted' in ev.details && ev.details.redacted);
            return (
              <div key={ev.event_id} className="panel" style={{ padding: 12 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span className="pill" style={{ fontSize: 10, color: '#c4b5fd' }}>{ev.event_type}</span>
                    <strong style={{ fontSize: 13 }}>{ev.summary}</strong>
                    {wasRedacted && (
                      <span className="pill" style={{ fontSize: 10, color: '#fcd34d' }}>
                        <Shield size={10} /> Redacted
                      </span>
                    )}
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 11, color: '#797b88' }}>
                    <span>Actor: {ev.actor}</span>
                    <span>{new Date(ev.created_at).toLocaleString()}</span>
                    {ev.details && (
                      <button
                        type="button"
                        className="secondary-button"
                        style={{ padding: '2px 8px', fontSize: 10 }}
                        onClick={() => setExpandedId(isExpanded ? null : ev.event_id)}
                      >
                        {isExpanded ? 'Hide Details' : 'Details'}
                      </button>
                    )}
                  </div>
                </div>
                {isExpanded && ev.details && (
                  <pre style={{ marginTop: 8, padding: 10, borderRadius: 6, background: '#101116', fontSize: 11, overflowX: 'auto', color: '#9c9eab' }}>
                    {JSON.stringify(ev.details, null, 2)}
                  </pre>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
