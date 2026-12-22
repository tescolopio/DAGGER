import { useState, type FormEvent } from 'react';
import { FolderGit2, FileText, LoaderCircle, Sparkles, Upload, Wrench, X, Zap } from 'lucide-react';
import { api } from '../api';
import type {
  ExperienceLevel,
  ProjectRecord,
  ProjectAIMode,
  ProjectSetupSession,
  SetupMode,
} from '../types';
import type { SchedulingStrategy } from '../types/project';

const SETUP_MODES: {
  id: SetupMode;
  label: string;
  description: string;
  recommended?: boolean;
  icon: typeof Sparkles;
}[] = [
  {
    id: 'guided_discovery',
    label: 'Guided Project Discovery',
    description: 'Clarify scope, architecture, and MVP before planning; generation source is selected below.',
    recommended: true,
    icon: Sparkles,
  },
  {
    id: 'import_existing',
    label: 'Import Existing Project',
    description: 'Inspect an existing local repository read-only to extract stack signals and backlog.',
    icon: FolderGit2,
  },
  {
    id: 'import_requirements',
    label: 'Import Requirements Document',
    description: 'Paste or upload a spec/PRD to extract structured requirements and constraints.',
    icon: FileText,
  },
  {
    id: 'quick_setup',
    label: 'Quick Project Setup',
    description: 'Provide a concise summary and fast-track to plan generation.',
    icon: Zap,
  },
  {
    id: 'manual_planning',
    label: 'Manual Planning',
    description: 'Start with an empty project and author knowledge items, sprints, and tasks directly.',
    icon: Wrench,
  },
];

