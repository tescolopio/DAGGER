import { useState } from 'react';
import { AlertTriangle, Check, Cpu, GripVertical, Lock, MessageSquareWarning, Play, RefreshCw, Sparkles, Terminal } from 'lucide-react';
import type { AssignmentDecision, BacklogReadiness, FailoverEvent, FallbackAlert, KanbanLifecycleColumn, ProjectRecord, Task, TaskStatus } from '../types';

const columns: { status: TaskStatus; dot: string }[] = [
  { status: 'Backlog', dot: 'muted' }, { status: 'Planning', dot: 'purple' },
  { status: 'Running', dot: 'blue' }, { status: 'DoD Audit', dot: 'yellow' },
  { status: 'Review', dot: 'yellow' }, { status: 'Done', dot: 'green' },
  { status: 'Failed', dot: 'red' },
];

const lifecycleColumns: { column: KanbanLifecycleColumn; dot: string }[] = [
  { column: 'Discovery', dot: 'purple' },
  { column: 'Awaiting User', dot: 'yellow' },
  { column: 'Backlog', dot: 'muted' },
  { column: 'Refinement', dot: 'purple' },
  { column: 'Ready', dot: 'blue' },
  { column: 'In Progress', dot: 'blue' },
  { column: 'Blocked', dot: 'red' },
  { column: 'Review', dot: 'yellow' },
  { column: 'Done', dot: 'green' },
];

function mapTaskToLifecycleColumn(task: Task): KanbanLifecycleColumn {
  if (task.lifecycle_column) {
    const match = lifecycleColumns.find(c => c.column === task.lifecycle_column);
    if (match) return match.column;
  }
  if (task.work_item_type === 'project_setup') return 'Discovery';
  if (task.blocking_reason || (task.pending_decision_count ?? 0) > 0) return 'Blocked';
  switch (task.status) {
    case 'Backlog':
      return task.readiness === 'needs_clarification' ? 'Awaiting User' : task.readiness === 'ready' ? 'Ready' : 'Backlog';
    case 'Planning':
      return 'Refinement';
    case 'Running':
    case 'DoD Audit':
      return 'In Progress';
    case 'Review':
      return 'Review';
    case 'Done':
      return 'Done';
    case 'Failed':
      return 'Blocked';
    default:
      return 'Backlog';
  }
}

function readinessLabel(readiness?: BacklogReadiness): string {
  switch (readiness) {
    case 'reviewing':
      return 'Reviewing…';
    case 'ready':
      return 'Ready';
    case 'needs_clarification':
      return 'Needs Clarification';
    case 'error':
      return 'Review Error';
    default:
      return 'Unreviewed';
  }
}

function readinessClass(readiness?: BacklogReadiness): string {
  switch (readiness) {
    case 'ready':
      return 'ready';
    case 'needs_clarification':
      return 'needs-clarification';
    case 'reviewing':
      return 'reviewing';
    case 'error':
      return 'error';
    default:
      return 'unreviewed';
  }
}

