import WorkspaceSwitcher from './components/WorkspaceSwitcher';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowRight, Bot, Boxes, Check, ChevronDown, CircleDot,
  Command, GitBranch, LayoutDashboard, LoaderCircle, MessageSquare, Network, Plus,
  RefreshCw, Sliders, X,
} from 'lucide-react';
import { acceptInvitation, api, ensureSession, identityStatus, login, type LocalIdentityStatus } from './api';
import type { Agent, AssignmentDecision, Capability, CardLogEntry, FailoverEvent, FallbackAlert, GraphEvent, ProjectRecord, ProviderStatus, QuestionAnswer, RolodexEntry, SkillSummary, Task, TaskStatus, UsageSummary, UserDecisionItem } from './types';
import IntakeWorkspace from './components/IntakeWorkspace';
import LiveGraph from './components/LiveGraph';
import CardTerminal from './components/CardTerminal';
import KanbanBoard from './components/KanbanBoard';
import ContainerRegistry from './components/ContainerRegistry';
import TaskDetailModal from './components/TaskDetailModal';
import DynamicOrchestrationDashboard from './components/DynamicOrchestrationDashboard';
import ProjectSetupModal from './components/ProjectSetupModal';
import GuidedDiscoveryPanel from './components/GuidedDiscoveryPanel';
import KnowledgeModelView from './components/KnowledgeModelView';
import PlanReviewView from './components/PlanReviewView';
import BacklogHierarchyView from './components/BacklogHierarchyView';
import SprintRoadmapView from './components/SprintRoadmapView';
import ProjectOverview, { type ProjectSubTab } from './components/ProjectOverview';
import DecisionsInbox from './components/DecisionsInbox';
import ChangeRequestsView from './components/ChangeRequestsView';
import ProjectActivityView from './components/ProjectActivityView';

type View = 'intake' | 'tasks' | 'graph' | 'overview' | 'agents' | 'orchestration';
type GraphTab = 'split' | 'graph' | 'terminal';

const navigation: { id: View; label: string; icon: typeof Network }[] = [
  { id: 'intake', label: 'Intake', icon: MessageSquare },
  { id: 'tasks', label: 'Task board', icon: Boxes },
  { id: 'graph', label: 'Live graph', icon: Network },
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'agents', label: 'Registry', icon: Bot },
  { id: 'orchestration', label: 'Orchestration', icon: Sliders },
];
function mergeEvents(existing: GraphEvent[], incoming: GraphEvent[]) {
  const byId = new Map(existing.map(event => [event.event_id, event]));
  incoming.forEach(event => byId.set(event.event_id, event));
  return [...byId.values()].sort((a, b) => a.timestamp.localeCompare(b.timestamp));
}

