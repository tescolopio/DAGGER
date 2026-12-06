import { useEffect, useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Eye,
  Lock,
  Pencil,
  Search,
  X,
} from 'lucide-react';
import { api } from '../api';
import type { Agent, ProviderStatus } from '../types';

type GroupByMode = 'provider' | 'access' | 'flat';
type QuickFilter = 'all' | 'active' | 'write' | 'readonly' | `provider:${string}`;

interface ContainerExplorerProps {
  agents: Agent[];
  providers: ProviderStatus[];
  onReload: () => Promise<void>;
}

const READ_ONLY_TOOLS = new Set(['read', 'search']);

export function isReadOnlyContainer(agent: Agent): boolean {
  const tools = Array.isArray(agent.allowed_tools) ? agent.allowed_tools : [];
  if (tools.length === 0) return true;
  return tools.every(t => READ_ONLY_TOOLS.has(String(t).trim().toLowerCase()));
}

function getSkillsList(agent: Agent): string[] {
  const skills = Array.isArray(agent.skills) ? agent.skills : [];
  const strengths = Array.isArray(agent.strengths) ? agent.strengths : [];
  const seen = new Set<string>();
  const merged: string[] = [];
  for (const item of [...skills, ...strengths]) {
    const val = String(item || '').trim();
    if (val && !seen.has(val)) {
      seen.add(val);
      merged.push(val);
    }
  }
  return merged;
}

function resolveProviderId(agent: Agent): string {
  const sp = typeof agent.service_provider === 'string' ? agent.service_provider.trim().toLowerCase() : '';
  if (sp) return sp;
  const provider = (agent.provider || '').trim().toLowerCase();
  if (provider !== 'api') return provider;
  const cid = (agent.container_id || '').trim().toLowerCase();
  const burl = (agent.base_url || '').trim().toLowerCase();
  const model = (agent.model || '').trim().toLowerCase();
  if (cid.includes('groq') || burl.includes('groq.com')) return 'groq';
  if (cid.includes('tavily') || model === 'tavily-search') return 'tavily';
  if (agent.cost_tier === 'local_free' || cid === 'local_triage') return 'local';
  if (burl) {
    try {
      const host = new URL(burl).hostname.toLowerCase();
      if (
        (host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]') &&
        !cid.includes('custom')
      ) {
        return 'local';
      }
    } catch {
      // Ignore malformed URLs.
    }
  }
  return 'api';
}

function getAllowedTools(agent: Agent): string[] {
  return Array.isArray(agent.allowed_tools) ? agent.allowed_tools.filter(Boolean) : [];
}

function getWritePaths(agent: Agent): string[] {
  return Array.isArray(agent.allowed_write_paths)
    ? agent.allowed_write_paths.filter(Boolean)
    : [];
}