export default function KanbanBoard({
  tasks,
  onMove,
  onApprove,
  selectedTaskId,
  onSelectTask,
  onOpenDetail,
  assignmentsByTask,
  failoversByTask,
  onQuickReassign,
  fallbackAlerts = [],
  projects = [],
  onOpenDiscovery,
  onOpenPlan,
}: {
  tasks: Task[];
  onMove: (id: string, status: TaskStatus) => void;
  onApprove: (id: string) => void;
  onGroom?: (id: string) => Promise<void> | void;
  onClarify?: (id: string, answer: string) => Promise<void> | void;
  selectedTaskId?: string | null;
  onSelectTask?: (task: Task) => void;
  onOpenDetail?: (task: Task) => void;
  assignmentsByTask?: Record<string, AssignmentDecision>;
  failoversByTask?: Record<string, FailoverEvent[]>;
  onQuickReassign?: (task: Task) => void;
  fallbackAlerts?: FallbackAlert[];
  projects?: ProjectRecord[];
  onOpenDiscovery?: (projectId: string) => void;
  onOpenPlan?: (projectId: string) => void;
}) {
  const [boardMode, setBoardMode] = useState<'execution' | 'lifecycle'>('execution');
  const [projectFilter, setProjectFilter] = useState('');
  const [sprintFilter, setSprintFilter] = useState('');
  const [epicFilter, setEpicFilter] = useState('');
  const [typeFilter, setTypeFilter] = useState('');

  const sprintOptions = Array.from(new Set(tasks.map(t => t.sprint_name || t.sprint_id).filter(Boolean))) as string[];
  const epicOptions = Array.from(new Set(tasks.map(t => t.epic_ref).filter(Boolean))) as string[];
  const typeOptions = Array.from(new Set(tasks.map(t => t.work_item_type).filter(Boolean))) as string[];

  const filteredTasks = tasks.filter(t => {
    if (projectFilter && t.project_id !== projectFilter) return false;
    if (sprintFilter && (t.sprint_name || t.sprint_id) !== sprintFilter) return false;
    if (epicFilter && t.epic_ref !== epicFilter) return false;
    if (typeFilter && t.work_item_type !== typeFilter) return false;
    return true;
  });

  const activeColumns =
    boardMode === 'execution'
      ? columns.map(c => ({ key: c.status, label: c.status, dot: c.dot, status: c.status as TaskStatus | undefined }))
      : lifecycleColumns.map(c => ({ key: c.column, label: c.column, dot: c.dot, status: undefined as TaskStatus | undefined }));

  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <div className="panel" style={{ padding: '10px 14px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <div className="view-mode-tabs" role="tablist" aria-label="Kanban board mode">
            <button
              type="button"
              role="tab"
              aria-selected={boardMode === 'execution'}
              className={`view-mode-tab ${boardMode === 'execution' ? 'active' : ''}`}
              onClick={() => setBoardMode('execution')}
            >
              Execution
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={boardMode === 'lifecycle'}
              className={`view-mode-tab ${boardMode === 'lifecycle' ? 'active' : ''}`}
              onClick={() => setBoardMode('lifecycle')}
            >
              Lifecycle
            </button>
          </div>
          {projects.length > 0 && (
            <select aria-label="Filter by project" value={projectFilter} onChange={e => setProjectFilter(e.target.value)}>
              <option value="">All Projects</option>
              {projects.map(p => (
                <option key={p.project_id} value={p.project_id}>{p.name}</option>
              ))}
            </select>
          )}
          {sprintOptions.length > 0 && (
            <select aria-label="Filter by sprint" value={sprintFilter} onChange={e => setSprintFilter(e.target.value)}>
              <option value="">All Sprints</option>
              {sprintOptions.map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          )}
          {epicOptions.length > 0 && (
            <select aria-label="Filter by epic" value={epicFilter} onChange={e => setEpicFilter(e.target.value)}>
              <option value="">All Epics</option>
              {epicOptions.map(ep => <option key={ep} value={ep}>{ep}</option>)}
            </select>
          )}
          {typeOptions.length > 0 && (
            <select aria-label="Filter by type" value={typeFilter} onChange={e => setTypeFilter(e.target.value)}>
              <option value="">All Types</option>
              {typeOptions.map(tp => <option key={tp} value={tp}>{tp}</option>)}
            </select>
          )}
        </div>
        <span style={{ fontSize: 12, color: '#8d8e9a' }}>{filteredTasks.length} shown</span>
      </div>

      <div className="board">
      {activeColumns.map(column => {
        const items =
          boardMode === 'execution'
            ? filteredTasks.filter(task => task.status === column.status)
            : filteredTasks.filter(task => mapTaskToLifecycleColumn(task) === column.key);
        return (
          <section
            className="board-column"
            key={column.key}
            onDragOver={event => event.preventDefault()}
            onDrop={event => {
              event.preventDefault();
              const id = event.dataTransfer.getData('text/plain');
              if (id && column.status && column.status !== 'Done') onMove(id, column.status);
            }}
          >
            <div className="column-heading">
              <span className={`status-dot ${column.dot}`} />
              {column.label}
              <span className="count">{items.length}</span>
            </div>
            <div className="column-content">
              {items.map(task => {
                const isBacklog = task.status === 'Backlog';
                const questions = task.backlog_review?.questions ?? [];
                const assignment = assignmentsByTask?.[task.task_id];
                const taskFailovers = failoversByTask?.[task.task_id] ?? [];
                const taskFallbacks = fallbackAlerts.filter(
                  a => (a.task_id && a.task_id === task.task_id) || (a.run_id && task.run_id && a.run_id === task.run_id),
                );

                return (
                  <article
                    className={`task-card ${selectedTaskId === task.task_id ? 'selected' : ''} ${onOpenDetail ? 'task-card-clickable' : ''}`}
                    key={task.task_id}
                    onClick={event => {
                      if (!onOpenDetail) return;
                      const target = event.target as HTMLElement;
                      if (target.closest('button, select, input, textarea, a, .task-drag-handle')) return;
                      onOpenDetail(task);
                    }}
                  >
                    <div className="task-id-row">
                      <div className="task-id-left">
                        {taskFallbacks.length > 0 && (
                          <span
                            className="pill"
                            style={{
                              background: 'rgba(245, 158, 11, 0.18)',
                              border: '1px solid rgba(245, 158, 11, 0.5)',
                              color: '#fcd34d',
                              fontSize: '0.7rem',
                              padding: '1px 6px',
                            }}
                            title={`${taskFallbacks[0].fallback_mode}: ${taskFallbacks[0].reason}`}
                          >
                            Fallback ({taskFallbacks[0].fallback_mode})
                          </span>
                        )}
                        <span
                          className="task-drag-handle"
                          draggable
                          title="Drag to move column"
                          aria-label="Drag to move column"
                          onDragStart={event => {
                            event.stopPropagation();
                            event.dataTransfer.setData('text/plain', task.task_id);
                            event.dataTransfer.effectAllowed = 'move';
                          }}
                          onClick={event => event.stopPropagation()}
                        >
                          <GripVertical size={13} />
                        </span>
                        <div className="task-id">{task.ref_code || `TASK-${task.task_id.slice(0, 6).toUpperCase()}`}</div>
                      </div>
                      {onSelectTask && (
                        <button
                          type="button"
                          className="task-activity-btn"
                          onClick={event => {
                            event.stopPropagation();
                            onSelectTask(task);
                          }}
                          title="Open Card Terminal & Live Graph"
                        >
                          <Terminal size={12} /> Activity
                        </button>
                      )}
                    </div>

                    {isBacklog && (
                      <div className="task-readiness-row">
                        <span className={`readiness-badge ${readinessClass(task.readiness)}`}>
                          {readinessLabel(task.readiness)}
                        </span>
                      </div>
                    )}

                    <h3 className="task-card-title">{task.title}</h3>
                    <p className="task-card-description">{task.description}</p>

                    {(task.work_item_type ||
                      task.epic_ref ||
                      task.sprint_name ||
                      task.blocking_reason ||
                      (task.pending_decision_count ?? 0) > 0 ||
                      (task.dependency_refs?.length ?? 0) > 0 ||
                      (task.requirement_refs?.length ?? 0) > 0) && (
                      <div className="mt-2 flex flex-wrap items-center gap-1 text-[10px]">
                        {task.work_item_type && (
                          <span className="pill" style={{ fontSize: 10, color: '#c4b5fd' }}>
                            {task.work_item_type === 'project_setup' ? 'Project Setup' : task.work_item_type}
                          </span>
                        )}
                        {task.epic_ref && <span className="pill" style={{ fontSize: 10 }}>Epic: {task.epic_ref}</span>}
                        {task.sprint_name && <span className="pill" style={{ fontSize: 10, color: '#93c5fd' }}>{task.sprint_name}</span>}
                        {(task.dependency_refs?.length ?? 0) > 0 && (
                          <span className="pill" style={{ fontSize: 10 }}>Deps: {task.dependency_refs!.length}</span>
                        )}
                        {(task.requirement_refs?.length ?? 0) > 0 && (
                          <span className="pill" style={{ fontSize: 10 }}>Reqs: {task.requirement_refs!.length}</span>
                        )}
                        {(task.pending_decision_count ?? 0) > 0 && (
                          <span className="pill" style={{ fontSize: 10, color: '#fcd34d' }}>
                            {task.pending_decision_count} decision(s)
                          </span>
                        )}
                        {task.blocking_reason && (
                          <span className="pill" style={{ fontSize: 10, color: '#fda4af' }} title={task.blocking_reason}>
                            Blocked
                          </span>
                        )}
                      </div>
                    )}

                    {(assignment || taskFailovers.length > 0) && (
                      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10px]">
                        {assignment && (
                          <span
                            className="inline-flex items-center gap-1 rounded border border-indigo-500/30 bg-indigo-500/10 px-1.5 py-0.5 font-mono text-indigo-300"
                            title={`Role: ${assignment.role} · Score: ${assignment.total_score.toFixed(2)}`}
                          >
                            <Cpu size={10} />
                            {assignment.selected_provider}/{assignment.selected_model}
                          </span>
                        )}
                        {taskFailovers.length > 0 && (
                          <span
                            className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/15 px-1.5 py-0.5 text-amber-300"
                            title={`Last failover: ${taskFailovers[0].reason}`}
                          >
                            <AlertTriangle size={10} />
                            {taskFailovers.length} failover{taskFailovers.length > 1 ? 's' : ''}
                          </span>
                        )}
                        {onQuickReassign && task.run_id && (
                          <button
                            type="button"
                            onClick={event => {
                              event.stopPropagation();
                              onQuickReassign(task);
                            }}
                            className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-800/80 px-1.5 py-0.5 text-zinc-300 hover:bg-zinc-700"
                            title="Quick manual reassignment"
                          >
                            <RefreshCw size={10} />
                            Reassign
                          </button>
                        )}
                      </div>
                    )}

                    {questions.length > 0 && (isBacklog || task.status === 'Review' || task.status === 'Failed') && (
                      <button
                        type="button"
                        className="kanban-questions-badge"
                        onClick={event => {
                          event.stopPropagation();
                          onOpenDetail?.(task);
                        }}
                      >
                        <MessageSquareWarning size={12} />
                        {questions.length} {questions.length === 1 ? 'question' : 'questions'} · Click to review
                      </button>
                    )}

                    {task.work_item_type === 'project_setup' ? (
                      onOpenDiscovery && task.project_id && (
                        <button
                          type="button"
                          className="approve-button"
                          onClick={event => {
                            event.stopPropagation();
                            onOpenDiscovery(task.project_id!);
                          }}
                        >
                          <Sparkles size={13} /> Open Discovery
                        </button>
                      )
                    ) : task.development_authorized === false ? (
                      <button
                        type="button"
                        className="secondary-button"
                        style={{ width: '100%', marginTop: 8, fontSize: 11 }}
                        onClick={event => {
                          event.stopPropagation();
                          if (task.project_id && onOpenPlan) onOpenPlan(task.project_id);
                        }}
                      >
                        <Lock size={12} /> Awaiting Plan Auth
                      </button>
                    ) : (
                      <>
                        {task.status === 'Planning' && !task.run_id && (
                          <button
                            type="button"
                            className="approve-button"
                            onClick={event => {
                              event.stopPropagation();
                              onMove(task.task_id, 'Planning');
                            }}
                          >
                            <Play size={13} /> Start Planning
                          </button>
                        )}
                        {task.status === 'Review' && (
                          <button
                            type="button"
                            className="approve-button"
                            onClick={event => {
                              event.stopPropagation();
                              onApprove(task.task_id);
                            }}
                          >
                            <Check size={14} /> Approve
                          </button>
                        )}
                      </>
                    )}

                    <div className="task-footer">
                      <span>{task.milestones?.length || 0} milestones</span>
                      <label className="sr-only" htmlFor={`status-${task.task_id}`}>Move task</label>
                      <select
                        id={`status-${task.task_id}`}
                        value={task.status}
                        onClick={event => event.stopPropagation()}
                        onChange={event => onMove(task.task_id, event.target.value as TaskStatus)}
                      >
                        {columns.map(option => (
                          <option
                            value={option.status}
                            key={option.status}
                            disabled={option.status === 'Done' && task.status !== 'Done'}
                          >
                            {option.status}
                          </option>
                        ))}
                      </select>
                    </div>
                  </article>
                );
              })}
              {!items.length && <div className="column-empty">No tasks</div>}
            </div>
          </section>
        );
      })}
      </div>
    </div>
  );
}
