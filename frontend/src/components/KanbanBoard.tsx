import { Check, GripVertical, MessageSquareWarning, Play, Terminal } from 'lucide-react';
import type { BacklogReadiness, Task, TaskStatus } from '../types';

const columns: { status: TaskStatus; dot: string }[] = [
  { status: 'Backlog', dot: 'muted' }, { status: 'Planning', dot: 'purple' },
  { status: 'Running', dot: 'blue' }, { status: 'DoD Audit', dot: 'yellow' },
  { status: 'Review', dot: 'yellow' }, { status: 'Done', dot: 'green' },
  { status: 'Failed', dot: 'red' },
];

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
}: {
  tasks: Task[];
  onMove: (id: string, status: TaskStatus) => void;
  onApprove: (id: string) => void;
  onGroom?: (id: string) => Promise<void> | void;
  onClarify?: (id: string, answer: string) => Promise<void> | void;
  selectedTaskId?: string | null;
  onSelectTask?: (task: Task) => void;
  onOpenDetail?: (task: Task) => void;
}) {
  return (
    <div className="board">
      {columns.map(column => {
        const items = tasks.filter(task => task.status === column.status);
        return (
          <section
            className="board-column"
            key={column.status}
            onDragOver={event => event.preventDefault()}
            onDrop={event => {
              event.preventDefault();
              const id = event.dataTransfer.getData('text/plain');
              if (id && column.status !== 'Done') onMove(id, column.status);
            }}
          >
            <div className="column-heading">
              <span className={`status-dot ${column.dot}`} />
              {column.status}
              <span className="count">{items.length}</span>
            </div>
            <div className="column-content">
              {items.map(task => {
                const isBacklog = task.status === 'Backlog';
                const questions = task.backlog_review?.questions ?? [];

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
                        <div className="task-id">TASK-{task.task_id.slice(0, 6).toUpperCase()}</div>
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
                  </article>
                );
              })}
              {!items.length && <div className="column-empty">No tasks</div>}
            </div>
          </section>
        );
      })}
    </div>
  );
}