export default function ContainerExplorer({
  agents,
  providers,
  onReload,
}: ContainerExplorerProps) {
  const [search, setSearch] = useState('');
  const [quickFilter, setQuickFilter] = useState<QuickFilter>('all');
  const [groupBy, setGroupBy] = useState<GroupByMode>('provider');
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({});
  const [bulkBusyGroup, setBulkBusyGroup] = useState<string | null>(null);
  const [optimisticActive, setOptimisticActive] = useState<Record<string, boolean>>({});
  const [optimisticModels, setOptimisticModels] = useState<Record<string, string | null>>({});
  const [actionError, setActionError] = useState<string | null>(null);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [drawerModel, setDrawerModel] = useState<string>('');
  const [drawerCustomModel, setDrawerCustomModel] = useState<string>('');
  const [drawerSaveBusy, setDrawerSaveBusy] = useState(false);
  const [drawerFeedback, setDrawerFeedback] = useState<{
    type: 'saved' | 'error';
    message: string;
  } | null>(null);

  const effectiveAgents = useMemo(
    () =>
      agents.map(a => ({
        ...a,
        active:
          optimisticActive[a.container_id] !== undefined
            ? optimisticActive[a.container_id]
            : a.active,
        model:
          optimisticModels[a.container_id] !== undefined
            ? optimisticModels[a.container_id]
            : a.model,
      })),
    [agents, optimisticActive, optimisticModels],
  );

  const providerPills = useMemo(() => {
    const set = new Set<string>();
    effectiveAgents.forEach(a => {
      const p = (a.provider || '').trim().toLowerCase();
      if (p) set.add(p);
    });
    return [...set].sort();
  }, [effectiveAgents]);

  const filteredAgents = useMemo(() => {
    const q = search.trim().toLowerCase();
    return effectiveAgents.filter(agent => {
      if (quickFilter === 'active' && !agent.active) return false;
      if (quickFilter === 'write' && isReadOnlyContainer(agent)) return false;
      if (quickFilter === 'readonly' && !isReadOnlyContainer(agent)) return false;
      if (quickFilter.startsWith('provider:')) {
        const targetProvider = quickFilter.slice('provider:'.length);
        if ((agent.provider || '').trim().toLowerCase() !== targetProvider) return false;
      }

      if (!q) return true;
      const skills = getSkillsList(agent).join(' ').toLowerCase();
      const haystack = [
        agent.container_id,
        agent.name,
        agent.provider,
        agent.role,
        agent.model || '',
        skills,
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [effectiveAgents, quickFilter, search]);

  const groups = useMemo(() => {
    if (groupBy === 'flat') {
      return [
        {
          key: 'all',
          label: 'All Containers',
          items: filteredAgents,
        },
      ];
    }

    const map = new Map<string, Agent[]>();
    filteredAgents.forEach(agent => {
      const key =
        groupBy === 'provider'
          ? (agent.provider || 'unknown').trim().toLowerCase()
          : isReadOnlyContainer(agent)
            ? 'readonly'
            : 'write';
      const list = map.get(key) ?? [];
      list.push(agent);
      map.set(key, list);
    });

    const entries = [...map.entries()];
    if (groupBy === 'provider') {
      entries.sort((a, b) => a[0].localeCompare(b[0]));
    } else {
      entries.sort((a, b) => (a[0] === 'write' ? -1 : b[0] === 'write' ? 1 : 0));
    }

    return entries.map(([key, items]) => ({
      key,
      label:
        groupBy === 'provider'
          ? key
          : key === 'write'
            ? 'Write Workers'
            : 'Read-Only Auditors',
      items,
    }));
  }, [filteredAgents, groupBy]);

  const selectedAgent = useMemo(
    () => effectiveAgents.find(a => a.container_id === selectedId) ?? null,
    [effectiveAgents, selectedId],
  );

  const selectedProviderModels = useMemo(() => {
    if (!selectedAgent) return [];
    const targetProvider = resolveProviderId(selectedAgent);
    const prov = providers.find(
      p => p.provider_id.toLowerCase() === targetProvider,
    );
    const models = prov?.available_models ?? [];
    return models.filter(m => m.available !== false);
  }, [providers, selectedAgent]);

  useEffect(() => {
    if (!selectedAgent) return;
    const currentModel = (selectedAgent.model ?? '').trim();
    const matched = selectedProviderModels.find(
      m => m.model_id === currentModel || (m.display_name && m.display_name === currentModel),
    );
    if (matched) {
      setDrawerModel(matched.model_id);
      setDrawerCustomModel('');
    } else if (!currentModel) {
      setDrawerModel('');
      setDrawerCustomModel('');
    } else {
      setDrawerModel('__custom__');
      setDrawerCustomModel(currentModel);
    }
    setDrawerFeedback(null);
  }, [selectedAgent?.container_id, selectedProviderModels]);

  useEffect(() => {
    if (!selectedId) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSelectedId(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedId]);

  const handleToggleRow = async (agent: Agent) => {
    const id = agent.container_id;
    const nextActive = !agent.active;
    setActionError(null);
    setBusyIds(prev => ({ ...prev, [id]: true }));
    setOptimisticActive(prev => ({ ...prev, [id]: nextActive }));
    try {
      await api.patchContainer(id, { active: nextActive });
      await onReload();
      setOptimisticActive(prev => {
        const copy = { ...prev };
        delete copy[id];
        return copy;
      });
    } catch (err) {
      setOptimisticActive(prev => {
        const copy = { ...prev };
        delete copy[id];
        return copy;
      });
      setActionError(err instanceof Error ? err.message : 'Failed to update container');
    } finally {
      setBusyIds(prev => {
        const copy = { ...prev };
        delete copy[id];
        return copy;
      });
    }
  };

  const handleBulkToggleGroup = async (
    groupKey: string,
    items: Agent[],
    targetActive: boolean,
  ) => {
    setActionError(null);
    setBulkBusyGroup(groupKey);
    try {
      if (groupBy === 'provider') {
        await api.bulkToggleContainers({
          provider: groupKey,
          ...(quickFilter === 'readonly'
            ? { read_only: true }
            : quickFilter === 'write'
              ? { read_only: false }
              : {}),
          active: targetActive,
        });
      } else if (groupBy === 'access') {
        await api.bulkToggleContainers({
          read_only: groupKey === 'readonly',
          ...(quickFilter.startsWith('provider:')
            ? { provider: quickFilter.slice('provider:'.length) }
            : {}),
          active: targetActive,
        });
      } else {
        await Promise.all(
          items.map(item => api.patchContainer(item.container_id, { active: targetActive })),
        );
      }
      await onReload();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to bulk-toggle group');
    } finally {
      setBulkBusyGroup(null);
    }
  };

  const resolvedDrawerModel =
    drawerModel === '__custom__' ? drawerCustomModel.trim() : drawerModel.trim();
  const canSaveDrawerModel =
    Boolean(selectedAgent) &&
    Boolean(resolvedDrawerModel) &&
    resolvedDrawerModel !== (selectedAgent?.model ?? '').trim();

  const handleSaveDrawerModel = async () => {
    if (!selectedAgent || !resolvedDrawerModel) return;
    setDrawerSaveBusy(true);
    setDrawerFeedback(null);
    try {
      await api.patchContainer(selectedAgent.container_id, { model: resolvedDrawerModel });
      setOptimisticModels(prev => ({ ...prev, [selectedAgent.container_id]: resolvedDrawerModel }));
      await onReload();
      setOptimisticModels(prev => {
        const copy = { ...prev };
        delete copy[selectedAgent.container_id];
        return copy;
      });
      setDrawerFeedback({ type: 'saved', message: 'Model updated' });
    } catch (err) {
      setDrawerFeedback({
        type: 'error',
        message: err instanceof Error ? err.message : 'Failed to save model',
      });
    } finally {
      setDrawerSaveBusy(false);
    }
  };

  const toggleGroupCollapse = (key: string) => {
    setCollapsedGroups(prev => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <section className="registry-explorer" aria-label="Container Registry Explorer">
      <div className="registry-heading">
        <div>
          <h2>Agent containers</h2>
          <p>
            Scannable, filterable container roster ({filteredAgents.length} of{' '}
            {effectiveAgents.length} shown)
          </p>
        </div>
      </div>

      {actionError && (
        <div className="error-banner" role="alert">
          <span>{actionError}</span>
          <button type="button" onClick={() => setActionError(null)} aria-label="Dismiss error">
            <X size={14} />
          </button>
        </div>
      )}

      {/* Sticky Filter & Search Bar */}
      <div className="explorer-toolbar panel">
        <div className="explorer-toolbar-top">
          <div className="explorer-search">
            <Search size={14} />
            <input
              type="text"
              value={search}
              onChange={e => setSearch(e.target.value)}
              placeholder="Search id, provider, role, model, skills…"
              aria-label="Search containers"
            />
            {search && (
              <button
                type="button"
                className="explorer-search-clear"
                onClick={() => setSearch('')}
                aria-label="Clear search"
              >
                <X size={13} />
              </button>
            )}
          </div>

          <label className="explorer-groupby">
            <span>Group by</span>
            <select
              value={groupBy}
              onChange={e => setGroupBy(e.target.value as GroupByMode)}
              aria-label="Group containers by"
            >
              <option value="provider">Provider</option>
              <option value="access">Access Mode</option>
              <option value="flat">Flat</option>
            </select>
          </label>
        </div>

        <div className="explorer-pills" role="tablist" aria-label="Quick container filters">
          <button
            type="button"
            className={`explorer-pill ${quickFilter === 'all' ? 'active' : ''}`}
            onClick={() => setQuickFilter('all')}
          >
            All
          </button>
          <button
            type="button"
            className={`explorer-pill ${quickFilter === 'active' ? 'active' : ''}`}
            onClick={() => setQuickFilter('active')}
          >
            Active
          </button>
          <button
            type="button"
            className={`explorer-pill ${quickFilter === 'write' ? 'active' : ''}`}
            onClick={() => setQuickFilter('write')}
          >
            Write Workers
          </button>
          <button
            type="button"
            className={`explorer-pill ${quickFilter === 'readonly' ? 'active' : ''}`}
            onClick={() => setQuickFilter('readonly')}
          >
            Read-Only Auditors
          </button>
          {providerPills.map(prov => {
            const filterKey: QuickFilter = `provider:${prov}`;
            return (
              <button
                key={prov}
                type="button"
                className={`explorer-pill ${quickFilter === filterKey ? 'active' : ''}`}
                onClick={() => setQuickFilter(filterKey)}
              >
                {prov}
              </button>
            );
          })}
        </div>
      </div>

      {/* Grouped Dense Rows */}
      {groups.length === 0 ? (
        <div className="panel empty-line">No containers match the current filters.</div>
      ) : (
        <div className="explorer-groups">
          {groups.map(group => {
            const isCollapsed = Boolean(collapsedGroups[group.key]);
            const activeCount = group.items.filter(item => item.active).length;
            const allActive = activeCount === group.items.length && group.items.length > 0;
            const isBulkBusy = bulkBusyGroup === group.key;

            return (
              <div className="panel explorer-group" key={group.key}>
                <div className="explorer-group-header">
                  <button
                    type="button"
                    className="explorer-group-toggle"
                    onClick={() => toggleGroupCollapse(group.key)}
                    aria-expanded={!isCollapsed}
                  >
                    {isCollapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                    <span className="explorer-group-title">{group.label}</span>
                    <span className="explorer-group-count">
                      {activeCount} / {group.items.length} active
                    </span>
                  </button>

                  <button
                    type="button"
                    className="secondary-button compact-btn"
                    disabled={isBulkBusy || group.items.length === 0}
                    onClick={() =>
                      void handleBulkToggleGroup(group.key, group.items, !allActive)
                    }
                  >
                    {isBulkBusy
                      ? 'Updating…'
                      : allActive
                        ? 'Mute Group'
                        : 'Enable All'}
                  </button>
                </div>

                {!isCollapsed && (
                  <div className="explorer-table-wrap">
                    <table className="explorer-table">
                      <thead>
                        <tr>
                          <th>Active</th>
                          <th>Container &amp; Role</th>
                          <th>Access</th>
                          <th>Model</th>
                          <th>Skills</th>
                          <th className="explorer-actions-col">Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {group.items.map(agent => {
                          const readOnly = isReadOnlyContainer(agent);
                          const skills = getSkillsList(agent);
                          const visibleSkills = skills.slice(0, 3);
                          const overflowCount = Math.max(0, skills.length - visibleSkills.length);
                          const isBusy = Boolean(busyIds[agent.container_id]);

                          return (
                            <tr
                              key={agent.container_id}
                              className={`explorer-row ${
                                selectedId === agent.container_id ? 'selected' : ''
                              }`}
                              onClick={() => setSelectedId(agent.container_id)}
                            >
                              <td onClick={e => e.stopPropagation()}>
                                <button
                                  type="button"
                                  role="switch"
                                  aria-checked={agent.active}
                                  aria-label={`Toggle ${agent.container_id} active`}
                                  disabled={isBusy}
                                  className={`explorer-switch ${agent.active ? 'on' : 'off'}`}
                                  onClick={() => void handleToggleRow(agent)}
                                >
                                  <span className="explorer-switch-thumb" />
                                </button>
                              </td>
                              <td>
                                <div className="explorer-id">{agent.container_id}</div>
                                <div className="explorer-role">{agent.role}</div>
                              </td>
                              <td>
                                <span
                                  className={`access-badge ${readOnly ? 'readonly' : 'write'}`}
                                >
                                  {readOnly ? <Lock size={11} /> : <Pencil size={11} />}
                                  {readOnly ? 'Read-Only' : 'Write'}
                                </span>
                              </td>
                              <td>
                                <code className="explorer-model">{agent.model || '—'}</code>
                              </td>
                              <td>
                                <div className="explorer-skills">
                                  {visibleSkills.map(skill => (
                                    <span className="explorer-skill-chip" key={skill}>
                                      {skill}
                                    </span>
                                  ))}
                                  {overflowCount > 0 && (
                                    <span className="explorer-skill-overflow">
                                      +{overflowCount}
                                    </span>
                                  )}
                                  {skills.length === 0 && (
                                    <span className="subtle">—</span>
                                  )}
                                </div>
                              </td>
                              <td
                                className="explorer-actions-col"
                                onClick={e => e.stopPropagation()}
                              >
                                <button
                                  type="button"
                                  className="secondary-button compact-btn"
                                  onClick={() => setSelectedId(agent.container_id)}
                                >
                                  <Eye size={12} />
                                  Inspect
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Slide-Over Detail Drawer */}
      {selectedAgent && (
        <div
          className="drawer-backdrop"
          onClick={() => setSelectedId(null)}
          role="presentation"
        >
          <aside
            className="detail-drawer"
            aria-label={`Container details for ${selectedAgent.container_id}`}
            onClick={e => e.stopPropagation()}
          >
            <div className="drawer-header">
              <div className="drawer-header-main">
                <div className="drawer-title-row">
                  <h3>{selectedAgent.container_id}</h3>
                  <span
                    className={`access-badge ${
                      isReadOnlyContainer(selectedAgent) ? 'readonly' : 'write'
                    }`}
                  >
                    {isReadOnlyContainer(selectedAgent) ? (
                      <Lock size={11} />
                    ) : (
                      <Pencil size={11} />
                    )}
                    {isReadOnlyContainer(selectedAgent) ? 'Read-Only' : 'Write'}
                  </span>
                </div>
                <div className="drawer-subtitle">
                  <span>{selectedAgent.provider}</span>
                  <span>·</span>
                  <span>{selectedAgent.role}</span>
                </div>
              </div>

              <div className="drawer-header-actions">
                <button
                  type="button"
                  role="switch"
                  aria-checked={selectedAgent.active}
                  aria-label={`Toggle ${selectedAgent.container_id} active`}
                  disabled={Boolean(busyIds[selectedAgent.container_id])}
                  className={`explorer-switch ${selectedAgent.active ? 'on' : 'off'}`}
                  onClick={() => void handleToggleRow(selectedAgent)}
                >
                  <span className="explorer-switch-thumb" />
                </button>
                <button
                  type="button"
                  className="icon-button"
                  onClick={() => setSelectedId(null)}
                  aria-label="Close drawer"
                >
                  <X size={18} />
                </button>
              </div>
            </div>

            <div className="drawer-body">
              <div className="drawer-section">
                <label className="drawer-label" htmlFor="drawer-model-select">
                  Model
                </label>
                <div className="drawer-model-row">
                  <select
                    id="drawer-model-select"
                    value={drawerModel}
                    onChange={e => {
                      setDrawerModel(e.target.value);
                      setDrawerFeedback(null);
                    }}
                  >
                    <option value="" disabled>Select a model…</option>
                    {selectedProviderModels.map(m => (
                      <option key={m.model_id} value={m.model_id}>
                        {m.display_name ? `${m.display_name} (${m.model_id})` : m.model_id}
                      </option>
                    ))}
                    <option value="__custom__">Custom model ID…</option>
                  </select>
                  <button
                    type="button"
                    className="primary-button compact-btn"
                    disabled={drawerSaveBusy || !canSaveDrawerModel}
                    onClick={() => void handleSaveDrawerModel()}
                  >
                    {drawerSaveBusy ? 'Saving…' : 'Save'}
                  </button>
                </div>
                {drawerModel === '__custom__' && (
                  <input
                    type="text"
                    className="drawer-custom-model"
                    value={drawerCustomModel}
                    onChange={e => {
                      setDrawerCustomModel(e.target.value);
                      setDrawerFeedback(null);
                    }}
                    placeholder="Enter custom model ID…"
                    aria-label="Custom model ID"
                  />
                )}
                {drawerFeedback && (
                  <div
                    className={`drawer-feedback ${
                      drawerFeedback.type === 'saved' ? 'saved' : 'error'
                    }`}
                  >
                    {drawerFeedback.message}
                  </div>
                )}
              </div>

              <div className="drawer-section">
                <div className="drawer-label">Allowed Tools</div>
                <div className="drawer-badges">
                  {getAllowedTools(selectedAgent).length > 0 ? (
                    getAllowedTools(selectedAgent).map(tool => (
                      <span className="inspector-tool-chip" key={tool}>
                        {tool}
                      </span>
                    ))
                  ) : (
                    <span className="subtle">None specified (read-only)</span>
                  )}
                </div>
              </div>

              <div className="drawer-section">
                <div className="drawer-label">Allowed Write Paths</div>
                {getWritePaths(selectedAgent).length > 0 ? (
                  <div className="drawer-badges">
                    {getWritePaths(selectedAgent).map(path => (
                      <code className="inspector-tool-chip" key={path}>
                        {path}
                      </code>
                    ))}
                  </div>
                ) : (
                  <div className="subtle">
                    {isReadOnlyContainer(selectedAgent)
                      ? 'Read-only container (no write paths)'
                      : 'Unrestricted workspace write (no path allowlist configured)'}
                  </div>
                )}
              </div>

              <div className="drawer-section">
                <div className="drawer-label">All Skills</div>
                <div className="drawer-badges">
                  {getSkillsList(selectedAgent).length > 0 ? (
                    getSkillsList(selectedAgent).map(skill => (
                      <span className="inspector-skill-pill" key={skill}>
                        {skill}
                      </span>
                    ))
                  ) : (
                    <span className="subtle">No skills configured</span>
                  )}
                </div>
              </div>

              <div className="drawer-section">
                <div className="drawer-label">System Prompt</div>
                <pre className="drawer-prompt">
                  {selectedAgent.system_prompt?.trim() || 'No system prompt configured.'}
                </pre>
              </div>
            </div>
          </aside>
        </div>
      )}
    </section>
  );
}
