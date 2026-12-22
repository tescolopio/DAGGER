import { useEffect, useRef, useState } from 'react';
import {
  Check,
  Copy,
  LoaderCircle,
  MessageSquareWarning,
  Play,
  RefreshCw,
  Terminal,
  X,
} from 'lucide-react';
import type { AssignmentDecision, BacklogReadiness, FailoverEvent, QuestionAnswer, Task, TaskStatus } from '../types';

const STATUS_OPTIONS: TaskStatus[] = [
  'Backlog',
  'Planning',
  'Running',
  'DoD Audit',
  'Review',
  'Done',
  'Failed',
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

function CopyButton({
  text,
  label = 'Copy',
  className = '',
}: {
  text: string;
  label?: string;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Fallback for non-HTTPS or restricted clipboard contexts
      const textarea = document.createElement('textarea');
      textarea.value = text;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      try {
        document.execCommand('copy');
        setCopied(true);
        if (timerRef.current !== null) window.clearTimeout(timerRef.current);
        timerRef.current = window.setTimeout(() => setCopied(false), 1600);
      } finally {
        document.body.removeChild(textarea);
      }
    }
  };

  return (
    <button
      type="button"
      className={`copy-icon-btn ${copied ? 'copied' : ''} ${className}`}
      onClick={() => void handleCopy()}
      title={copied ? 'Copied!' : label}
      aria-label={copied ? 'Copied!' : label}
    >
      {copied ? <Check size={12} /> : <Copy size={12} />}
      <span>{copied ? 'Copied' : label}</span>
    </button>
  );
}

