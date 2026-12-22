import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle, ArrowRight, Bot, Check, CheckCircle2, ChevronDown, ChevronRight,
  FileCode2, FolderGit2, LoaderCircle, MessageSquarePlus, Paperclip, Plus,
  RefreshCw, Send, Sparkles, Terminal, Upload, X,
} from 'lucide-react';
import { api } from '../api';
import type {
  BacklogReadiness,
  IntakeAttachment,
  IntakeMessage,
  IntakeProviderOption,
  IntakeThread,
  ProposedTask,
  QuestionAnswer,
  Task,
  TaskStatus,
} from '../types';

const ACCEPTED_FILE_TYPES = '.md,.txt,.json,.yaml,.yml,.py,.ts,.tsx,.js,.jsx,.css,.html,.csv,.toml,.sql,.sh';
const MAX_UPLOAD_BYTES = 200_000;
const MAX_TOTAL_UPLOAD_BYTES = 500_000;
const AUTO_PROMOTE_KEY = 'dagger.intake.auto_promote';
const CUSTOM_MODEL_SENTINEL = '__custom__';

const STARTER_PROMPTS = [
  'Assess this repo and draft a prioritized sprint backlog',
  'Help me scope a new feature with clear acceptance criteria',
  'Review attached spec and break it into ready-to-plan tasks',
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

export default function IntakeWorkspace({
  tasks,
  onRefresh,
  onMove,
  onGroom,
  onClarify,
  onOpenRegistry,
  onOpenBoard,
  onOpenTaskActivity,
}: {
  tasks: Task[];
  onRefresh: () => Promise<void> | void;
  onMove: (id: string, status: TaskStatus) => Promise<void> | void;
  onGroom: (id: string) => Promise<void> | void;
  onClarify: (id: string, answer: string) => Promise<void> | void;
  onOpenRegistry: () => void;
  onOpenBoard: () => void;
  onOpenTaskActivity: (task: Task) => void;
}) {
  const [providers, setProviders] = useState<IntakeProviderOption[]>([]);
  const [threads, setThreads] = useState<IntakeThread[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string>('');
  const [messages, setMessages] = useState<IntakeMessage[]>([]);
  const [loadingInit, setLoadingInit] = useState(true);
  const [loadingThread, setLoadingThread] = useState(false);
  const [sending, setSending] = useState(false);
  const [committingMsgId, setCommittingMsgId] = useState<string | null>(null);
  const [error, setError] = useState('');

  const [selectedProviderId, setSelectedProviderId] = useState<string>('');
  const [selectedModel, setSelectedModel] = useState<string>('');
  const [selectionMode, setSelectionMode] = useState<'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL'>('AUTOMATIC');
  const [allowFallback, setAllowFallback] = useState(false);
  const [customModelMode, setCustomModelMode] = useState(false);
  const [customModelInput, setCustomModelInput] = useState('');
  const [grillMode, setGrillMode] = useState(true);

  const [composerText, setComposerText] = useState('');
  const [attachments, setAttachments] = useState<IntakeAttachment[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [repoPopoverOpen, setRepoPopoverOpen] = useState(false);
  const [repoPathInput, setRepoPathInput] = useState('');

  const [autoPromote, setAutoPromote] = useState<boolean>(() => {
    try {
      const saved = window.localStorage.getItem(AUTO_PROMOTE_KEY);
      return saved === null ? true : saved === 'true';
    } catch {
      return true;
    }
  });

  // Per-proposal inline edits & selection
  const [proposalEdits, setProposalEdits] = useState<Record<string, { title: string; description: string }>>({});
  const [selectedProposals, setSelectedProposals] = useState<Record<string, boolean>>({});
  const [questionDrafts, setQuestionDrafts] = useState<Record<string, string>>({});

  // Drawer inline clarification answers
  const [clarifyInputs, setClarifyInputs] = useState<Record<string, string>>({});
  const [busyTaskIds, setBusyTaskIds] = useState<Record<string, boolean>>({});
  const [expandedDrawerTasks, setExpandedDrawerTasks] = useState<Record<string, boolean>>({});

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  const taskById = useMemo(() => new Map(tasks.map(t => [t.task_id, t])), [tasks]);

  const activeProviders = useMemo(
    () => providers.filter(p => p.active),
    [providers],
  );

  const currentProvider = useMemo(
    () => activeProviders.find(p => p.provider_id === selectedProviderId) ?? activeProviders[0] ?? null,
    [activeProviders, selectedProviderId],
  );

  const availableModels = useMemo(
    () => (currentProvider?.models ?? []).filter(m => m.available && m.is_llm),
    [currentProvider],
  );

  const effectiveModel = customModelMode ? customModelInput.trim() : selectedModel;

  useEffect(() => {
    try {
      window.localStorage.setItem(AUTO_PROMOTE_KEY, String(autoPromote));
    } catch {
      // Ignore storage errors
    }
  }, [autoPromote]);

  const loadThread = useCallback(async (threadId: string) => {
    if (!threadId) return;
    setLoadingThread(true);
    try {
      const detail = await api.getIntakeThread(threadId);
      setMessages(detail.messages);
      if (detail.thread.provider_id) setSelectedProviderId(detail.thread.provider_id);
      if (detail.thread.model) {
        setSelectedModel(detail.thread.model);
        setCustomModelMode(false);
      }
      setSelectionMode(detail.thread.selection_mode ?? 'AUTOMATIC');
      setAllowFallback(Boolean(detail.thread.allow_fallback));
      setGrillMode(detail.thread.grill_mode);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load conversation.');
    } finally {
      setLoadingThread(false);
    }
  }, []);

  const refreshActiveThread = useCallback(async () => {
    if (!activeThreadId) return;
    try {
      const detail = await api.getIntakeThread(activeThreadId);
      setMessages(detail.messages);
    } catch {
      // Silent background refresh
    }
  }, [activeThreadId]);

  const initWorkspace = useCallback(async () => {
    setLoadingInit(true);
    setError('');
    try {
      const [provRes, threadRes] = await Promise.all([
        api.intakeProviders(),
        api.intakeThreads(),
      ]);
      setProviders(provRes.providers);
      const firstActive = provRes.providers.find(p => p.active);
      const defProv = provRes.default_provider_id ?? firstActive?.provider_id ?? '';
      const defModel = provRes.default_model ?? firstActive?.default_model ?? '';
      setSelectedProviderId(defProv);
      setSelectedModel(defModel);

      let list = threadRes.threads;
      if (list.length === 0) {
        const created = await api.createIntakeThread({
          title: 'New Intake Session',
          provider_id: defProv || null,
          model: defModel || null,
          selection_mode: 'AUTOMATIC',
          allow_fallback: false,
          grill_mode: true,
        });
        list = [created];
      }
      setThreads(list);
      setActiveThreadId(list[0].thread_id);
      await loadThread(list[0].thread_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to initialize intake workspace.');
    } finally {
      setLoadingInit(false);
    }
  }, [loadThread]);

  useEffect(() => {
    void initWorkspace();
  }, [initWorkspace]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages.length, sending]);

  const threadTaskSignature = useMemo(() => {
    if (!activeThreadId) return '';
    return tasks
      .filter(t => t.intake_thread_id === activeThreadId)
      .map(t => `${t.task_id}:${t.status}:${t.readiness ?? ''}:${t.backlog_review?.reviewed_at ?? ''}`)
      .join('|');
  }, [tasks, activeThreadId]);

  useEffect(() => {
    if (!activeThreadId || !threadTaskSignature) return;
    void refreshActiveThread();
  }, [activeThreadId, threadTaskSignature, refreshActiveThread]);

  const hasPendingBacklogReview = useMemo(
    () => tasks.some(t => t.status === 'Backlog' && (t.readiness === 'unreviewed' || t.readiness === 'reviewing')),
    [tasks],
  );

  useEffect(() => {
    if (!hasPendingBacklogReview) return;
    const timer = window.setInterval(() => {
      void onRefresh();
      void refreshActiveThread();
    }, 2500);
    return () => window.clearInterval(timer);
  }, [hasPendingBacklogReview, onRefresh, refreshActiveThread]);

  const handleNewChat = async () => {
    setError('');
    try {
      const created = await api.createIntakeThread({
        title: 'New Intake Session',
        provider_id: selectedProviderId || null,
        model: effectiveModel || null,
        selection_mode: selectionMode,
        allow_fallback: allowFallback,
        grill_mode: grillMode,
      });
      setThreads(prev => [created, ...prev]);
      setActiveThreadId(created.thread_id);
      setMessages([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create new chat.');
    }
  };

  const handleSelectThread = async (threadId: string) => {
    setActiveThreadId(threadId);
    await loadThread(threadId);
  };

  const handleProviderChange = async (nextProviderId: string) => {
    setSelectedProviderId(nextProviderId);
    const prov = activeProviders.find(p => p.provider_id === nextProviderId);
    const nextModel = prov?.default_model ?? prov?.models.find(m => m.available && m.is_llm)?.model_id ?? '';
    setSelectedModel(nextModel);
    setCustomModelMode(false);
    if (activeThreadId) {
      try {
        const updated = await api.updateIntakeThread(activeThreadId, {
          provider_id: nextProviderId || null,
          model: nextModel || null,
        });
        setThreads(prev => prev.map(t => (t.thread_id === updated.thread_id ? updated : t)));
      } catch {
        // Non-fatal
      }
    }
  };

  const handleSelectionModeChange = async (nextMode: typeof selectionMode) => {
    setSelectionMode(nextMode);
    if (activeThreadId) {
      try {
        const updated = await api.updateIntakeThread(activeThreadId, {
          selection_mode: nextMode,
        });
        setThreads(prev => prev.map(t => (t.thread_id === updated.thread_id ? updated : t)));
      } catch {
        setError('Could not update the assignment selection mode.');
      }
    }
  };

  const handleFallbackChange = async (enabled: boolean) => {
    setAllowFallback(enabled);
    if (activeThreadId) {
      try {
        const updated = await api.updateIntakeThread(activeThreadId, {
          allow_fallback: enabled,
        });
        setThreads(prev => prev.map(t => (t.thread_id === updated.thread_id ? updated : t)));
      } catch {
        setError('Could not update the provider fallback setting.');
      }
    }
  };

  const handleModelChange = async (value: string) => {
    if (value === CUSTOM_MODEL_SENTINEL) {
      setCustomModelInput(selectedModel);
      setCustomModelMode(true);
      return;
    }
    setCustomModelMode(false);
    setSelectedModel(value);
    if (activeThreadId) {
      try {
        const updated = await api.updateIntakeThread(activeThreadId, {
          model: value || null,
        });
        setThreads(prev => prev.map(t => (t.thread_id === updated.thread_id ? updated : t)));
      } catch {
        // Non-fatal
      }
    }
  };

  const commitCustomModel = async () => {
    const trimmed = customModelInput.trim();
    if (!trimmed) return;
    setSelectedModel(trimmed);
    if (activeThreadId) {
      try {
        const updated = await api.updateIntakeThread(activeThreadId, { model: trimmed });
        setThreads(prev => prev.map(t => (t.thread_id === updated.thread_id ? updated : t)));
      } catch {
        // Non-fatal
      }
    }
  };

  const handleToggleGrillMode = async () => {
    const next = !grillMode;
    setGrillMode(next);
    if (activeThreadId) {
      try {
        const updated = await api.updateIntakeThread(activeThreadId, { grill_mode: next });
        setThreads(prev => prev.map(t => (t.thread_id === updated.thread_id ? updated : t)));
      } catch {
        // Non-fatal
      }
    }
  };

  const handleFilesSelected = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setError('');
    let runningTotal = attachments.reduce((sum, a) => sum + (a.byte_size ?? 0), 0);
    const nextAttachments: IntakeAttachment[] = [];
    for (const file of Array.from(files)) {
      if (file.size > MAX_UPLOAD_BYTES) {
        setError(`File "${file.name}" exceeds the ${Math.round(MAX_UPLOAD_BYTES / 1000)} KB per-file limit.`);
        continue;
      }
      if (runningTotal + file.size > MAX_TOTAL_UPLOAD_BYTES) {
        setError(`Total attachment size exceeds ${Math.round(MAX_TOTAL_UPLOAD_BYTES / 1000)} KB.`);
        continue;
      }
      try {
        const text = await file.text();
        runningTotal += file.size;
        nextAttachments.push({
          name: file.name,
          source: 'upload',
          mime_type: file.type || 'text/plain',
          content_text: text,
          byte_size: file.size,
        });
      } catch {
        setError(`Could not read "${file.name}" as text.`);
      }
    }
    if (nextAttachments.length > 0) {
      setAttachments(prev => [...prev, ...nextAttachments]);
    }
  };

  const handleAddRepoPath = () => {
    const trimmed = repoPathInput.trim();
    if (!trimmed) return;
    const name = trimmed.split('/').pop() || trimmed;
    setAttachments(prev => [
      ...prev,
      {
        name,
        source: 'repo_file',
        mime_type: 'text/plain',
        repo_path: trimmed,
      },
    ]);
    setRepoPathInput('');
    setRepoPopoverOpen(false);
  };

  const handleSend = async (overrideText?: string) => {
    const text = (overrideText ?? composerText).trim();
    if ((!text && attachments.length === 0) || sending) return;

    let targetThreadId = activeThreadId;
    if (!targetThreadId) {
      try {
        const created = await api.createIntakeThread({
          title: text.slice(0, 48) || 'New Intake Session',
          provider_id: selectedProviderId || null,
          model: effectiveModel || null,
          selection_mode: selectionMode,
          allow_fallback: allowFallback,
          grill_mode: grillMode,
        });
        setThreads(prev => [created, ...prev]);
        setActiveThreadId(created.thread_id);
        targetThreadId = created.thread_id;
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not create intake thread.');
        return;
      }
    }

    setSending(true);
    setError('');
    const currentAttachments = [...attachments];
    if (!overrideText) setComposerText('');
    setAttachments([]);

    try {
      const res = await api.sendIntakeMessage(targetThreadId, {
        content: text,
        provider_id: selectedProviderId || null,
        model: effectiveModel || null,
        selection_mode: selectionMode,
        allow_fallback: allowFallback,
        grill_mode: grillMode,
        attachments: currentAttachments,
      });
      setThreads(prev => prev.map(t => (t.thread_id === res.thread.thread_id ? res.thread : t)));
      setMessages(prev => [...prev, res.user_message, res.assistant_message]);
      if (res.updated_tasks.length > 0) {
        await onRefresh();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to send message.');
      if (!overrideText) setComposerText(text);
      setAttachments(currentAttachments);
    } finally {
      setSending(false);
    }
  };

  const getAnsweredMapForMessage = (msg: IntakeMessage): Map<string, string> => {
    const map = new Map<string, string>();
    for (const qa of msg.question_answers ?? []) {
      const key = qa.question.trim();
      if (key) map.set(key, qa.answer);
    }
    for (const m of messages) {
      if (m.role !== 'user') continue;
      for (const qa of m.question_answers ?? []) {
        if (qa.source_message_id === msg.message_id) {
          const key = qa.question.trim();
          if (key) map.set(key, qa.answer);
        }
      }
    }
    return map;
  };

  const handleSubmitQuestionAnswers = async (msg: IntakeMessage) => {
    if (sending) return;
    const questions = msg.open_questions ?? [];
    const answeredMap = getAnsweredMapForMessage(msg);
    const questionAnswers: QuestionAnswer[] = [];
    const submittedKeys: string[] = [];

    questions.forEach((q, idx) => {
      if (answeredMap.has(q.trim())) return;
      const draftKey = `${msg.message_id}::${idx}`;
      const answer = (questionDrafts[draftKey] ?? '').trim();
      if (!answer) return;
      questionAnswers.push({
        question: q,
        answer,
        related_task_id: msg.related_task_id ?? null,
        source_message_id: msg.message_id,
      });
      submittedKeys.push(draftKey);
    });

    if (questionAnswers.length === 0) return;

    let targetThreadId = activeThreadId;
    if (!targetThreadId) {
      setError('No active intake thread.');
      return;
    }

    const extraText = composerText.trim();
    const currentAttachments = [...attachments];
    setSending(true);
    setError('');
    if (extraText) setComposerText('');
    if (currentAttachments.length > 0) setAttachments([]);

    try {
      const res = await api.sendIntakeMessage(targetThreadId, {
        content: extraText,
        provider_id: selectedProviderId || null,
        model: effectiveModel || null,
        selection_mode: selectionMode,
        allow_fallback: allowFallback,
        grill_mode: grillMode,
        attachments: currentAttachments,
        question_answers: questionAnswers,
      });
      setThreads(prev => prev.map(t => (t.thread_id === res.thread.thread_id ? res.thread : t)));
      setMessages(prev => {
        const updatedMap = new Map((res.updated_source_messages ?? []).map(m => [m.message_id, m]));
        const merged = prev.map(m => updatedMap.get(m.message_id) ?? m);
        return [...merged, res.user_message, res.assistant_message];
      });
      setQuestionDrafts(prev => {
        const next = { ...prev };
        for (const k of submittedKeys) delete next[k];
        return next;
      });
      if (res.updated_tasks.length > 0) {
        await onRefresh();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to submit answers.');
      if (extraText) setComposerText(extraText);
      if (currentAttachments.length > 0) setAttachments(currentAttachments);
    } finally {
      setSending(false);
    }
  };

  const getProposalTitle = (p: ProposedTask) => proposalEdits[p.proposal_id]?.title ?? p.title;
  const getProposalDesc = (p: ProposedTask) => proposalEdits[p.proposal_id]?.description ?? p.description;

  const handleCommitProposals = async (message: IntakeMessage, proposalIds?: string[]) => {
    if (!activeThreadId || committingMsgId) return;
    const idsToCommit = proposalIds ?? message.proposed_tasks
      .filter(p => !p.added_task_id && selectedProposals[p.proposal_id])
      .map(p => p.proposal_id);

    if (idsToCommit.length === 0) return;

    const overrides: Record<string, { title?: string; description?: string }> = {};
    for (const p of message.proposed_tasks) {
      if (idsToCommit.includes(p.proposal_id) && proposalEdits[p.proposal_id]) {
        overrides[p.proposal_id] = proposalEdits[p.proposal_id];
      }
    }

    setCommittingMsgId(message.message_id);
    setError('');
    try {
      const res = await api.commitIntakeTasks(activeThreadId, {
        message_id: message.message_id,
        proposal_ids: idsToCommit,
        overrides,
        auto_promote: autoPromote,
      });
      setMessages(prev => prev.map(m => (m.message_id === res.message.message_id ? res.message : m)));
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to commit proposed tasks.');
    } finally {
      setCommittingMsgId(null);
    }
  };

  const runDrawerAction = async (taskId: string, fn: () => Promise<void> | void) => {
    setBusyTaskIds(prev => ({ ...prev, [taskId]: true }));
    try {
      await fn();
      await refreshActiveThread();
    } finally {
      setBusyTaskIds(prev => ({ ...prev, [taskId]: false }));
    }
  };

  const backlogTasks = useMemo(() => tasks.filter(t => t.status === 'Backlog'), [tasks]);
  const pipelineTasks = useMemo(
    () => tasks.filter(t => t.status === 'Planning' || t.status === 'Running' || t.status === 'Review'),
    [tasks],
  );

  return (
    <div className="intake-layout">
      {/* Left/Main Chat Workspace */}
      <section className="intake-chat-panel panel">
        <div className="intake-header">
          <div className="intake-header-row">
            <div className="intake-thread-controls">
              <select
                aria-label="Select intake thread"
                className="intake-select"
                value={activeThreadId}
                onChange={e => void handleSelectThread(e.target.value)}
                disabled={loadingInit}
              >
                {threads.map(t => (
                  <option key={t.thread_id} value={t.thread_id}>
                    {t.title || 'Untitled session'}
                  </option>
                ))}
              </select>
              <button type="button" className="secondary-button intake-btn-sm" onClick={() => void handleNewChat()}>
                <MessageSquarePlus size={14} /> New Chat
              </button>
            </div>

            <div className="intake-model-controls">
              <select
                aria-label="Assignment selection mode"
                className="intake-select"
                value={selectionMode}
                onChange={event => void handleSelectionModeChange(event.target.value as typeof selectionMode)}
              >
                <option value="AUTOMATIC">Automatic</option>
                <option value="PROVIDER_PREFERENCE">Provider preference</option>
                <option value="MANUAL">Manual provider and model</option>
              </select>
              <select
                aria-label="Select provider"
                className="intake-select"
                value={selectedProviderId}
                onChange={e => void handleProviderChange(e.target.value)}
                disabled={selectionMode === 'AUTOMATIC' || activeProviders.length === 0}
              >
                {activeProviders.length === 0 ? (
                  <option value="">No active providers</option>
                ) : (
                  activeProviders.map(p => (
                    <option key={p.provider_id} value={p.provider_id}>
                      {p.display_name}
                    </option>
                  ))
                )}
              </select>

              {!customModelMode ? (
                <select
                  aria-label="Select model"
                  className="intake-select"
                  value={selectedModel}
                  onChange={e => void handleModelChange(e.target.value)}
                  disabled={selectionMode !== 'MANUAL' || activeProviders.length === 0}
                >
                  {availableModels.map(m => (
                    <option key={m.model_id} value={m.model_id}>
                      {m.display_name || m.model_id}
                    </option>
                  ))}
                  {selectedModel && !availableModels.some(m => m.model_id === selectedModel) && (
                    <option value={selectedModel}>{selectedModel}</option>
                  )}
                  <option value={CUSTOM_MODEL_SENTINEL}>Custom model…</option>
                </select>
              ) : (
                <div className="intake-custom-model">
                  <input
                    type="text"
                    className="intake-input-sm"
                    placeholder="Enter model id…"
                    value={customModelInput}
                    onChange={e => setCustomModelInput(e.target.value)}
                    onBlur={() => void commitCustomModel()}
                    onKeyDown={e => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        void commitCustomModel();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="icon-button"
                    title="Use model list"
                    onClick={() => setCustomModelMode(false)}
                  >
                    <X size={13} />
                  </button>
                </div>
              )}
              {selectionMode !== 'AUTOMATIC' && (
                <label className="intake-fallback-option">
                  <input
                    type="checkbox"
                    checked={allowFallback}
                    onChange={event => void handleFallbackChange(event.target.checked)}
                  />
                  Allow provider/model fallback
                </label>
              )}

              <button
                type="button"
                className={`grill-toggle ${grillMode ? 'active' : ''}`}
                onClick={() => void handleToggleGrillMode()}
                title="Deep Discovery mode asks targeted clarifying questions before proposing tasks"
              >
                <Sparkles size={13} />
                <span>/grillme</span>
                <span className="grill-state">{grillMode ? 'ON' : 'OFF'}</span>
              </button>
            </div>
          </div>

          {activeProviders.length === 0 && !loadingInit && (
            <div className="intake-provider-banner">
              <AlertCircle size={15} />
              <span>No LLM provider is configured or authenticated yet.</span>
              <button type="button" className="text-button" onClick={onOpenRegistry}>
                Configure in Registry <ArrowRight size={13} />
              </button>
            </div>
          )}

          {error && (
            <div className="error-banner intake-inline-error" role="alert">
              <span>{error}</span>
              <button type="button" aria-label="Dismiss" onClick={() => setError('')}>
                <X size={14} />
              </button>
            </div>
          )}
        </div>

        {/* Message Stream */}
        <div className="intake-messages">
          {loadingInit || loadingThread ? (
            <div className="intake-empty-state">
              <LoaderCircle size={22} className="spin" />
              <span>Loading conversation…</span>
            </div>
          ) : messages.length === 0 ? (
            <div className="intake-empty-state">
              <div className="empty-icon">
                <Bot size={20} />
              </div>
              <strong>Start a Conversational Intake</strong>
              <p>
                Describe what you want to build, attach specs or repo files, and DAGGER will
                {grillMode ? ' run /grillme deep discovery to surface edge cases before' : ''} drafting ready-to-plan backlog tasks.
              </p>
              <div className="intake-starter-chips">
                {STARTER_PROMPTS.map(prompt => (
                  <button
                    key={prompt}
                    type="button"
                    className="starter-chip"
                    onClick={() => void handleSend(prompt)}
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map(msg => {
              const uncommitted = msg.proposed_tasks.filter(p => !p.added_task_id);
              const selectedCount = uncommitted.filter(p => selectedProposals[p.proposal_id]).length;
              const allUncommittedSelected = uncommitted.length > 0 && selectedCount === uncommitted.length;
              const provenance = msg.assignment_provenance ?? {};
              const assignmentDetails = [
                typeof provenance.selection_mode === 'string' ? provenance.selection_mode : null,
                `developer: ${typeof provenance.model_developer === 'string' ? provenance.model_developer : 'unknown'}`,
                `version: ${typeof provenance.model_version === 'string' ? provenance.model_version : 'unknown'}`,
                `config: ${typeof provenance.execution_config === 'string' ? provenance.execution_config : 'unknown'}`,
                `pool: ${typeof provenance.resource_pool_id === 'string' ? provenance.resource_pool_id : 'unknown'}`,
              ].filter(Boolean);

              return (
                <div key={msg.message_id} className={`intake-msg intake-msg-${msg.role}`}>
                  <div className="intake-msg-meta">
                    <span className="intake-msg-role">
                      {msg.role === 'user' ? 'You' : msg.role === 'assistant' ? 'DAGGER Intake' : 'System'}
                    </span>
                    {(msg.provider_id || msg.model) && (
                      <span className="intake-meta-pill">
                        {[msg.provider_id, msg.model].filter(Boolean).join(' · ')}
                      </span>
                    )}
                    {assignmentDetails.length > 0 && (
                      <span
                        className="intake-meta-pill"
                        title={typeof provenance.assignment_rationale === 'string' ? provenance.assignment_rationale : undefined}
                      >
                        {assignmentDetails.join(' · ')}
                      </span>
                    )}
                    {typeof msg.readiness_score === 'number' && (
                      <span className="intake-score-pill">
                        Readiness {Math.round(msg.readiness_score)}%
                      </span>
                    )}
                  </div>

                  {msg.attachments.length > 0 && (
                    <div className="intake-msg-attachments">
                      {msg.attachments.map((att, idx) => (
                        <span key={att.attachment_id ?? `${att.name}-${idx}`} className="intake-att-chip">
                          {att.source === 'repo_file' ? <FolderGit2 size={12} /> : <FileCode2 size={12} />}
                          {att.source === 'repo_file' ? `@${att.repo_path || att.name}` : att.name}
                        </span>
                      ))}
                    </div>
                  )}

                  {msg.content && <div className="intake-msg-content">{msg.content}</div>}

                  {msg.role === 'user' && (msg.question_answers ?? []).length > 0 && (
                    <div className="intake-user-qa-list">
                      {(msg.question_answers ?? []).map((qa, idx) => (
                        <div key={`${qa.source_message_id ?? 'qa'}-${idx}`} className="intake-user-qa-item">
                          <div className="intake-user-qa-q">Q: {qa.question}</div>
                          <div className="intake-user-qa-a">A: {qa.answer}</div>
                        </div>
                      ))}
                    </div>
                  )}

                  {(msg.open_questions ?? []).length > 0 && (() => {
                    const openQuestions = msg.open_questions ?? [];
                    const answeredMap = getAnsweredMapForMessage(msg);
                    let unansweredCount = 0;
                    let filledCount = 0;
                    openQuestions.forEach((q, idx) => {
                      if (!answeredMap.has(q.trim())) {
                        unansweredCount += 1;
                        if ((questionDrafts[`${msg.message_id}::${idx}`] ?? '').trim()) {
                          filledCount += 1;
                        }
                      }
                    });
                    return (
                      <div className="intake-questions-box">
                        <div className="intake-questions-title">
                          <Sparkles size={13} /> Open Questions (/grillme)
                        </div>
                        <div className="intake-questions-list">
                          {openQuestions.map((q, idx) => {
                            const existingAnswer = answeredMap.get(q.trim());
                            const isAnswered = existingAnswer !== undefined;
                            const draftKey = `${msg.message_id}::${idx}`;
                            return (
                              <div key={draftKey} className={`intake-question-row ${isAnswered ? 'is-answered' : ''}`}>
                                <div className="intake-question-header">
                                  <div className="intake-question-prompt">
                                    <span className="intake-question-num">Q{idx + 1}</span>
                                    <span>{q}</span>
                                  </div>
                                  <span className={`intake-question-status ${isAnswered ? 'answered' : 'unanswered'}`}>
                                    {isAnswered ? 'Answered' : 'Unanswered'}
                                  </span>
                                </div>
                                {isAnswered ? (
                                  <div className="intake-answered-pill">
                                    Answered: {existingAnswer}
                                  </div>
                                ) : (
                                  <textarea
                                    className="intake-question-textarea"
                                    rows={1}
                                    placeholder={`Answer Q${idx + 1}...`}
                                    value={questionDrafts[draftKey] ?? ''}
                                    disabled={sending}
                                    onChange={e => {
                                      const val = e.target.value;
                                      e.target.style.height = 'auto';
                                      e.target.style.height = `${e.target.scrollHeight}px`;
                                      setQuestionDrafts(prev => ({ ...prev, [draftKey]: val }));
                                    }}
                                  />
                                )}
                              </div>
                            );
                          })}
                        </div>
                        {unansweredCount > 0 && (
                          <div className="intake-questions-footer">
                            <button
                              type="button"
                              className="primary-button compact"
                              disabled={filledCount === 0 || sending}
                              onClick={() => void handleSubmitQuestionAnswers(msg)}
                            >
                              <Send size={13} />
                              Submit Answers ({filledCount}/{unansweredCount})
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })()}

                  {msg.proposed_tasks.length > 0 && (
                    <div className="intake-proposals-block">
                      <div className="intake-proposals-header">
                        <span>Proposed Backlog Items ({msg.proposed_tasks.length})</span>
                        {uncommitted.length > 0 && (
                          <div className="intake-proposals-actions">
                            <label className="intake-select-all">
                              <input
                                type="checkbox"
                                checked={allUncommittedSelected}
                                onChange={e => {
                                  const checked = e.target.checked;
                                  setSelectedProposals(prev => {
                                    const next = { ...prev };
                                    for (const p of uncommitted) next[p.proposal_id] = checked;
                                    return next;
                                  });
                                }}
                              />
                              Select all
                            </label>
                            <button
                              type="button"
                              className="primary-button intake-btn-sm"
                              disabled={selectedCount === 0 || committingMsgId === msg.message_id}
                              onClick={() => void handleCommitProposals(msg)}
                            >
                              {committingMsgId === msg.message_id ? (
                                <LoaderCircle size={13} className="spin" />
                              ) : (
                                <Plus size={13} />
                              )}
                              Commit Selected ({selectedCount})
                            </button>
                          </div>
                        )}
                      </div>

                      <div className="intake-proposals-list">
                        {msg.proposed_tasks.map(prop => {
                          const linkedTask = prop.added_task_id ? taskById.get(prop.added_task_id) : undefined;
                          return (
                            <div key={prop.proposal_id} className="intake-proposal-card">
                              <div className="intake-proposal-top">
                                {!prop.added_task_id ? (
                                  <input
                                    type="checkbox"
                                    aria-label={`Select ${prop.title}`}
                                    checked={Boolean(selectedProposals[prop.proposal_id])}
                                    onChange={e =>
                                      setSelectedProposals(prev => ({
                                        ...prev,
                                        [prop.proposal_id]: e.target.checked,
                                      }))
                                    }
                                  />
                                ) : (
                                  <CheckCircle2 size={15} className="intake-committed-icon" />
                                )}
                                <input
                                  type="text"
                                  className="intake-proposal-title-input"
                                  value={getProposalTitle(prop)}
                                  disabled={Boolean(prop.added_task_id)}
                                  onChange={e =>
                                    setProposalEdits(prev => ({
                                      ...prev,
                                      [prop.proposal_id]: {
                                        title: e.target.value,
                                        description: getProposalDesc(prop),
                                      },
                                    }))
                                  }
                                />
                                {prop.added_task_id ? (
                                  <div className="intake-proposal-synced">
                                    <span className={`readiness-badge ${readinessClass(linkedTask?.readiness)}`}>
                                      {linkedTask?.status ?? 'Backlog'} · {readinessLabel(linkedTask?.readiness)}
                                    </span>
                                    <button
                                      type="button"
                                      className="task-activity-btn"
                                      onClick={() => (linkedTask ? onOpenTaskActivity(linkedTask) : onOpenBoard())}
                                    >
                                      <Terminal size={12} /> {linkedTask?.run_id ? 'Activity' : 'Board'}
                                    </button>
                                  </div>
                                ) : (
                                  <button
                                    type="button"
                                    className="secondary-button intake-btn-sm"
                                    disabled={committingMsgId === msg.message_id}
                                    onClick={() => void handleCommitProposals(msg, [prop.proposal_id])}
                                  >
                                    Add to Backlog
                                  </button>
                                )}
                              </div>

                              <textarea
                                className="intake-proposal-desc-input"
                                rows={2}
                                value={getProposalDesc(prop)}
                                disabled={Boolean(prop.added_task_id)}
                                onChange={e =>
                                  setProposalEdits(prev => ({
                                    ...prev,
                                    [prop.proposal_id]: {
                                      title: getProposalTitle(prop),
                                      description: e.target.value,
                                    },
                                  }))
                                }
                              />

                              {(prop.acceptance_criteria.length > 0 || prop.target_paths.length > 0) && (
                                <div className="intake-proposal-tags">
                                  {prop.target_paths.map(tp => (
                                    <span key={tp} className="intake-path-chip">{tp}</span>
                                  ))}
                                  {prop.acceptance_criteria.map((ac, idx) => (
                                    <span key={idx} className="intake-ac-chip">{ac}</span>
                                  ))}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              );
            })
          )}
          {sending && (
            <div className="intake-msg intake-msg-assistant intake-msg-thinking">
              <LoaderCircle size={15} className="spin" />
              <span>Thinking…</span>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Composer */}
        <div
          className={`intake-composer ${dragOver ? 'drag-over' : ''}`}
          onDragOver={e => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={e => {
            e.preventDefault();
            setDragOver(false);
            void handleFilesSelected(e.dataTransfer.files);
          }}
        >
          {attachments.length > 0 && (
            <div className="intake-composer-attachments">
              {attachments.map((att, idx) => (
                <span key={`${att.name}-${idx}`} className="intake-att-chip">
                  {att.source === 'repo_file' ? <FolderGit2 size={12} /> : <Paperclip size={12} />}
                  <span>{att.source === 'repo_file' ? `@${att.repo_path}` : att.name}</span>
                  <button
                    type="button"
                    aria-label={`Remove ${att.name}`}
                    onClick={() => setAttachments(prev => prev.filter((_, i) => i !== idx))}
                  >
                    <X size={11} />
                  </button>
                </span>
              ))}
            </div>
          )}

          <textarea
            className="intake-textarea"
            rows={3}
            placeholder="Describe a feature, paste requirements, or answer /grillme questions… (Enter to send, Shift+Enter for newline)"
            value={composerText}
            disabled={sending}
            onChange={e => setComposerText(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void handleSend();
              }
            }}
          />

          <div className="intake-composer-bar">
            <div className="intake-composer-tools">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept={ACCEPTED_FILE_TYPES}
                className="sr-only"
                onChange={e => {
                  void handleFilesSelected(e.target.files);
                  e.target.value = '';
                }}
              />
              <button
                type="button"
                className="secondary-button intake-btn-sm"
                onClick={() => fileInputRef.current?.click()}
              >
                <Upload size={13} /> Attach files
              </button>

              <div className="intake-repo-popover-wrap">
                <button
                  type="button"
                  className="secondary-button intake-btn-sm"
                  onClick={() => setRepoPopoverOpen(v => !v)}
                >
                  <FolderGit2 size={13} /> @ Attach repo path
                </button>
                {repoPopoverOpen && (
                  <div className="intake-repo-popover">
                    <input
                      type="text"
                      className="intake-input-sm"
                      placeholder="e.g. README.md or src/app.py"
                      value={repoPathInput}
                      onChange={e => setRepoPathInput(e.target.value)}
                      onKeyDown={e => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          handleAddRepoPath();
                        }
                      }}
                      autoFocus
                    />
                    <button type="button" className="primary-button intake-btn-sm" onClick={handleAddRepoPath}>
                      Add
                    </button>
                  </div>
                )}
              </div>
            </div>

            <button
              type="button"
              className="primary-button intake-btn-sm"
              disabled={sending || (!composerText.trim() && attachments.length === 0)}
              onClick={() => void handleSend()}
            >
              {sending ? <LoaderCircle size={14} className="spin" /> : <Send size={14} />}
              Send
            </button>
          </div>
        </div>
      </section>

      {/* Right-hand Live Backlog & Pipeline Drawer */}
      <aside className="intake-drawer panel">
        <div className="panel-header intake-drawer-header">
          <div>
            <h2>Backlog &amp; Readiness</h2>
            <p>Live grooming &amp; pipeline status</p>
          </div>
          <button type="button" className="text-button" onClick={onOpenBoard}>
            Board <ArrowRight size={13} />
          </button>
        </div>

        <div className="intake-drawer-toggle">
          <label>
            <input
              type="checkbox"
              checked={autoPromote}
              onChange={e => setAutoPromote(e.target.checked)}
            />
            <span>Auto-promote Ready → Planning</span>
          </label>
        </div>

        <div className="intake-drawer-scroll">
          <div className="intake-drawer-section">
            <div className="intake-drawer-section-head">
              <span>Backlog ({backlogTasks.length})</span>
            </div>
            {backlogTasks.length === 0 ? (
              <div className="intake-drawer-empty">No tasks in Backlog yet.</div>
            ) : (
              backlogTasks.map(task => {
                const questions = task.backlog_review?.questions ?? [];
                const isExpanded = expandedDrawerTasks[task.task_id] ?? task.readiness === 'needs_clarification';
                const isBusy = Boolean(busyTaskIds[task.task_id]);

                return (
                  <div key={task.task_id} className="drawer-task-card">
                    <div className="drawer-task-top">
                      <button
                        type="button"
                        className="drawer-expand-btn"
                        onClick={() =>
                          setExpandedDrawerTasks(prev => ({ ...prev, [task.task_id]: !isExpanded }))
                        }
                      >
                        {isExpanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <strong>{task.title}</strong>
                      </button>
                      <span className={`readiness-badge ${readinessClass(task.readiness)}`}>
                        {readinessLabel(task.readiness)}
                      </span>
                    </div>

                    {isExpanded && (
                      <div className="drawer-task-body">
                        {task.backlog_review?.summary && (
                          <p className="drawer-task-summary">{task.backlog_review.summary}</p>
                        )}
                        {questions.length > 0 && (
                          <div className="drawer-questions">
                            <div className="drawer-questions-label">Clarifying Questions:</div>
                            <ul>
                              {questions.map((q, i) => (
                                <li key={i}>{q}</li>
                              ))}
                            </ul>
                            <div className="drawer-clarify-form">
                              <input
                                type="text"
                                className="intake-input-sm"
                                placeholder="Answer & re-check…"
                                value={clarifyInputs[task.task_id] ?? ''}
                                disabled={isBusy}
                                onChange={e =>
                                  setClarifyInputs(prev => ({ ...prev, [task.task_id]: e.target.value }))
                                }
                                onKeyDown={e => {
                                  if (e.key === 'Enter' && (clarifyInputs[task.task_id] ?? '').trim()) {
                                    const ans = clarifyInputs[task.task_id].trim();
                                    setClarifyInputs(prev => ({ ...prev, [task.task_id]: '' }));
                                    void runDrawerAction(task.task_id, () => onClarify(task.task_id, ans));
                                  }
                                }}
                              />
                              <button
                                type="button"
                                className="primary-button intake-btn-xs"
                                disabled={isBusy || !(clarifyInputs[task.task_id] ?? '').trim()}
                                onClick={() => {
                                  const ans = (clarifyInputs[task.task_id] ?? '').trim();
                                  if (!ans) return;
                                  setClarifyInputs(prev => ({ ...prev, [task.task_id]: '' }));
                                  void runDrawerAction(task.task_id, () => onClarify(task.task_id, ans));
                                }}
                              >
                                {isBusy ? <LoaderCircle size={12} className="spin" /> : <Check size={12} />}
                                Answer &amp; Re-check
                              </button>
                            </div>
                          </div>
                        )}

                        <div className="drawer-task-actions">
                          <button
                            type="button"
                            className="secondary-button intake-btn-xs"
                            disabled={isBusy}
                            onClick={() => void runDrawerAction(task.task_id, () => onGroom(task.task_id))}
                          >
                            <RefreshCw size={11} /> Re-check
                          </button>
                          <button
                            type="button"
                            className="secondary-button intake-btn-xs"
                            disabled={isBusy}
                            onClick={() => void runDrawerAction(task.task_id, () => onMove(task.task_id, 'Planning'))}
                          >
                            Move to Planning
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>

          <div className="intake-drawer-section">
            <div className="intake-drawer-section-head">
              <span>Active Pipeline ({pipelineTasks.length})</span>
            </div>
            {pipelineTasks.length === 0 ? (
              <div className="intake-drawer-empty">No tasks in Planning, Running, or Review.</div>
            ) : (
              pipelineTasks.map(task => (
                <div key={task.task_id} className="drawer-task-card">
                  <div className="drawer-task-top">
                    <strong className="drawer-pipeline-title">{task.title}</strong>
                    <span className="task-status">{task.status}</span>
                  </div>
                  <div className="drawer-task-actions">
                    <button
                      type="button"
                      className="task-activity-btn"
                      onClick={() => onOpenTaskActivity(task)}
                    >
                      <Terminal size={12} /> Activity
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </aside>
    </div>
  );
}
