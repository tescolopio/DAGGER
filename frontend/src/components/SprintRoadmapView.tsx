import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Check,
  LoaderCircle,
  Merge,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Split,
} from 'lucide-react';
import { api } from '../api';
import type { SprintRecord, WorkItem } from '../types';

export default function SprintRoadmapView({ projectId }: { projectId: string }) {
  const [sprints, setSprints] = useState<SprintRecord[]>([]);
  const [workItems, setWorkItems] = useState<WorkItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [newName, setNewName] = useState('');
  const [newGoal, setNewGoal] = useState('');
  const [mergeSource, setMergeSource] = useState('');
  const [mergeTarget, setMergeTarget] = useState('');

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [sList, wList] = await Promise.all([
        api.projects.listSprints(projectId),
        api.projects.listWorkItems(projectId),
      ]);
      setSprints([...sList].sort((a, b) => a.sequence_number - b.sequence_number));
      setWorkItems(wList);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load sprints.');
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreateSprint = async (e: FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) return;
    setBusy(true);
    setError('');
    try {
      await api.projects.createSprint(projectId, {
        name: newName.trim(),
        goal: newGoal.trim() || undefined,
      });
      setNewName('');
      setNewGoal('');
      setNotice('Sprint created.');
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create sprint.');
    } finally {
      setBusy(false);
    }
  };

  const handleReorder = async (index: number, direction: -1 | 1) => {
    const target = index + direction;
    if (target < 0 || target >= sprints.length) return;
    const next = [...sprints];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    setBusy(true);
    setError('');
    try {
      await api.projects.reorderSprints(
        projectId,
        next.map(s => s.sprint_id),
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reorder sprints.');
    } finally {
      setBusy(false);
    }
  };

  const handleMoveItem = async (workItemId: string, sprintId: string | null) => {
    setBusy(true);
    setError('');
    try {
      await api.projects.moveWorkItemSprint(projectId, workItemId, sprintId);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not move work item.');
    } finally {
      setBusy(false);
    }
  };

  const handleTransition = async (
    sprintId: string,
    action: 'pause' | 'resume' | 'approve' | 'start' | 'complete' | 'cancel',
  ) => {
    setBusy(true);
    setError('');
    try {
      await api.projects.transitionSprint(projectId, sprintId, action);
      setNotice(`Sprint ${action}d.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not ${action} sprint.`);
    } finally {
      setBusy(false);
    }
  };

  const handleSplit = async (sprint: SprintRecord) => {
    const items = workItems.filter(w => w.sprint_id === sprint.sprint_id);
    if (items.length < 2) {
      setError('Need at least 2 work items in a sprint to split.');
      return;
    }
    const half = items.slice(Math.ceil(items.length / 2)).map(i => i.work_item_id);
    setBusy(true);
    setError('');
    try {
      await api.projects.splitSprint(projectId, sprint.sprint_id, {
        new_name: `${sprint.name} (Part 2)`,
        work_item_ids: half,
      });
      setNotice('Sprint split.');
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not split sprint.');
    } finally {
      setBusy(false);
    }
  };

  const handleMerge = async () => {
    if (!mergeSource || !mergeTarget || mergeSource === mergeTarget) return;
    setBusy(true);
    setError('');
    try {
      await api.projects.mergeSprints(projectId, {
        source_sprint_id: mergeSource,
        target_sprint_id: mergeTarget,
      });
      setMergeSource('');
      setMergeTarget('');
      setNotice('Draft sprints merged.');
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not merge sprints.');
    } finally {
      setBusy(false);
    }
  };

  const draftSprints = sprints.filter(s => s.status === 'Draft');

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="panel" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
        <form style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }} onSubmit={e => void handleCreateSprint(e)}>
          <input
            value={newName}
            onChange={e => setNewName(e.target.value)}
            placeholder="New sprint name..."
            required
          />
          <input
            value={newGoal}
            onChange={e => setNewGoal(e.target.value)}
            placeholder="Sprint goal (optional)"
          />
          <button type="submit" className="primary-button" disabled={busy}>
            <Plus size={14} /> Create Sprint
          </button>
        </form>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          {draftSprints.length >= 2 && (
            <>
              <select value={mergeSource} onChange={e => setMergeSource(e.target.value)}>
                <option value="">Merge draft from...</option>
                {draftSprints.map(s => (
                  <option key={s.sprint_id} value={s.sprint_id}>{s.name}</option>
                ))}
              </select>
              <select value={mergeTarget} onChange={e => setMergeTarget(e.target.value)}>
                <option value="">into...</option>
                {draftSprints.map(s => (
                  <option key={s.sprint_id} value={s.sprint_id}>{s.name}</option>
                ))}
              </select>
              <button
                type="button"
                className="secondary-button"
                disabled={busy || !mergeSource || !mergeTarget || mergeSource === mergeTarget}
                onClick={() => void handleMerge()}
              >
                <Merge size={13} /> Merge
              </button>
            </>
          )}
          <button type="button" className="secondary-button" onClick={() => void loadAll()} disabled={loading || busy}>
            <RefreshCw size={14} /> Refresh
          </button>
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

      {loading ? (
        <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
          <LoaderCircle size={16} className="spin" /> Loading sprint roadmap...
        </div>
      ) : sprints.length === 0 ? (
        <div className="panel" style={{ padding: 24, color: '#8d8e9a', fontSize: 13 }}>
          No sprints created yet. Generate a project plan or create a sprint above.
        </div>
      ) : (
        sprints.map((sprint, idx) => {
          const assigned = workItems.filter(w => w.sprint_id === sprint.sprint_id);
          return (
            <div key={sprint.sprint_id} className="panel" style={{ padding: 16 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, flexWrap: 'wrap', marginBottom: 10 }}>
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span className="pill" style={{ fontSize: 10 }}>
                      {sprint.sequence_number === 0 ? 'Sprint 0' : `Sprint ${sprint.sequence_number}`}
                    </span>
                    <strong style={{ fontSize: 15 }}>{sprint.name}</strong>
                    <span className="pill" style={{ fontSize: 10, color: '#c4b5fd' }}>{sprint.status}</span>
                    {sprint.approved && (
                      <span className="pill" style={{ fontSize: 10, color: '#6ee7b7' }}>Approved</span>
                    )}
                    {sprint.usage_basis && (
                      <span className="pill" style={{ fontSize: 10 }}>Usage: {sprint.usage_basis}</span>
                    )}
                  </div>
                  {sprint.goal && (
                    <p style={{ fontSize: 12, color: '#9c9eab', marginTop: 4 }}>{sprint.goal}</p>
                  )}
                </div>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="icon-button"
                    disabled={busy || idx === 0}
                    onClick={() => void handleReorder(idx, -1)}
                    title="Move earlier"
                  >
                    <ArrowUp size={14} />
                  </button>
                  <button
                    type="button"
                    className="icon-button"
                    disabled={busy || idx === sprints.length - 1}
                    onClick={() => void handleReorder(idx, 1)}
                    title="Move later"
                  >
                    <ArrowDown size={14} />
                  </button>
                  {!sprint.approved && (
                    <button
                      type="button"
                      className="secondary-button"
                      style={{ padding: '4px 10px', fontSize: 11 }}
                      disabled={busy}
                      onClick={() => void handleTransition(sprint.sprint_id, 'approve')}
                    >
                      <Check size={12} /> Approve
                    </button>
                  )}
                  {sprint.status === 'Ready' || sprint.status === 'Planned' ? (
                    <button
                      type="button"
                      className="primary-button"
                      style={{ padding: '4px 10px', fontSize: 11 }}
                      disabled={busy}
                      onClick={() => void handleTransition(sprint.sprint_id, 'start')}
                    >
                      <Play size={12} /> Start
                    </button>
                  ) : sprint.status === 'Active' ? (
                    <>
                      <button
                        type="button"
                        className="secondary-button"
                        style={{ padding: '4px 10px', fontSize: 11 }}
                        disabled={busy}
                        onClick={() => void handleTransition(sprint.sprint_id, 'pause')}
                      >
                        <Pause size={12} /> Pause
                      </button>
                      <button
                        type="button"
                        className="primary-button"
                        style={{ padding: '4px 10px', fontSize: 11 }}
                        disabled={busy}
                        onClick={() => void handleTransition(sprint.sprint_id, 'complete')}
                      >
                        Complete
                      </button>
                    </>
                  ) : null}
                  {assigned.length >= 2 && (
                    <button
                      type="button"
                      className="secondary-button"
                      style={{ padding: '4px 10px', fontSize: 11 }}
                      disabled={busy}
                      onClick={() => void handleSplit(sprint)}
                    >
                      <Split size={12} /> Split
                    </button>
                  )}
                </div>
              </div>

              {assigned.length === 0 ? (
                <p style={{ fontSize: 12, color: '#797b88' }}>No work items assigned to this sprint.</p>
              ) : (
                <div style={{ display: 'grid', gap: 6 }}>
                  {assigned.map(item => (
                    <div
                      key={item.work_item_id}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        padding: '8px 10px',
                        borderRadius: 6,
                        background: '#15161c',
                        border: '1px solid #2b2d35',
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <span className="pill" style={{ fontSize: 10 }}>{item.ref_code}</span>
                        <span>{item.title}</span>
                      </div>
                      <select
                        aria-label={`Move ${item.ref_code} to sprint`}
                        value={item.sprint_id ?? ''}
                        disabled={busy}
                        onChange={e => void handleMoveItem(item.work_item_id, e.target.value || null)}
                        style={{ fontSize: 11, padding: '2px 6px' }}
                      >
                        <option value="">Unassigned</option>
                        {sprints.map(s => (
                          <option key={s.sprint_id} value={s.sprint_id}>{s.name}</option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })
      )}
    </div>
  );
}
