import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  LoaderCircle,
  Plus,
  RefreshCw,
} from 'lucide-react';
import { api } from '../api';
import type { BacklogTreeNode, SprintRecord, WorkItem, WorkItemType } from '../types';

const WORK_ITEM_TYPES: WorkItemType[] = [
  'release',
  'epic',
  'user_story',
  'task',
  'subtask',
  'project_setup',
  'research',
  'architecture_decision',
  'technical_task',
  'bug',
  'change_request',
  'security_review',
  'quality_assurance',
  'documentation',
  'deployment',
  'user_decision',
  'maintenance',
  'technical_debt',
];

export default function BacklogHierarchyView({ projectId }: { projectId: string }) {
  const [tree, setTree] = useState<BacklogTreeNode[]>([]);
  const [sprints, setSprints] = useState<SprintRecord[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [typeFilter, setTypeFilter] = useState('');
  const [sprintFilter, setSprintFilter] = useState('');
  const [search, setSearch] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showAdd, setShowAdd] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [newType, setNewType] = useState<WorkItemType>('task');
  const [newParentId, setNewParentId] = useState('');

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [treeRes, sprintRes] = await Promise.all([
        api.projects.getBacklogTree(projectId),
        api.projects.listSprints(projectId),
      ]);
      setTree(treeRes);
      setSprints(sprintRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load backlog hierarchy.');
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim()) return;
    setBusy(true);
    setError('');
    try {
      await api.projects.createWorkItem(projectId, {
        title: newTitle.trim(),
        description: newDesc.trim(),
        item_type: newType,
        parent_id: newParentId.trim() || null,
      });
      setNewTitle('');
      setNewDesc('');
      setNewParentId('');
      setShowAdd(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create work item.');
    } finally {
      setBusy(false);
    }
  };

  const handleUpdateStatus = async (item: WorkItem, status: string) => {
    setBusy(true);
    setError('');
    try {
      await api.projects.updateWorkItem(projectId, item.work_item_id, { status });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update work item.');
    } finally {
      setBusy(false);
    }
  };

  const matchesFilter = (item: WorkItem): boolean => {
    if (typeFilter && item.item_type !== typeFilter) return false;
    if (sprintFilter && item.sprint_id !== sprintFilter) return false;
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      if (
        !item.title.toLowerCase().includes(q) &&
        !item.ref_code.toLowerCase().includes(q) &&
        !item.description.toLowerCase().includes(q)
      ) {
        return false;
      }
    }
    return true;
  };

  const renderNode = (node: BacklogTreeNode, depth = 0) => {
    const { item, children } = node;
    const isExpanded = expanded[item.work_item_id] ?? depth < 2;
    const selfMatches = matchesFilter(item);
    const hasChildren = children.length > 0;
    if (!selfMatches && !hasChildren) return null;

    const sprintName = sprints.find(s => s.sprint_id === item.sprint_id)?.name;

    return (
      <div key={item.work_item_id} style={{ marginLeft: depth * 18 }}>
        <div
          className="panel"
          style={{
            padding: '10px 12px',
            marginBottom: 6,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flex: 1, minWidth: 240 }}>
            {hasChildren ? (
              <button
                type="button"
                className="icon-button"
                onClick={() =>
                  setExpanded(prev => ({ ...prev, [item.work_item_id]: !isExpanded }))
                }
                aria-label={isExpanded ? 'Collapse' : 'Expand'}
              >
                {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              </button>
            ) : (
              <span style={{ width: 22 }} />
            )}
            <span className="pill" style={{ fontSize: 10, fontWeight: 700 }}>{item.ref_code}</span>
            <span className="pill" style={{ fontSize: 10, color: '#c4b5fd' }}>{item.item_type}</span>
            <strong style={{ fontSize: 13 }}>{item.title}</strong>
            {sprintName && (
              <span className="pill" style={{ fontSize: 10, color: '#93c5fd' }}>{sprintName}</span>
            )}
            {item.blocking_ids && item.blocking_ids.length > 0 && (
              <span className="pill" style={{ fontSize: 10, color: '#fda4af' }}>
                <AlertTriangle size={10} /> Blocking {item.blocking_ids.length}
              </span>
            )}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 11, color: '#8d8e9a' }}>
            {item.recommended_role && <span>Role: {item.recommended_role}</span>}
            {item.estimate_confidence && <span className="pill">{item.estimate_confidence}</span>}
            {item.dependencies && item.dependencies.length > 0 && (
              <span>Deps: {item.dependencies.length}</span>
            )}
            <select
              aria-label={`Status for ${item.ref_code}`}
              value={item.status}
              disabled={busy}
              onChange={e => void handleUpdateStatus(item, e.target.value)}
              style={{ fontSize: 11, padding: '3px 6px' }}
            >
              <option value="Backlog">Backlog</option>
              <option value="Planning">Planning</option>
              <option value="Running">Running</option>
              <option value="Review">Review</option>
              <option value="Done">Done</option>
            </select>
          </div>
        </div>
        {hasChildren && isExpanded && children.map(child => renderNode(child, depth + 1))}
      </div>
    );
  };

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="panel" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <input
            value={search}
            onChange={e => setSearch(e.target.value)}
            placeholder="Search ref or title..."
            style={{ width: 180 }}
          />
          <select value={typeFilter} onChange={e => setTypeFilter(e.target.value)}>
            <option value="">All Types</option>
            {WORK_ITEM_TYPES.map(t => (
              <option key={t} value={t}>{t}</option>
            ))}
          </select>
          <select value={sprintFilter} onChange={e => setSprintFilter(e.target.value)}>
            <option value="">All Sprints</option>
            {sprints.map(s => (
              <option key={s.sprint_id} value={s.sprint_id}>{s.name}</option>
            ))}
          </select>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="secondary-button" onClick={() => void loadAll()} disabled={loading || busy}>
            <RefreshCw size={14} /> Refresh
          </button>
          <button type="button" className="primary-button" onClick={() => setShowAdd(v => !v)}>
            <Plus size={14} /> Add Work Item
          </button>
        </div>
      </div>

      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>Dismiss</button>
        </div>
      )}

      {showAdd && (
        <form className="panel" style={{ padding: 14, display: 'grid', gap: 10 }} onSubmit={e => void handleCreate(e)}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr 1fr', gap: 8 }}>
            <select value={newType} onChange={e => setNewType(e.target.value as WorkItemType)}>
              {WORK_ITEM_TYPES.map(t => (
                <option key={t} value={t}>{t}</option>
              ))}
            </select>
            <input
              value={newTitle}
              onChange={e => setNewTitle(e.target.value)}
              placeholder="Specific, actionable title..."
              required
            />
            <input
              value={newParentId}
              onChange={e => setNewParentId(e.target.value)}
              placeholder="Parent ID (optional)"
            />
          </div>
          <textarea
            rows={2}
            value={newDesc}
            onChange={e => setNewDesc(e.target.value)}
            placeholder="Description & acceptance criteria..."
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="secondary-button" onClick={() => setShowAdd(false)}>Cancel</button>
            <button type="submit" className="primary-button" disabled={busy}>Create Item</button>
          </div>
        </form>
      )}

      {loading ? (
        <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
          <LoaderCircle size={16} className="spin" /> Loading backlog hierarchy...
        </div>
      ) : tree.length === 0 ? (
        <div className="panel" style={{ padding: 24, color: '#8d8e9a', fontSize: 13 }}>
          No work items in the backlog yet.
        </div>
      ) : (
        <div>{tree.map(node => renderNode(node, 0))}</div>
      )}
    </div>
  );
}