export default function TaskDetailModal({
  task,
  onClose,
  onPatchTask,
  onMove,
  onGroom,
  onClarify,
  onApprove,
  onOpenActivity,
  assignment,
  failovers = [],
  fallbackAlerts = [],
  onReassign,
}: {
  task: Task | null;
  onClose: () => void;
  onPatchTask: (
    id: string,
    changes: Partial<{ title: string; description: string; status: TaskStatus; auto_promote: boolean }>,
  ) => Promise<void>;
  onMove: (id: string, status: TaskStatus) => Promise<void> | void;
  onGroom: (id: string) => Promise<void>;
  onClarify: (
    id: string,
    payload: { answer?: string; question_answers?: QuestionAnswer[]; note?: string },
  ) => Promise<void>;
  onApprove: (id: string) => Promise<void> | void;
  onOpenActivity: (task: Task) => void;
  assignment?: AssignmentDecision | null;
  failovers?: FailoverEvent[];
  fallbackAlerts?: import('../types').FallbackAlert[];
  onReassign?: (payload: {
    task_id: string;
    run_id: string;
    role: string;
    responsibility?: string;
    target_provider_id?: string;
    target_model_id?: string;
  }) => Promise<void>;
}) {
  const [titleDraft, setTitleDraft] = useState('');
  const [descriptionDraft, setDescriptionDraft] = useState('');
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [note, setNote] = useState('');
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [localError, setLocalError] = useState('');
  const [reassignProvider, setReassignProvider] = useState('');
  const [reassignModel, setReassignModel] = useState('');

  const prevTaskIdRef = useRef<string | null>(null);
  const prevTitleRef = useRef<string>('');
  const prevDescRef = useRef<string>('');

  // Sync drafts when switching tasks, or when server updates arrive and local draft is clean
  useEffect(() => {
    if (!task) {
      prevTaskIdRef.current = null;
      return;
    }
    const switchedTask = prevTaskIdRef.current !== task.task_id;
    if (switchedTask) {
      prevTaskIdRef.current = task.task_id;
      prevTitleRef.current = task.title;
      prevDescRef.current = task.description;
      setTitleDraft(task.title);
      setDescriptionDraft(task.description);
      setAnswers({});
      setNote('');
      setLocalError('');
      return;
    }

    if (titleDraft === prevTitleRef.current && task.title !== prevTitleRef.current) {
      setTitleDraft(task.title);
    }
    prevTitleRef.current = task.title;

    if (descriptionDraft === prevDescRef.current && task.description !== prevDescRef.current) {
      setDescriptionDraft(task.description);
    }
    prevDescRef.current = task.description;
  }, [task, titleDraft, descriptionDraft]);

  // Close on Escape
  useEffect(() => {
    if (!task) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busyAction) {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [task, busyAction, onClose]);

  if (!task) return null;

  const shortId = `TASK-${task.task_id.slice(0, 6).toUpperCase()}`;
  const review = task.backlog_review;
  const questions = review?.questions ?? [];
  const answeredQuestions = review?.answered_questions ?? [];
  const hasQuestionsSection = questions.length > 0 || answeredQuestions.length > 0;
  const isDirty = titleDraft !== task.title || descriptionDraft !== task.description;
  const isBusy = busyAction !== null;
  const isReviewing = task.readiness === 'reviewing';

  const answeredMap = new Map(answeredQuestions.map(qa => [qa.question.trim(), qa.answer]));
  const canClarify =
    task.status === 'Backlog' ||
    ((task.status === 'Review' || task.status === 'Failed') && questions.length > 0);

  const filledAnswers: QuestionAnswer[] = questions
    .map(q => ({ question: q, answer: (answers[q.trim()] ?? '').trim() }))
    .filter(qa => qa.answer.length > 0);

  const canSubmitClarification = canClarify && (filledAnswers.length > 0 || note.trim().length > 0);

  const runBusy = async (key: string, fn: () => Promise<void> | void) => {
    setBusyAction(key);
    setLocalError('');
    try {
      await fn();
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : 'Request failed.');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveDetails = async () => {
    const trimmedTitle = titleDraft.trim();
    if (!trimmedTitle) return;
    await runBusy('save', async () => {
      await onPatchTask(task.task_id, {
        title: trimmedTitle,
        description: descriptionDraft,
      });
      setTitleDraft(trimmedTitle);
    });
  };

  const handleSubmitClarifications = async () => {
    if (!canSubmitClarification) return;
    await runBusy('clarify', async () => {
      await onClarify(task.task_id, {
        question_answers: filledAnswers.length > 0 ? filledAnswers : undefined,
        note: note.trim() || undefined,
      });
      setAnswers({});
      setNote('');
    });
  };

  const hasGroundedSpec = Boolean(
    review &&
      (review.summary ||
        review.refined_spec ||
        review.acceptance_criteria.length > 0 ||
        review.target_paths.length > 0 ||
        review.missing_requirements.length > 0),
  );

  return (
    <div
      className="task-detail-backdrop"
      onMouseDown={event => {
        if (event.target === event.currentTarget && !isBusy) {
          onClose();
        }
      }}
    >
      <aside
        className="task-detail-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="task-detail-title"
      >
        <header className="task-detail-header">
          <div className="task-detail-id-group">
            <span className="task-detail-id">{shortId}</span>
            <CopyButton text={task.task_id} label="Copy ID" />
            <span className={`readiness-badge ${readinessClass(task.readiness)}`}>
              {readinessLabel(task.readiness)}
            </span>
          </div>
          <button
            type="button"
            className="icon-button"
            onClick={onClose}
            disabled={isBusy}
            aria-label="Close task details"
          >
            <X size={17} />
          </button>
        </header>

        <div className="task-detail-controls">
          <label className="task-detail-control-item">
            <span>Status</span>
            <select
              value={task.status}
              disabled={isBusy}
              onChange={event =>
                void runBusy('status', () => onMove(task.task_id, event.target.value as TaskStatus))
              }
            >
              {STATUS_OPTIONS.map(option => (
                <option
                  key={option}
                  value={option}
                  disabled={option === 'Done' && task.status !== 'Done'}
                >
                  {option}
                </option>
              ))}
            </select>
          </label>

          <label className="task-detail-checkbox">
            <input
              type="checkbox"
              checked={Boolean(task.auto_promote)}
              disabled={isBusy}
              onChange={event =>
                void runBusy('auto_promote', () =>
                  onPatchTask(task.task_id, { auto_promote: event.target.checked }),
                )
              }
            />
            <span>Auto-promote</span>
          </label>

          <div className="task-detail-action-buttons">
            {task.status === 'Backlog' && (
              <button
                type="button"
                className="secondary-button intake-btn-xs"
                disabled={isBusy || isReviewing}
                onClick={() => void runBusy('groom', () => onGroom(task.task_id))}
              >
                {busyAction === 'groom' || isReviewing ? (
                  <LoaderCircle size={12} className="spin" />
                ) : (
                  <RefreshCw size={12} />
                )}
                Re-check Readiness
              </button>
            )}

            {task.status === 'Planning' && !task.run_id && (
              <button
                type="button"
                className="primary-button intake-btn-xs"
                disabled={isBusy}
                onClick={() => void runBusy('plan', () => onMove(task.task_id, 'Planning'))}
              >
                <Play size={12} /> Start Planning
              </button>
            )}

            {task.status === 'Review' && (
              <button
                type="button"
                className="primary-button intake-btn-xs"
                disabled={isBusy}
                onClick={() => void runBusy('approve', () => onApprove(task.task_id))}
              >
                <Check size={12} /> Approve
              </button>
            )}

            <button
              type="button"
              className="secondary-button intake-btn-xs"
              onClick={() => onOpenActivity(task)}
            >
              <Terminal size={12} /> Open Activity Terminal
            </button>
          </div>
        </div>

        <div className="task-detail-body">
          {task && fallbackAlerts.filter(a => (a.task_id && a.task_id === task.task_id) || (a.run_id && task.run_id && a.run_id === task.run_id)).length > 0 && (
            <div
              className="fallback-alert-callout"
              style={{
                background: 'rgba(245, 158, 11, 0.12)',
                border: '1px solid rgba(245, 158, 11, 0.4)',
                borderRadius: 8,
                padding: '10px 12px',
                marginBottom: 12,
                color: '#fcd34d',
                fontSize: '0.85rem',
              }}
            >
              <strong>Fallback / Degraded Mode Active</strong>
              {fallbackAlerts
                .filter(a => (a.task_id && a.task_id === task.task_id) || (a.run_id && task.run_id && a.run_id === task.run_id))
                .map((a, idx) => (
                  <div key={`${a.timestamp}-${idx}`} style={{ marginTop: 4 }}>
                    <code>{a.fallback_mode}</code>
                    {a.previous_provider || a.provider ? ` (${a.previous_provider || 'unknown'} → ${a.provider || 'fallback'})` : ''}: {a.reason}
                  </div>
                ))}
            </div>
          )}
          {localError && (
            <div className="error-banner" role="alert">
              {localError}
              <button type="button" aria-label="Dismiss error" onClick={() => setLocalError('')}>
                <X size={15} />
              </button>
            </div>
          )}
          {(task.ref_code ||
            task.work_item_type ||
            task.epic_ref ||
            task.parent_id ||
            task.sprint_name ||
            (task.requirement_refs?.length ?? 0) > 0 ||
            (task.dependency_refs?.length ?? 0) > 0 ||
            task.blocking_reason ||
            (task.pending_decision_count ?? 0) > 0 ||
            task.development_authorized !== undefined) && (
            <section className="task-detail-section">
              <div className="task-detail-section-header">
                <h3>Project Lifecycle Metadata</h3>
                {task.development_authorized !== undefined && (
                  <span className="pill" style={{ fontSize: 11, color: task.development_authorized ? '#6ee7b7' : '#fcd34d' }}>
                    {task.development_authorized ? 'Development Authorized' : 'Awaiting Authorization'}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, fontSize: 12, color: '#b8bac4' }}>
                {task.ref_code && <span className="pill">Ref: {task.ref_code}</span>}
                {task.work_item_type && <span className="pill">Type: {task.work_item_type}</span>}
                {task.epic_ref && <span className="pill">Epic: {task.epic_ref}</span>}
                {task.parent_id && <span className="pill">Parent: {task.parent_id}</span>}
                {task.sprint_name && <span className="pill">Sprint: {task.sprint_name}</span>}
                {(task.pending_decision_count ?? 0) > 0 && (
                  <span className="pill" style={{ color: '#fcd34d' }}>Pending Decisions: {task.pending_decision_count}</span>
                )}
                {task.blocking_reason && (
                  <span className="pill" style={{ color: '#fda4af' }}>Blocked: {task.blocking_reason}</span>
                )}
                {(task.requirement_refs?.length ?? 0) > 0 && (
                  <span className="pill">Reqs: {task.requirement_refs!.join(', ')}</span>
                )}
                {(task.dependency_refs?.length ?? 0) > 0 && (
                  <span className="pill">Deps: {task.dependency_refs!.join(', ')}</span>
                )}
              </div>
            </section>
          )}
          {hasQuestionsSection && (
            <section className="task-detail-section task-detail-questions-section">
              <div className="task-detail-section-header">
                <h3>
                  <MessageSquareWarning size={15} />
                  Clarifying Questions ({questions.length})
                </h3>
              </div>

              {questions.length > 0 && (
                <div className="task-detail-question-list">
                  {questions.map((question, idx) => {
                    const prevAnswer = answeredMap.get(question.trim());
                    return (
                      <div className="task-detail-question-card" key={`${idx}-${question.slice(0, 24)}`}>
                        <div className="task-detail-question-top">
                          <span className="task-detail-q-badge">Q{idx + 1}</span>
                          {prevAnswer && (
                            <span className="task-detail-answered-badge">
                              <Check size={11} /> Answered
                            </span>
                          )}
                          <CopyButton text={question} label="Copy" className="ml-auto" />
                        </div>
                        <p className="task-detail-question-text">{question}</p>
                        {canClarify && (
                          <textarea
                            className="task-detail-answer-input"
                            rows={2}
                            placeholder={`Answer Q${idx + 1}...`}
                            value={answers[question.trim()] ?? ''}
                            disabled={isBusy}
                            onChange={event => {
                              const val = event.target.value;
                              const key = question.trim();
                              setAnswers(prev => ({ ...prev, [key]: val }));
                              event.target.style.height = 'auto';
                              event.target.style.height = `${Math.min(event.target.scrollHeight, 220)}px`;
                            }}
                          />
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              {answeredQuestions.length > 0 && (
                <div className="task-detail-history">
                  <h4>Answered History</h4>
                  <div className="task-detail-history-pills">
                    {answeredQuestions.map((qa, idx) => (
                      <div className="task-detail-history-pill" key={`${idx}-${qa.question.slice(0, 20)}`}>
                        <div className="task-detail-history-q">
                          <strong>Q:</strong> {qa.question}
                        </div>
                        <div className="task-detail-history-a">
                          <strong>A:</strong> {qa.answer}
                        </div>
                        {qa.source === 'pm_agent' && (
                          <span className="pm-resolved-badge">
                            {qa.evidence ? `PM Resolved · ${qa.evidence}` : 'PM Resolved'}
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {canClarify && (
                <div className="task-detail-clarify-footer">
                  <input
                    type="text"
                    className="task-detail-note-input"
                    placeholder="Optional additional context or note..."
                    value={note}
                    disabled={isBusy}
                    onChange={event => setNote(event.target.value)}
                  />
                  <button
                    type="button"
                    className="primary-button"
                    disabled={isBusy || !canSubmitClarification}
                    onClick={() => void handleSubmitClarifications()}
                  >
                    {busyAction === 'clarify' ? (
                      <LoaderCircle size={14} className="spin" />
                    ) : (
                      <Check size={14} />
                    )}
                    Submit Answers ({filledAnswers.length}/{questions.length}) &amp; Re-check
                  </button>
                </div>
              )}
            </section>
          )}

          <section className="task-detail-section">
            <div className="task-detail-section-header">
              <h3 id="task-detail-title">Task Details</h3>
              <div className="task-detail-section-actions">
                <CopyButton text={descriptionDraft} label="Copy description" />
                <button
                  type="button"
                  className="primary-button intake-btn-xs"
                  disabled={!isDirty || !titleDraft.trim() || isBusy}
                  onClick={() => void handleSaveDetails()}
                >
                  {busyAction === 'save' ? <LoaderCircle size={12} className="spin" /> : <Check size={12} />}
                  Save Changes
                </button>
              </div>
            </div>

            <label className="task-detail-field">
              <span>Title</span>
              <input
                type="text"
                value={titleDraft}
                disabled={isBusy}
                onChange={event => setTitleDraft(event.target.value)}
              />
            </label>

            <label className="task-detail-field">
              <span>Description</span>
              <textarea
                rows={6}
                value={descriptionDraft}
                disabled={isBusy}
                onChange={event => setDescriptionDraft(event.target.value)}
              />
            </label>
          </section>

          {hasGroundedSpec && review && (
            <section className="task-detail-section task-detail-spec-section">
              <div className="task-detail-section-header">
                <h3>Grounded Spec &amp; Readiness Details</h3>
              </div>

              {review.summary && (
                <div className="task-detail-spec-block">
                  <h4>Summary</h4>
                  <p>{review.summary}</p>
                </div>
              )}

              {review.refined_spec && (
                <div className="task-detail-spec-block">
                  <h4>Refined Spec</h4>
                  <pre className="task-detail-spec-pre">{review.refined_spec}</pre>
                </div>
              )}

              {review.acceptance_criteria.length > 0 && (
                <div className="task-detail-spec-block">
                  <h4>Acceptance Criteria</h4>
                  <ul>
                    {review.acceptance_criteria.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}

              {review.target_paths.length > 0 && (
                <div className="task-detail-spec-block">
                  <h4>Target Paths</h4>
                  <ul className="task-detail-paths-list">
                    {review.target_paths.map((p, i) => (
                      <li key={i}>
                        <code>{p}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {review.missing_requirements.length > 0 && (
                <div className="task-detail-spec-block">
                  <h4>Missing Requirements</h4>
                  <ul>
                    {review.missing_requirements.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}
            </section>
          )}

          {(assignment || failovers.length > 0 || (onReassign && task.run_id)) && (
            <section className="mt-4 rounded-lg border border-zinc-800 bg-zinc-900/60 p-3 text-xs text-zinc-200">
              <h4 className="mb-2 text-sm font-semibold text-zinc-100">Dynamic Orchestration</h4>
              {assignment ? (
                <div className="mb-3 flex flex-col gap-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded bg-zinc-950/70 px-2.5 py-1.5">
                    <span>
                      Assigned: <strong className="font-mono text-indigo-300">{assignment.selected_provider}/{assignment.selected_model}</strong>
                      <span className="ml-2 text-zinc-400">({assignment.role})</span>
                    </span>
                    <span className="font-mono text-emerald-300">Score: {assignment.total_score.toFixed(2)}</span>
                  </div>
                  <div className="grid gap-x-4 gap-y-1 text-[11px] text-zinc-400 sm:grid-cols-2">
                    <span>Responsibility: {assignment.responsibility}</span>
                    <span>
                      Model developer: {assignment.model_developer}
                      {' '}({assignment.model_developer_confidence}; {assignment.model_developer_source})
                    </span>
                    <span>
                      Model version: {assignment.model_version_confidence === 'unknown' ? 'Not reported' : assignment.model_version}
                      {' '}({assignment.model_version_confidence})
                    </span>
                    <span>
                      Execution config: {assignment.execution_config_confidence === 'unknown' ? 'Not reported' : assignment.execution_config}
                      {' '}({assignment.execution_config_confidence})
                    </span>
                    <span>
                      Resource pool: {assignment.resource_pool_id} ({assignment.resource_pool_confidence})
                    </span>
                  </div>
                  {assignment.factor_scores.length > 0 && (
                    <div className="flex flex-col gap-1">
                      <div className="text-[11px] font-medium text-zinc-400">Assignment Decision Rationale</div>
                      {assignment.factor_scores.map(f => (
                        <div key={f.factor} className="grid grid-cols-12 items-center gap-2 text-[11px]">
                          <span className="col-span-4 truncate text-zinc-300">{f.factor}</span>
                          <div className="col-span-4 h-1.5 rounded-full bg-zinc-800 overflow-hidden">
                            <div
                              className="h-full bg-indigo-500"
                              style={{ width: `${Math.min(100, Math.max(0, Math.round(f.raw_score * 100)))}%` }}
                            />
                          </div>
                          <span className="col-span-4 truncate text-zinc-400" title={f.reason}>
                            {f.weighted_score.toFixed(2)} · {f.reason}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <p className="mb-2 text-zinc-400">No dynamic assignment decision recorded for this task yet.</p>
              )}

              {failovers.length > 0 && (
                <div className="mb-3 flex flex-col gap-1.5">
                  <div className="text-[11px] font-medium text-amber-300">Failover History ({failovers.length})</div>
                  {failovers.map(ev => (
                    <div key={ev.event_id} className="rounded border border-zinc-800 bg-zinc-950/70 px-2.5 py-1.5 text-[11px]">
                      <div className="flex items-center justify-between">
                        <span className="font-medium text-amber-300">{ev.reason}</span>
                        <span className="text-zinc-500">{new Date(ev.occurred_at).toLocaleString()}</span>
                      </div>
                      <div className="font-mono text-zinc-300">
                        {ev.from_provider}/{ev.from_model} → {ev.to_provider ? `${ev.to_provider}/${ev.to_model}` : 'Unassigned'}
                      </div>
                      {ev.error_detail && <div className="text-zinc-400">{ev.error_detail}</div>}
                    </div>
                  ))}
                </div>
              )}

              {onReassign && task.run_id && (
                <div className="flex flex-wrap items-center gap-2 border-t border-zinc-800 pt-2.5">
                  <input
                    type="text"
                    placeholder="Target provider (optional)"
                    value={reassignProvider}
                    onChange={e => setReassignProvider(e.target.value)}
                    className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-100"
                  />
                  <input
                    type="text"
                    placeholder="Target model (optional)"
                    value={reassignModel}
                    onChange={e => setReassignModel(e.target.value)}
                    className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-100"
                  />
                  <button
                    type="button"
                    disabled={busyAction === 'reassign'}
                    onClick={async () => {
                      if (!task.run_id) return;
                      setBusyAction('reassign');
                      setLocalError('');
                      try {
                        await onReassign({
                          task_id: task.task_id,
                          run_id: task.run_id,
                          role: assignment?.role ?? 'developer',
                          responsibility: `${task.title}: ${task.description ?? ''}`.trim(),
                          target_provider_id: reassignProvider.trim() || undefined,
                          target_model_id: reassignModel.trim() || undefined,
                        });
                      } catch (err) {
                        setLocalError(err instanceof Error ? err.message : 'Reassignment failed.');
                      } finally {
                        setBusyAction(null);
                      }
                    }}
                    className="rounded bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
                  >
                    {busyAction === 'reassign' ? 'Reassigning...' : 'Manual Reassign'}
                  </button>
                </div>
              )}
            </section>
          )}
        </div>
      </aside>
    </div>
  );
}