export default function ProjectSetupModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (project: ProjectRecord, setupSession?: ProjectSetupSession) => void;
}) {
  const [setupMode, setSetupMode] = useState<SetupMode>('guided_discovery');
  const [aiMode, setAiMode] = useState<ProjectAIMode>('AI_DRIVEN');
  const [name, setName] = useState('');
  const [key, setKey] = useState('');
  const [description, setDescription] = useState('');
  const [workspacePath, setWorkspacePath] = useState('');
  const [docTitle, setDocTitle] = useState('');
  const [requirementsDoc, setRequirementsDoc] = useState('');
  const [experienceLevel, setExperienceLevel] = useState<ExperienceLevel>('intermediate');
  const [schedulingStrategy, setSchedulingStrategy] = useState<SchedulingStrategy>('milestone_based');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [createdInfo, setCreatedInfo] = useState<{
    project: ProjectRecord;
    session?: ProjectSetupSession;
    refCode?: string | null;
  } | null>(null);

  if (!open) return null;

  const handleFileUpload = async (file: File | undefined) => {
    if (!file) return;
    try {
      const text = await file.text();
      if (!docTitle.trim()) setDocTitle(file.name);
      setRequirementsDoc(text);
    } catch {
      setError('Could not read the selected file.');
    }
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError('');
    try {
      const combinedDescription = [
        key.trim() ? `[Key: ${key.trim().toUpperCase()}]` : '',
        description.trim(),
      ]
        .filter(Boolean)
        .join(' ');
      const docPayload =
        setupMode === 'import_requirements' && requirementsDoc.trim()
          ? `${docTitle.trim() ? `# ${docTitle.trim()}\n\n` : ''}${requirementsDoc.trim()}`
          : null;

      const res = await api.projects.createProject({
        name: name.trim(),
        description: combinedDescription || undefined,
        setup_mode: setupMode,
        workspace_path: setupMode === 'import_existing' ? workspacePath.trim() || null : null,
        requirements_doc: docPayload,
        experience_level: experienceLevel,
        scheduling_strategy: schedulingStrategy,
        ai_mode: aiMode,
      });

      const refCode = res.setup_task?.ref_code ?? res.project.setup_task_id ?? null;
      setCreatedInfo({ project: res.project, session: res.setup_session, refCode });
      onCreated(res.project, res.setup_session);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create project.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      onMouseDown={event => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="project-setup-title" style={{ maxWidth: 680 }}>
        <div className="modal-heading">
          <div>
            <h2 id="project-setup-title">New Project Setup</h2>
            <p>Choose how you want DAGGER to discover, structure, and plan your project.</p>
          </div>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose} disabled={busy}>
            <X size={17} />
          </button>
        </div>

        {error && (
          <div className="error-banner" role="alert" style={{ marginBottom: 14 }}>
            <span>{error}</span>
            <button type="button" aria-label="Dismiss error" onClick={() => setError('')}>
              <X size={14} />
            </button>
          </div>
        )}

        {createdInfo ? (
          <div className="panel" style={{ padding: 18 }}>
            <h3 style={{ marginBottom: 8 }}>Project Created: {createdInfo.project.name}</h3>
            <p style={{ color: '#9c9eab', fontSize: 13, marginBottom: 12 }}>
              Setup mode: <strong>{createdInfo.project.setup_mode}</strong>
              {' · '}
              Operating mode: <strong>{createdInfo.project.ai_mode}</strong>
              {createdInfo.refCode && (
                <>
                  {' '}
                  · Setup card: <span className="pill">{createdInfo.refCode}</span>
                </>
              )}
            </p>
            <div className="modal-actions">
              <button type="button" className="primary-button" onClick={onClose}>
                Continue to Project
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={e => void handleSubmit(e)}>
            <div style={{ display: 'grid', gap: 8, marginBottom: 16 }}>
              {SETUP_MODES.map(mode => {
                const Icon = mode.icon;
                const active = setupMode === mode.id;
                return (
                  <button
                    key={mode.id}
                    type="button"
                    onClick={() => {
                      setSetupMode(mode.id);
                      if (mode.id === 'manual_planning') setAiMode('MANUAL');
                      else if (setupMode === 'manual_planning' && aiMode === 'MANUAL') setAiMode('AI_DRIVEN');
                    }}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      gap: 12,
                      textAlign: 'left',
                      padding: '10px 12px',
                      borderRadius: 8,
                      border: `1px solid ${active ? '#c4b5fd' : '#2b2d35'}`,
                      background: active ? 'rgba(196, 181, 253, 0.1)' : '#15161c',
                      color: '#e9ebef',
                    }}
                  >
                    <Icon size={17} style={{ marginTop: 2, color: active ? '#c4b5fd' : '#8d8e9a', flexShrink: 0 }} />
                    <div style={{ flex: 1 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, fontWeight: 600 }}>
                        <span>{mode.label}</span>
                        {mode.recommended && (
                          <span
                            className="pill"
                            style={{ background: 'rgba(196, 181, 253, 0.18)', color: '#d3c8ff', fontSize: 10 }}
                          >
                            Recommended
                          </span>
                        )}
                      </div>
                      <div style={{ fontSize: 12, color: '#8d8e9a', marginTop: 2 }}>{mode.description}</div>
                    </div>
                  </button>
                );
              })}
            </div>

            <fieldset style={{ border: '1px solid #2b2d35', borderRadius: 8, padding: 12, margin: '0 0 16px' }}>
              <legend style={{ padding: '0 6px', fontSize: 12, color: '#b8bac4' }}>Project operating mode</legend>
              {([
                ['AI_DRIVEN', 'AI-driven', 'Use a dynamically selected authorized subscription or local model. No template fallback.'],
                ['ASSISTED_TEMPLATE', 'Assisted template', 'Use visibly labeled deterministic discovery questions and planning templates.'],
                ['MANUAL', 'Manual', 'Manage project knowledge, backlog, releases, and sprints without generated plans.'],
              ] as const).map(([value, label, descriptionText]) => (
                <label key={value} style={{ display: 'flex', alignItems: 'flex-start', gap: 8, margin: '8px 0', cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="project-ai-mode"
                    value={value}
                    checked={aiMode === value}
                    onChange={() => setAiMode(value)}
                    style={{ marginTop: 3 }}
                  />
                  <span>
                    <strong style={{ display: 'block', fontSize: 12 }}>{label}</strong>
                    <span style={{ fontSize: 11, color: '#8d8e9a' }}>{descriptionText}</span>
                  </span>
                </label>
              ))}
              <p style={{ fontSize: 11, color: '#8d8e9a', margin: '8px 0 0' }}>
                Metered API providers remain disabled.
              </p>
            </fieldset>

            <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: 12 }}>
              <div>
                <label htmlFor="proj-name">Project Name</label>
                <input
                  id="proj-name"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  placeholder="e.g. RiffForge Audio Engine"
                  required
                  autoFocus
                />
              </div>
              <div>
                <label htmlFor="proj-key">Short Key (optional)</label>
                <input
                  id="proj-key"
                  value={key}
                  onChange={e => setKey(e.target.value.toUpperCase().slice(0, 8))}
                  placeholder="e.g. RF"
                />
              </div>
            </div>

            <label htmlFor="proj-desc">Description / General Idea</label>
            <textarea
              id="proj-desc"
              value={description}
              onChange={e => setDescription(e.target.value)}
              placeholder="Describe what you are building, target users, and key goals..."
              rows={3}
            />

            {setupMode === 'import_existing' && (
              <>
                <label htmlFor="proj-repo">Local Repository Path</label>
                <input
                  id="proj-repo"
                  value={workspacePath}
                  onChange={e => setWorkspacePath(e.target.value)}
                  placeholder="/path/to/existing/repo"
                  required
                />
              </>
            )}

            {setupMode === 'import_requirements' && (
              <div style={{ marginTop: 8 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <label htmlFor="proj-doc-title">Requirements Document</label>
                  <label
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 6,
                      fontSize: 12,
                      color: '#c4b5fd',
                      cursor: 'pointer',
                      margin: 0,
                    }}
                  >
                    <Upload size={13} /> Upload file
                    <input
                      type="file"
                      accept=".md,.txt,.json,.yaml,.yml"
                      style={{ display: 'none' }}
                      onChange={e => void handleFileUpload(e.target.files?.[0])}
                    />
                  </label>
                </div>
                <input
                  id="proj-doc-title"
                  value={docTitle}
                  onChange={e => setDocTitle(e.target.value)}
                  placeholder="Document title (e.g. Product Requirements v1)"
                  style={{ marginBottom: 8 }}
                />
                <textarea
                  value={requirementsDoc}
                  onChange={e => setRequirementsDoc(e.target.value)}
                  placeholder="Paste requirements markdown, user stories, or constraints..."
                  rows={4}
                  required
                />
              </div>
            )}

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
              <div>
                <label htmlFor="proj-exp">Experience Level</label>
                <select
                  id="proj-exp"
                  value={experienceLevel}
                  onChange={e => setExperienceLevel(e.target.value as ExperienceLevel)}
                >
                  <option value="beginner">Beginner (plain-language guidance)</option>
                  <option value="intermediate">Intermediate</option>
                  <option value="expert">Expert (concise technical)</option>
                </select>
              </div>
              <div>
                <label htmlFor="proj-sched">Scheduling Strategy</label>
                <select
                  id="proj-sched"
                  value={schedulingStrategy}
                  onChange={e => setSchedulingStrategy(e.target.value as SchedulingStrategy)}
                >
                  <option value="milestone_based">Milestone-based (Default)</option>
                  <option value="time_based">Time-based</option>
                  <option value="resource_capacity_based">Resource capacity-based</option>
                  <option value="continuous_delivery">Continuous delivery</option>
                  <option value="manual_progression">Manual progression</option>
                </select>
              </div>
            </div>

            <div className="modal-actions">
              <button type="button" className="secondary-button" onClick={onClose} disabled={busy}>
                Cancel
              </button>
              <button type="submit" className="primary-button" disabled={busy || !name.trim()}>
                {busy && <LoaderCircle size={15} className="spin" />} Create Project
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