function App() {
  const [view, setView] = useState<View>('intake');
  const [tasks, setTasks] = useState<Task[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [capabilities, setCapabilities] = useState<Capability[]>([]);
  const [providers, setProviders] = useState<ProviderStatus[]>([]);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [rolodex, setRolodex] = useState<RolodexEntry[]>([]);
  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [skillSources, setSkillSources] = useState<Record<string, number>>({});
  const [events, setEvents] = useState<GraphEvent[]>([]);
  const [cardLogs, setCardLogs] = useState<CardLogEntry[]>([]);
  const [dynamicDecisions, setDynamicDecisions] = useState<AssignmentDecision[]>([]);
  const [dynamicFailovers, setDynamicFailovers] = useState<FailoverEvent[]>([]);
  const [projects, setProjects] = useState<ProjectRecord[]>([]);
  const [activeProjectId, setActiveProjectId] = useState<string>('');
  const [pendingDecisions, setPendingDecisions] = useState<UserDecisionItem[]>([]);
  const [overviewSubTab, setOverviewSubTab] = useState<ProjectSubTab | 'execution'>('overview');
  const [intakeMode, setIntakeMode] = useState<'discovery' | 'chat'>('chat');
  const [projectSetupOpen, setProjectSetupOpen] = useState(false);
  const [runId, setRunId] = useState('');
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [detailTaskId, setDetailTaskId] = useState<string | null>(null);
  const didAutoSelectRunRef = useRef(false);
  const [graphTab, setGraphTab] = useState<GraphTab>('split');
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const [fallbackAlerts, setFallbackAlerts] = useState<FallbackAlert[]>([]);
  const [error, setError] = useState('');
  const [modal, setModal] = useState(false);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [busy, setBusy] = useState(false);
  const [identity, setIdentity] = useState<LocalIdentityStatus | null>(null);
  const [identityLoaded, setIdentityLoaded] = useState(false);
  const [loginUsername, setLoginUsername] = useState('');
  const [loginPassword, setLoginPassword] = useState('');
  const [loginError, setLoginError] = useState('');
  const [authMode, setAuthMode] = useState<'signin' | 'invite'>(
    new URLSearchParams(location.search).has('invite') ? 'invite' : 'signin',
  );
  const [invitationCode, setInvitationCode] = useState(
    new URLSearchParams(location.search).get('invite') ?? '',
  );
  const refreshSequence = useRef(0);

  const refresh = useCallback(async () => {
    const sequence = ++refreshSequence.current;
    const results = await Promise.allSettled([
      api.tasks(),
      api.agents(),
      api.capabilities(),
      api.providerStatus(),
      api.usageSummary(),
      api.rolodex(),
      api.skills(),
      api.dynamic.assignments('default', 100),
      api.dynamic.failovers(undefined, undefined, 100),
      api.projects.listProjects(),
      api.projects.listDecisions(undefined, 'pending'),
    ]);
    if (sequence !== refreshSequence.current) return;
    if (results[0].status === 'fulfilled') setTasks(results[0].value);
    if (results[1].status === 'fulfilled') setAgents(results[1].value);
    if (results[2].status === 'fulfilled') setCapabilities(results[2].value);
    if (results[3].status === 'fulfilled') setProviders(results[3].value.providers);
    if (results[4].status === 'fulfilled') setUsage(results[4].value);
    if (results[5].status === 'fulfilled') setRolodex(results[5].value.entries);
    if (results[6].status === 'fulfilled') {
      setSkills(results[6].value.skills ?? []);
      setSkillSources(results[6].value.sources ?? {});
    }
    if (results[7].status === 'fulfilled') {
      setDynamicDecisions(results[7].value.decisions ?? []);
    } else {
      setDynamicDecisions([]);
    }
    if (results[8].status === 'fulfilled') {
      setDynamicFailovers(results[8].value.events ?? []);
    } else {
      setDynamicFailovers([]);
    }
    if (results[9].status === 'fulfilled') {
      const list = results[9].value ?? [];
      setProjects(list);
      setActiveProjectId(prev => (prev && list.some(p => p.project_id === prev) ? prev : list[0]?.project_id ?? ''));
    }
    if (results[10].status === 'fulfilled') {
      setPendingDecisions(results[10].value ?? []);
    }
    const coreFailed = results.slice(0, 4).some(result => result.status === 'rejected');
    const secondaryFailed = results.slice(4).some(result => result.status === 'rejected');
    if (coreFailed) {
      setError('Unable to reach the DAGGER API or load provider status. Check that the backend is running.');
    } else if (secondaryFailed) {
      setError('Some registry data (usage, rolodex, or skills) could not be loaded.');
    } else {
      setError(previous => [
        'Unable to reach the DAGGER API or load provider status. Check that the backend is running.',
        'Some registry data (usage, rolodex, or skills) could not be loaded.',
      ].includes(previous) ? '' : previous);
    }
  }, []);

  useEffect(() => {
    if (!identity?.authenticated) return;
    void refresh();
    const interval = window.setInterval(() => void refresh(), 15000);
    return () => window.clearInterval(interval);
  }, [identity?.authenticated, refresh]);
  useEffect(() => {
    let active = true;
    void ensureSession()
      .then(identityStatus)
      .then(status => {
        if (active) setIdentity(status);
      })
      .catch(reason => {
        if (active) setLoginError(reason instanceof Error ? reason.message : 'Could not load local identity.');
      })
      .finally(() => {
        if (active) setIdentityLoaded(true);
      });
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (didAutoSelectRunRef.current || runId || selectedTaskId) return;
    const firstRun = tasks.find(task => task.run_id);
    if (firstRun?.run_id) {
      didAutoSelectRunRef.current = true;
      setRunId(firstRun.run_id);
      setSelectedTaskId(firstRun.task_id);
    }
  }, [tasks, runId, selectedTaskId]);

  const activeTask = tasks.find(task => task.task_id === selectedTaskId)
    ?? tasks.find(task => task.run_id && task.run_id === runId)
    ?? null;
  const activeTaskId = activeTask?.task_id ?? null;
  const activeTaskRunId = activeTask?.run_id ?? null;

  useEffect(() => {
    setEvents([]); setSelectedNode(null); setCardLogs([]);
    if (!runId && !activeTaskId) return;
    let active = true;
    const controller = new AbortController();
    const hydrate = () => {
      if (runId) {
        api.events(runId)
          .then(result => { if (active) setEvents(current => mergeEvents(current, result)); })
          .catch(() => { if (active) setError('Could not load graph events for this run.'); });
      }
      if (activeTaskId) {
        api.taskLogs(activeTaskId, activeTaskRunId, 500, controller.signal)
          .then(res => {
            if (!active) return;
            setCardLogs(current => {
              const byId = new Map(res.logs.map(entry => [entry.log_id, entry]));
              current.forEach(entry => byId.set(entry.log_id, entry));
              return [...byId.values()].slice(-2000);
            });
          })
          .catch(() => { /* Ignore log hydration/abort errors. */ });
      }
    };
    void hydrate();
    let retry: number | undefined;
    let socket: WebSocket | undefined;
    const connect = async () => {
      try {
        await ensureSession();
      } catch (reason) {
        if (!active) return;
        setError(reason instanceof Error ? reason.message : 'Could not authenticate session.');
        retry = window.setTimeout(() => { void connect(); }, 3000);
        return;
      }
      if (!active) return;
      const workspace = new URLSearchParams(location.search).get('workspace');
      const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : '';
      const currentSocket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws/graph${query}`);
      socket = currentSocket;
      currentSocket.onopen = () => { setConnected(true); void hydrate(); };
      currentSocket.onmessage = event => {
        try {
          const payload = JSON.parse(String(event.data)) as GraphEvent | CardLogEntry;
          if ('event_type' in payload && payload.event_type === 'CARD_LOG') {
            const logEntry = payload as CardLogEntry;
            const matchesCard = activeTaskId
              ? logEntry.kanban_id === activeTaskId
                && (!activeTaskRunId || !logEntry.run_id || logEntry.run_id === activeTaskRunId)
              : Boolean(runId) && logEntry.run_id === runId;
            if (matchesCard) {
              setCardLogs(current => {
                if (current.some(item => item.log_id === logEntry.log_id)) return current;
                const next = [...current, logEntry];
                return next.length > 2000 ? next.slice(-2000) : next;
              });
            }
            return;
          }
          const value = payload as GraphEvent;
          if (value.event_type === 'FALLBACK') {
            const meta = (value.metadata ?? {}) as Record<string, unknown>;
            const alert: FallbackAlert = {
              id: value.event_id ?? `${Date.now()}-${Math.random()}`,
              run_id: value.run_id,
              task_id: typeof meta.task_id === 'string' ? meta.task_id : undefined,
              milestone_id: typeof meta.milestone_id === 'string' ? meta.milestone_id : undefined,
              fallback_mode: typeof meta.fallback_mode === 'string' ? meta.fallback_mode : 'provider_failover',
              reason: typeof meta.reason === 'string' ? meta.reason : 'Dynamic provider fallback triggered',
              previous_provider: typeof meta.previous_provider === 'string' ? meta.previous_provider : undefined,
              previous_model: typeof meta.previous_model === 'string' ? meta.previous_model : undefined,
              provider: typeof meta.provider === 'string' ? meta.provider : value.provider,
              model: typeof meta.model === 'string' ? meta.model : undefined,
              timestamp: value.timestamp ?? new Date().toISOString(),
            };
            setFallbackAlerts(current => [alert, ...current].slice(0, 10));
          }
          if (value.event_id && value.run_id === runId) setEvents(current => mergeEvents(current, [value]));
          void refresh();
        } catch { /* Ignore malformed events; hydration restores the stream. */ }
      };
      currentSocket.onclose = () => { setConnected(false); if (active) retry = window.setTimeout(() => { void connect(); }, 3000); };
      currentSocket.onerror = () => currentSocket.close();
    };
    void connect();
    return () => {
      active = false;
      controller.abort();
      setConnected(false);
      window.clearTimeout(retry);
      socket?.close();
    };
  }, [runId, activeTaskId, activeTaskRunId, refresh]);

  const act = async (operation: () => Promise<unknown>, rethrow = false) => {
    try { setError(''); await operation(); await refresh(); }
    catch (err) {
      setError(err instanceof Error ? err.message : 'Request failed.');
      if (rethrow) throw err;
    }
  };
  const handleMoveTask = async (id: string, status: TaskStatus, rethrow = false) => {
    try {
      setError('');
      const updated = await api.updateTask(id, status);
      if ((status === 'Planning' || status === 'Running') && updated.run_id) {
        setSelectedTaskId(updated.task_id);
        setRunId(updated.run_id);
      }
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Request failed.');
      if (rethrow) throw err;
    }
  };
  const handleGroomTask = async (id: string, rethrow = false) => {
    await act(() => api.groomTask(id), rethrow);
  };
  const handleClarifyTask = async (
    id: string,
    payload: string | { answer?: string; question_answers?: QuestionAnswer[]; note?: string },
  ) => {
    await act(() => api.clarifyTask(id, payload), true);
  };
  const handlePatchTask = async (
    id: string,
    changes: Partial<{ title: string; description: string; status: TaskStatus; auto_promote: boolean }>,
  ) => {
    await act(() => api.patchTask(id, changes), true);
  };
  const submit = async (autoStart: boolean) => {
    if (!title.trim() || !description.trim()) return;
    setBusy(true);
    try {
      setError('');
      let autoPromote = true;
      try {
        const saved = window.localStorage.getItem('dagger.intake.auto_promote');
        if (saved !== null) autoPromote = saved === 'true';
      } catch { /* ignore */ }
      const task = await api.createTask(title.trim(), description.trim(), autoStart, { autoPromote });
      setModal(false); setTitle(''); setDescription('');
      setSelectedTaskId(task.task_id);
      setRunId(task.run_id ?? '');
      await refresh(); setView(autoStart ? 'graph' : 'tasks');
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not create task.'); }
    finally { setBusy(false); }
  };
  const selectRun = (nextRunId: string) => {
    setRunId(nextRunId);
    if (!nextRunId) {
      setSelectedTaskId(null);
      return;
    }
    const matchingTask = tasks.find(task => task.run_id === nextRunId);
    if (matchingTask) setSelectedTaskId(matchingTask.task_id);
  };
  const openTaskActivity = (task: Task) => {
    setSelectedTaskId(task.task_id);
    setRunId(task.run_id ?? '');
    setView('graph');
  };
  const runs = tasks.filter(task => task.run_id);
  const needsClarificationCount = tasks.filter(
    task => task.status === 'Backlog' && task.readiness === 'needs_clarification',
  ).length;

  const activeProject = projects.find(p => p.project_id === activeProjectId) ?? projects[0] ?? null;

  if (!identityLoaded) {
    return <div className="modal-backdrop"><div className="modal" role="status">Loading local identity…</div></div>;
  }
  if (!identity?.authenticated) {
    return <div className="modal-backdrop">
      <form className="modal" onSubmit={async event => {
        event.preventDefault();
        setLoginError('');
        try {
          const result = authMode === 'invite'
            ? await acceptInvitation(invitationCode, loginPassword)
            : await login(loginUsername, loginPassword);
          setIdentity(result);
          setLoginPassword('');
          await refresh();
        } catch (reason) {
          setLoginError(reason instanceof Error ? reason.message : 'Sign-in failed.');
        }
      }}>
        <div className="modal-heading"><div><h2>{authMode === 'invite' ? 'Accept project invitation' : 'DAGGER sign in'}</h2><p>Use your project-scoped human identity.</p></div></div>
        {identity?.owner_enrollment_required && <div className="error-banner" role="status">
          No Project Owner is enrolled. In an interactive terminal, run <code>dagger identity enroll-owner</code> for this repository.
        </div>}
        {loginError && <div className="error-banner" role="alert">{loginError}</div>}
        {authMode === 'invite' ? <>
          <label htmlFor="dagger-invitation">Invitation code</label>
          <input id="dagger-invitation" autoComplete="off" value={invitationCode} onChange={event => setInvitationCode(event.target.value)} required />
        </> : <>
          <label htmlFor="dagger-username">Username</label>
          <input id="dagger-username" autoComplete="username" value={loginUsername} onChange={event => setLoginUsername(event.target.value)} required />
        </>}
        <label htmlFor="dagger-password">{authMode === 'invite' ? 'Create passphrase' : 'Passphrase'}</label>
        <input id="dagger-password" type="password" autoComplete={authMode === 'invite' ? 'new-password' : 'current-password'} value={loginPassword} onChange={event => setLoginPassword(event.target.value)} required />
        <div className="modal-actions">
          <button type="button" className="secondary-button" onClick={() => { setLoginError(''); setAuthMode(authMode === 'invite' ? 'signin' : 'invite'); }}>
            {authMode === 'invite' ? 'Back to sign in' : 'Accept invitation'}
          </button>
          <button className="primary-button" type="submit">{authMode === 'invite' ? 'Accept invitation' : 'Sign in'}</button>
        </div>
      </form>
    </div>;
  }

  return <div className="app-shell">
    <aside className="sidebar"><div className="brand"><div className="brand-mark"><Command size={19} /></div><div><strong>DAGGER</strong><span>AGENT CONTROL PLANE</span></div></div><div className="workspace"><div className="workspace-icon">D</div><div><strong>Workspace</strong><span>Local environment</span></div><ChevronDown size={15} /></div><div className="nav-caption">WORKSPACE</div><nav aria-label="Main navigation">{navigation.map(item => <button key={item.id} className={`nav-item ${view === item.id ? 'selected' : ''}`} onClick={() => setView(item.id)}><item.icon size={17} />{item.label}{item.id === 'intake' && needsClarificationCount > 0 && <span className="nav-count nav-count-warn">{needsClarificationCount}</span>}{item.id === 'overview' && pendingDecisions.length > 0 && <span className="nav-count nav-count-warn">{pendingDecisions.length}</span>}{item.id === 'tasks' && <span className="nav-count">{tasks.length}</span>}</button>)}</nav><div className="sidebar-bottom"><div className="sidebar-status"><span className={`status-dot ${connected ? 'green' : 'muted'}`} /><div><strong>{connected ? 'Live updates connected' : runId ? 'Live updates offline' : 'Backend connected (idle)'}</strong><span>{runId ? 'Graph event stream' : 'Select a run to connect'}</span></div></div><div className="sidebar-version">DAGGER <span>LOCAL FIRST · v0.1</span></div></div></aside>
    <main className="main"><header className="topbar"><div className="breadcrumb"><WorkspaceSwitcher onNewProject={() => setProjectSetupOpen(true)} /> <span>/</span> <strong>{navigation.find(item => item.id === view)?.label}</strong>{projects.length > 0 && <select aria-label="Active project" value={activeProject?.project_id ?? ''} onChange={e => setActiveProjectId(e.target.value)} style={{ marginLeft: 12, fontSize: 12, padding: '3px 8px' }}>{projects.map(p => <option key={p.project_id} value={p.project_id}>{p.name}</option>)}</select>}</div><div className="top-actions"><span className="live"><span className={`status-dot ${connected ? 'green' : 'muted'}`} /> {connected ? 'LIVE' : runId ? 'OFFLINE' : 'IDLE'}</span><button className="icon-button" title="Refresh" aria-label="Refresh" onClick={() => void refresh()}><RefreshCw size={16} /></button><div className="avatar">D</div></div></header>
      <div className="content">{identity.local_trust_mode && <div className="error-banner" role="status">
        Trusted local mode: local clients, including agents, can act as the Project Owner without signing in.
      </div>}{error && <div className="error-banner" role="alert">{error}<button aria-label="Dismiss error" onClick={() => setError('')}><X size={15} /></button></div>}
        {fallbackAlerts.length > 0 && (
          <div
            className="error-banner"
            role="status"
            style={{ background: 'rgba(245, 158, 11, 0.14)', borderColor: 'rgba(245, 158, 11, 0.45)', color: '#fbbf24' }}
          >
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
              <AlertTriangle size={16} />
              <strong>Degraded / Fallback Mode ({fallbackAlerts[0].fallback_mode}):</strong>{' '}
              {fallbackAlerts[0].previous_provider ? `${fallbackAlerts[0].previous_provider} -> ` : ''}
              {fallbackAlerts[0].provider ?? 'fallback'} — {fallbackAlerts[0].reason}
            </span>
            <button aria-label="Dismiss fallback warning" onClick={() => setFallbackAlerts([])}><X size={15} /></button>
          </div>
        )}
        <div className="page-heading"><div><div className="eyebrow"><span className="status-dot green" /> YOUR CONTROL PLANE</div><h1>{view === 'intake' ? 'Conversational intake' : view === 'overview' ? 'Mission control' : view === 'graph' ? 'Live graph' : view === 'tasks' ? 'Task board' : view === 'orchestration' ? 'Dynamic orchestration' : 'Agent registry'}</h1><p>{view === 'intake' ? 'Scope ideas with /grillme discovery, attach files, and promote ready tasks into Planning.' : view === 'overview' ? 'Your agents, tasks, and workflows at a glance.' : view === 'graph' ? 'See how your agents work together in real time.' : view === 'tasks' ? 'Track and manage work across your agents.' : view === 'orchestration' ? 'Manage provider discovery, capability matrices, allowance pools, and assignment decisions.' : 'Discover available agents and endpoint capabilities.'}</p></div><button className="primary-button" onClick={() => setModal(true)}><Plus size={16} /> New task</button></div>
        {view === 'intake' && (
          <div style={{ display: 'grid', gap: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <div className="view-mode-tabs" role="tablist" aria-label="Intake mode">
                <button
                  type="button"
                  role="tab"
                  aria-selected={intakeMode === 'discovery'}
                  className={`view-mode-tab ${intakeMode === 'discovery' ? 'active' : ''}`}
                  onClick={() => setIntakeMode('discovery')}
                >
                  Guided Discovery
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={intakeMode === 'chat'}
                  className={`view-mode-tab ${intakeMode === 'chat' ? 'active' : ''}`}
                  onClick={() => setIntakeMode('chat')}
                >
                  Intake Chat
                </button>
              </div>
              <button type="button" className="secondary-button" onClick={() => setProjectSetupOpen(true)}>
                <Plus size={14} /> New Project
              </button>
            </div>
            {intakeMode === 'discovery' ? (
              activeProject ? (
                <GuidedDiscoveryPanel
                  project={activeProject}
                  onProjectUpdated={() => void refresh()}
                  onPlanGenerated={() => {
                    setOverviewSubTab('plan');
                    setView('overview');
                  }}
                />
              ) : (
                <div className="panel" style={{ padding: 24, textAlign: 'center' }}>
                  <p style={{ color: '#9c9eab', fontSize: 13, marginBottom: 12 }}>
                    Create or select a project to start Guided Project Discovery.
                  </p>
                  <button type="button" className="primary-button" onClick={() => setProjectSetupOpen(true)}>
                    <Plus size={14} /> New Project
                  </button>
                </div>
              )
            ) : (
              <IntakeWorkspace
                tasks={tasks}
                onRefresh={refresh}
                onMove={handleMoveTask}
                onGroom={handleGroomTask}
                onClarify={handleClarifyTask}
                onOpenRegistry={() => setView('agents')}
                onOpenBoard={() => setView('tasks')}
                onOpenTaskActivity={openTaskActivity}
              />
            )}
          </div>
        )}
        {view === 'overview' && (
          <div style={{ display: 'grid', gap: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <div className="view-mode-tabs" role="tablist" aria-label="Project lifecycle sections" style={{ flexWrap: 'wrap' }}>
                {(
                  [
                    ['overview', 'Overview'],
                    ['discovery', 'Discovery'],
                    ['requirements', 'Requirements'],
                    ['plan', 'Plan'],
                    ['backlog', 'Backlog'],
                    ['sprints', 'Sprints'],
                    ['decisions', `Decisions${pendingDecisions.length ? ` (${pendingDecisions.length})` : ''}`],
                    ['changes', 'Changes'],
                    ['activity', 'Activity'],
                    ['execution', 'Execution'],
                  ] as const
                ).map(([id, label]) => {
                  const tabKey = id === 'requirements' ? 'knowledge' : id === 'changes' ? 'change_requests' : id;
                  return (
                    <button
                      key={id}
                      type="button"
                      role="tab"
                      aria-selected={overviewSubTab === tabKey}
                      className={`view-mode-tab ${overviewSubTab === tabKey ? 'active' : ''}`}
                      onClick={() => setOverviewSubTab(tabKey)}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
              <button type="button" className="secondary-button" onClick={() => setProjectSetupOpen(true)}>
                <Plus size={14} /> New Project
              </button>
            </div>

            {overviewSubTab === 'decisions' ? (
              <DecisionsInbox projectId={activeProject?.project_id} />
            ) : overviewSubTab === 'execution' ? (
              <>
                <div className="stats-grid"><Stat icon={Bot} label="TOTAL AGENTS" value={agents.length} note="Configured agents" /><Stat icon={Activity} label="RUNNING TASKS" value={tasks.filter(task => task.status === 'Running').length} note="Currently in progress" /><Stat icon={Check} label="COMPLETED" value={tasks.filter(task => task.status === 'Done').length} note="Tasks finished" /><Stat icon={GitBranch} label="GRAPH EVENTS" value={events.length} note="In selected run" /></div>
                <div className="panel graph-panel"><GraphHeader runs={runs} runId={runId} onRun={selectRun} connected={connected} /><LiveGraph events={events} selected={selectedNode} onSelect={setSelectedNode} /></div>
                <div className="panel recent-panel"><div className="panel-header"><div><h2>Recent tasks</h2><p>The latest work in your workspace</p></div><button className="text-button" onClick={() => setView('tasks')}>View all <ArrowRight size={14} /></button></div>{tasks.length ? <div className="recent-list">{tasks.slice(0, 5).map(task => <div className="recent-row recent-row-clickable" key={task.task_id} onClick={() => openTaskActivity(task)}><div className="recent-icon"><CircleDot size={16} /></div><div className="recent-title"><strong>{task.title}</strong><span>{task.description}</span></div><span className="task-status">{task.status}</span></div>)}</div> : <div className="empty-line">No tasks yet. Create a task to get started.</div>}</div>
              </>
            ) : !activeProject ? (
              <div className="panel" style={{ padding: 24, textAlign: 'center' }}>
                <p style={{ color: '#9c9eab', fontSize: 13, marginBottom: 12 }}>
                  No project selected. Create a project to access Overview, Discovery, Requirements, Plan, Backlog, and Sprints.
                </p>
                <button type="button" className="primary-button" onClick={() => setProjectSetupOpen(true)}>
                  <Plus size={14} /> New Project
                </button>
              </div>
            ) : overviewSubTab === 'overview' ? (
              <ProjectOverview projectId={activeProject.project_id} onNavigateTab={tab => setOverviewSubTab(tab)} />
            ) : overviewSubTab === 'discovery' ? (
              <GuidedDiscoveryPanel
                project={activeProject}
                onProjectUpdated={() => void refresh()}
                onPlanGenerated={() => setOverviewSubTab('plan')}
              />
            ) : overviewSubTab === 'knowledge' ? (
              <KnowledgeModelView projectId={activeProject.project_id} />
            ) : overviewSubTab === 'plan' ? (
              <PlanReviewView
                projectId={activeProject.project_id}
                onPublished={() => void refresh()}
                onAuthorized={() => void refresh()}
              />
            ) : overviewSubTab === 'backlog' ? (
              <BacklogHierarchyView projectId={activeProject.project_id} />
            ) : overviewSubTab === 'sprints' ? (
              <SprintRoadmapView projectId={activeProject.project_id} />
            ) : overviewSubTab === 'change_requests' ? (
              <ChangeRequestsView projectId={activeProject.project_id} />
            ) : (
              <ProjectActivityView projectId={activeProject.project_id} />
            )}
          </div>
        )}
        {view === 'graph' && (
          <div className="panel graph-panel full-graph">
            <GraphHeader runs={runs} runId={runId} onRun={selectRun} connected={connected} graphTab={graphTab} onGraphTab={setGraphTab} />
            {graphTab === 'graph' && <LiveGraph events={events} selected={selectedNode} onSelect={setSelectedNode} />}
            {graphTab === 'terminal' && <CardTerminal task={activeTask} logs={cardLogs} connected={connected} />}
            {graphTab === 'split' && (
              <div className="split-graph-terminal">
                <LiveGraph events={events} selected={selectedNode} onSelect={setSelectedNode} />
                <CardTerminal task={activeTask} logs={cardLogs} connected={connected} />
              </div>
            )}
          </div>
        )}
        {view === 'tasks' && <><div className="board-intro"><span>{tasks.length} total tasks</span><span>Drag a card handle or use its menu to update status · Click a card for details</span></div><KanbanBoard tasks={tasks} selectedTaskId={selectedTaskId} onSelectTask={openTaskActivity} onOpenDetail={task => setDetailTaskId(task.task_id)} onMove={(id, status) => void handleMoveTask(id, status)} onApprove={id => void act(() => api.approve(id))} onGroom={handleGroomTask} onClarify={handleClarifyTask} assignmentsByTask={dynamicDecisions.reduce<Record<string, AssignmentDecision>>((acc, d) => { if (!acc[d.task_id]) acc[d.task_id] = d; return acc; }, {})} failoversByTask={dynamicFailovers.reduce<Record<string, FailoverEvent[]>>((acc, ev) => { (acc[ev.task_id] ??= []).push(ev); return acc; }, {})} onQuickReassign={task => setDetailTaskId(task.task_id)} fallbackAlerts={fallbackAlerts} projects={projects} onOpenDiscovery={projectId => { setActiveProjectId(projectId); setOverviewSubTab('discovery'); setView('overview'); }} onOpenPlan={projectId => { setActiveProjectId(projectId); setOverviewSubTab('plan'); setView('overview'); }} /></>}
        {view === 'orchestration' && <DynamicOrchestrationDashboard fallbackAlerts={fallbackAlerts} />}
        {view === 'agents' && (
          <ContainerRegistry
            agents={agents}
            capabilities={capabilities}
            providers={providers}
            usage={usage}
            rolodex={rolodex}
            skills={skills}
            skillSources={skillSources}
            onReload={refresh}
            onRefreshRegistry={() => act(api.refreshRegistry)}
          />
        )}
      </div></main>
    {modal && <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !busy) setModal(false); }}><div className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div className="modal-heading"><div><h2 id="modal-title">Create a task</h2><p>Give your agents something to work on.</p></div><button className="icon-button" aria-label="Close" onClick={() => setModal(false)} disabled={busy}><X size={17} /></button></div><form onSubmit={event => { event.preventDefault(); void submit(false); }}><label htmlFor="task-title">Title</label><input id="task-title" value={title} onChange={event => setTitle(event.target.value)} placeholder="e.g. Research authentication options" required autoFocus /><label htmlFor="task-description">Description</label><textarea id="task-description" value={description} onChange={event => setDescription(event.target.value)} placeholder="Describe what you'd like your agents to do..." rows={5} required /><div className="modal-actions"><button type="button" className="secondary-button" onClick={() => setModal(false)} disabled={busy}>Cancel</button><button type="submit" className="secondary-button" disabled={busy || !title.trim() || !description.trim()}>Add to board</button><button type="button" className="primary-button" disabled={busy || !title.trim() || !description.trim()} onClick={() => void submit(true)}>{busy && <LoaderCircle size={15} className="spin" />} Create &amp; run</button></div></form></div></div>}
    <ProjectSetupModal
      open={projectSetupOpen}
      onClose={() => setProjectSetupOpen(false)}
      onCreated={project => {
        setActiveProjectId(project.project_id);
        setOverviewSubTab('discovery');
        setView('overview');
        void refresh();
      }}
    />
    <TaskDetailModal
      fallbackAlerts={fallbackAlerts}
      task={tasks.find(t => t.task_id === detailTaskId) ?? null}
      onClose={() => setDetailTaskId(null)}
      onPatchTask={handlePatchTask}
      onMove={(id, status) => handleMoveTask(id, status, true)}
      onGroom={id => handleGroomTask(id, true)}
      onClarify={handleClarifyTask}
      onApprove={id => act(() => api.approve(id), true)}
      onOpenActivity={task => {
        setDetailTaskId(null);
        openTaskActivity(task);
      }}
      assignment={dynamicDecisions.find(d => d.task_id === detailTaskId) ?? null}
      failovers={dynamicFailovers.filter(ev => ev.task_id === detailTaskId)}
      onReassign={async payload => {
        await api.dynamic.reassign({
          ...payload,
          project_id: 'default',
          reason: 'manual_override',
        });
        await refresh();
      }}
    />
  </div>;
}

function GraphHeader({
  runs,
  runId,
  onRun,
  connected,
  graphTab,
  onGraphTab,
}: {
  runs: Task[];
  runId: string;
  onRun: (id: string) => void;
  connected: boolean;
  graphTab?: GraphTab;
  onGraphTab?: (tab: GraphTab) => void;
}) {
  return (
    <div className="panel-header">
      <div>
        <h2>Agent graph <span className="pill"><span className={`status-dot ${connected ? 'green' : 'muted'}`} /> {connected ? 'Live' : runId ? 'Offline' : 'Idle'}</span></h2>
        <p>Events and connections for the selected run</p>
      </div>
      <div className="graph-header-controls">
        {graphTab && onGraphTab && (
          <div className="view-mode-tabs" role="tablist" aria-label="Activity view mode">
            {(
              [
                { id: 'split', label: 'Split' },
                { id: 'graph', label: 'Live Graph' },
                { id: 'terminal', label: 'Activity Terminal' },
              ] as { id: GraphTab; label: string }[]
            ).map(tab => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={graphTab === tab.id}
                className={`view-mode-tab ${graphTab === tab.id ? 'active' : ''}`}
                onClick={() => onGraphTab(tab.id)}
              >
                {tab.label}
              </button>
            ))}
          </div>
        )}
        <label className="run-select">Run <select value={runId} onChange={event => onRun(event.target.value)}><option value="">Select a run</option>{runs.map(task => <option key={task.task_id} value={task.run_id || ''}>{task.title} · {task.run_id?.slice(0, 8)}</option>)}</select></label>
      </div>
    </div>
  );
}

function Stat({ icon: Icon, label, value, note }: { icon: typeof Bot; label: string; value: number; note: string }) {
  return <div className="stat-card"><div className="stat-head"><span>{label}</span><Icon size={16} /></div><div className="stat-value">{value.toString().padStart(2, '0')}</div><div className="stat-note">{note}</div></div>;
}
export default App;
