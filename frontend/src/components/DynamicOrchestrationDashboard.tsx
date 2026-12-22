import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Cpu,
  Database,
  Gauge,
  LoaderCircle,
  RefreshCw,
  Search,
  Shield,
  Sliders,
  Sparkles,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import type { FallbackAlert,
  AssignmentDecision,
  AuthoritativeLease,
  DataConfidence,
  DynamicProviderDescriptor,
  FailoverEvent,
  GovernanceAuditEvent,
  ModelCapabilityProfile,
  PerformanceSummary,
  ProjectProviderPolicy,
  ResourceOverview,
  RolePolicy,
  SchedulingStrategy,
} from '../types';

type SubTab = 'providers' | 'capabilities' | 'resources' | 'assignments' | 'analytics' | 'failovers';

const STRATEGIES: SchedulingStrategy[] = [
  'subscription_first',
  'local_first',
  'quality_first',
  'balanced',
  'cost_minimization',
  'latency_first',
];

function formatCountdown(resetAt?: string | null, nowMs?: number): string {
  if (!resetAt) return 'No reset window';
  const target = new Date(resetAt).getTime();
  if (Number.isNaN(target)) return 'Unknown';
  const diff = Math.max(0, Math.floor((target - (nowMs ?? Date.now())) / 1000));
  if (diff === 0) return 'Resetting now';
  const h = Math.floor(diff / 3600);
  const m = Math.floor((diff % 3600) / 60);
  const s = diff % 60;
  return `${h}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`;
}

function confidenceBadgeClass(confidence: DataConfidence | string): string {
  switch (confidence) {
    case 'verified':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30';
    case 'estimated':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/30';
    default:
      return 'bg-zinc-500/15 text-zinc-400 border-zinc-500/30';
  }
}

function authBadgeClass(status: string): string {
  switch (status) {
    case 'authenticated':
    case 'not_required':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30';
    case 'expired':
    case 'unauthenticated':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/30';
    default:
      return 'bg-zinc-500/15 text-zinc-400 border-zinc-500/30';
  }
}

export default function DynamicOrchestrationDashboard({
  fallbackAlerts = [],
}: {
  fallbackAlerts?: FallbackAlert[];
}) {
  const [subTab, setSubTab] = useState<SubTab>('providers');
  const [loading, setLoading] = useState(true);
  const [discovering, setDiscovering] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [providers, setProviders] = useState<DynamicProviderDescriptor[]>([]);
  const [lastDiscoveredAt, setLastDiscoveredAt] = useState<string | null>(null);
  const [dimensions, setDimensions] = useState<string[]>([]);
  const [profiles, setProfiles] = useState<ModelCapabilityProfile[]>([]);
  const [resources, setResources] = useState<ResourceOverview | null>(null);
  const [decisions, setDecisions] = useState<AssignmentDecision[]>([]);
  const [activeLeases, setActiveLeases] = useState<AuthoritativeLease[]>([]);
  const [rolePolicies, setRolePolicies] = useState<RolePolicy[]>([]);
  const [projectPolicy, setProjectPolicy] = useState<ProjectProviderPolicy | null>(null);
  const [summaries, setSummaries] = useState<PerformanceSummary[]>([]);
  const [failovers, setFailovers] = useState<FailoverEvent[]>([]);
  const [auditEvents, setAuditEvents] = useState<GovernanceAuditEvent[]>([]);

  // Filters & interactive state
  const [capSearch, setCapSearch] = useState('');
  const [capProviderFilter, setCapProviderFilter] = useState('all');
  const [capSourceFilter, setCapSourceFilter] = useState('all');
  const [expandedDecisionId, setExpandedDecisionId] = useState<string | null>(null);

  // Spending limit form
  const [limitDaily, setLimitDaily] = useState('25');
  const [limitMonthly, setLimitMonthly] = useState('250');
  const [limitHardStop, setLimitHardStop] = useState(true);
  const [savingLimit, setSavingLimit] = useState(false);

  // Manual reassignment form
  const [reassignTaskId, setReassignTaskId] = useState('');
  const [reassignRunId, setReassignRunId] = useState('');
  const [reassignRole, setReassignRole] = useState('developer');
  const [reassignResponsibility, setReassignResponsibility] = useState('');
  const [reassignProvider, setReassignProvider] = useState('');
  const [reassignModel, setReassignModel] = useState('');
  const [reassigning, setReassigning] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    const results = await Promise.allSettled([
      api.dynamic.providers(),
      api.dynamic.capabilities(),
      api.dynamic.resources('default'),
      api.dynamic.assignments('default', 50),
      api.dynamic.policies('default'),
      api.dynamic.analytics(),
      api.dynamic.failovers(undefined, undefined, 50),
      api.dynamic.audit('default', 50),
    ]);

    if (results[0].status === 'fulfilled') {
      setProviders(results[0].value.providers ?? []);
      setLastDiscoveredAt(results[0].value.last_discovered_at ?? null);
    }
    if (results[1].status === 'fulfilled') {
      setDimensions(results[1].value.dimensions ?? []);
      setProfiles(results[1].value.profiles ?? []);
    }
    if (results[2].status === 'fulfilled') {
      const resVal = results[2].value as typeof resources & {
        spending_limits?: { max_usd_daily?: number; max_usd_monthly?: number; hard_stop?: boolean };
      };
      setResources(resVal);
      if (resVal?.spending_limits) {
        if (resVal.spending_limits.max_usd_daily !== undefined) {
          setLimitDaily(String(resVal.spending_limits.max_usd_daily));
        }
        if (resVal.spending_limits.max_usd_monthly !== undefined) {
          setLimitMonthly(String(resVal.spending_limits.max_usd_monthly));
        }
        if (resVal.spending_limits.hard_stop !== undefined) {
          setLimitHardStop(Boolean(resVal.spending_limits.hard_stop));
        }
      }
    }
    if (results[3].status === 'fulfilled') {
      setDecisions(results[3].value.decisions ?? []);
      setActiveLeases(results[3].value.active_leases ?? []);
    }
    if (results[4].status === 'fulfilled') {
      setRolePolicies(results[4].value.role_policies ?? []);
      setProjectPolicy(results[4].value.project_policy ?? null);
    }
    if (results[5].status === 'fulfilled') {
      setSummaries(results[5].value.summaries ?? []);
    }
    if (results[6].status === 'fulfilled') {
      setFailovers(results[6].value.events ?? []);
    }
    if (results[7].status === 'fulfilled') {
      setAuditEvents(results[7].value.events ?? []);
    }

    const allFailed = results.every(r => r.status === 'rejected');
    if (allFailed) {
      setError('Unable to load dynamic orchestration endpoints. Ensure the backend is running.');
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // 1-second live countdown timer for reset windows
  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const handleDiscover = async () => {
    setDiscovering(true);
    setError('');
    setNotice('');
    try {
      const res = await api.dynamic.discoverProviders();
      setProviders(res.providers ?? []);
      setNotice(`Discovered ${res.discovered_count} providers.`);
      void loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Provider discovery failed.');
    } finally {
      setDiscovering(false);
    }
  };

  const handleRoleListPreferenceChange = async (
    role: string,
    preference: 'preferred_providers' | 'preferred_models' | 'preferred_model_developers',
    value: string,
  ) => {
    setError('');
    setNotice('');
    try {
      const values = value
        .split(',')
        .map(item => item.trim())
        .filter(Boolean);
      const res = await api.dynamic.updateRolePolicy(role, { [preference]: values });
      setRolePolicies(prev => prev.map(policy => (policy.role === role ? res.policy : policy)));
      setNotice(`Updated ${role} ${preference.replaceAll('_', ' ')}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update role preferences.');
    }
  };

  const handleSaveSpendingLimit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingLimit(true);
    setError('');
    setNotice('');
    try {
      await api.dynamic.updateSpendingLimit({
        scope_type: 'project',
        scope_id: 'default',
        max_usd_daily: Number(limitDaily) || 0,
        max_usd_monthly: Number(limitMonthly) || 0,
        hard_stop: limitHardStop,
      });
      setNotice('Spending limits updated.');
      void loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update spending limits.');
    } finally {
      setSavingLimit(false);
    }
  };

  const handleStrategyChange = async (role: string, strategy: SchedulingStrategy) => {
    setError('');
    setNotice('');
    try {
      const res = await api.dynamic.updateRolePolicy(role, { scheduling_strategy: strategy });
      setRolePolicies(prev => prev.map(p => (p.role === role ? res.policy : p)));
      setNotice(`Updated ${role} strategy to ${strategy}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update role strategy.');
    }
  };

  const handleTogglePaidOptIn = async () => {
    setError('');
    setNotice('');
    try {
      const projectId = projectPolicy?.project_id ?? 'default';
      const nextVal = !(projectPolicy?.paid_consumption_authorized ?? false);
      const res = await api.dynamic.updateProjectPolicy(projectId, {
        paid_consumption_authorized: nextVal,
        paid_authorized_by: nextVal ? 'dashboard-operator' : null,
        paid_reason: nextVal ? 'Explicit UI opt-in' : null,
      });
      setProjectPolicy(res.policy);
      setNotice(`Paid API consumption ${nextVal ? 'authorized' : 'revoked'}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update project policy.');
    }
  };

  const handleManualReassign = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!reassignTaskId.trim() || !reassignRunId.trim()) {
      setError('Task ID and Run ID are required for manual reassignment.');
      return;
    }
    setReassigning(true);
    setError('');
    setNotice('');
    try {
      const res = await api.dynamic.reassign({
        project_id: 'default',
        run_id: reassignRunId.trim(),
        task_id: reassignTaskId.trim(),
        role: reassignRole,
        responsibility: reassignResponsibility.trim(),
        target_provider_id: reassignProvider || undefined,
        target_model_id: reassignModel || undefined,
        reason: 'manual_override',
      });
      setDecisions(prev => [res.decision, ...prev]);
      if (res.failover) setFailovers(prev => [res.failover!, ...prev]);
      setNotice(`Reassigned ${reassignTaskId} to ${res.decision.selected_provider}/${res.decision.selected_model}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Manual reassignment failed.');
    } finally {
      setReassigning(false);
    }
  };

  const filteredProfiles = useMemo(() => {
    return profiles.filter(p => {
      if (capProviderFilter !== 'all' && p.provider_id !== capProviderFilter) return false;
      if (capSourceFilter !== 'all' && p.source !== capSourceFilter) return false;
      if (capSearch.trim()) {
        const q = capSearch.toLowerCase();
        return (
          p.model_id.toLowerCase().includes(q) ||
          p.provider_id.toLowerCase().includes(q) ||
          p.profile_key.toLowerCase().includes(q)
        );
      }
      return true;
    });
  }, [profiles, capProviderFilter, capSourceFilter, capSearch]);

  const uniqueProviders = useMemo(() => [...new Set(profiles.map(p => p.provider_id))], [profiles]);
  const uniqueSources = useMemo(() => [...new Set(profiles.map(p => p.source))], [profiles]);

  const tabs: { id: SubTab; label: string; icon: typeof Cpu }[] = [
    { id: 'providers', label: 'Providers', icon: Cpu },
    { id: 'capabilities', label: 'Capability Matrix', icon: Sparkles },
    { id: 'resources', label: 'Resources & Limits', icon: Gauge },
    { id: 'assignments', label: 'Assignments & Policies', icon: Sliders },
    { id: 'analytics', label: 'Performance', icon: Activity },
    { id: 'failovers', label: 'Failovers & Audit', icon: AlertTriangle },
  ];

  return (
    <div className="flex flex-col gap-4 p-4 text-zinc-100">
      {fallbackAlerts.length > 0 && (
        <div
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-200"
          role="status"
        >
          <div className="font-semibold text-amber-300">
            Fallback / Degraded Mode Active ({fallbackAlerts[0].fallback_mode})
          </div>
          <div className="mt-0.5 text-xs text-amber-200/90">
            {fallbackAlerts[0].previous_provider ? `${fallbackAlerts[0].previous_provider} -> ` : ''}
            {fallbackAlerts[0].provider ?? 'fallback'}: {fallbackAlerts[0].reason}
          </div>
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-800 pb-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-zinc-100">
            Dynamic Orchestration & Resource Management
          </h2>
          <p className="text-xs text-zinc-400">
            Live provider discovery, 19-dimension capability matrix, allowance pools, assignment decisions, and failover governance.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadAll()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-md border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
          <button
            type="button"
            onClick={() => void handleDiscover()}
            disabled={discovering}
            className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {discovering ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Zap className="h-3.5 w-3.5" />}
            Discover Providers
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-300">
          {notice}
        </div>
      )}

      <div className="flex flex-wrap gap-1.5 border-b border-zinc-800 pb-2">
        {tabs.map(t => {
          const Icon = t.icon;
          const active = subTab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setSubTab(t.id)}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition ${
                active
                  ? 'bg-zinc-800 text-white border border-zinc-700'
                  : 'text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200 border border-transparent'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {t.label}
            </button>
          );
        })}
      </div>

      {/* 1. Providers */}
      {subTab === 'providers' && (
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between text-xs text-zinc-400">
            <span>{providers.length} registered providers</span>
            <span>Last discovered: {lastDiscoveredAt ? new Date(lastDiscoveredAt).toLocaleString() : 'Never'}</span>
          </div>
          {providers.length === 0 ? (
            <div className="rounded-lg border border-zinc-800 bg-zinc-900/50 p-6 text-center text-xs text-zinc-400">
              No dynamic providers discovered yet. Click &ldquo;Discover Providers&rdquo; to scan local CLIs, endpoints, and configured APIs.
            </div>
          ) : (
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {providers.map(provider => {
                const pool = resources?.pools.find(p => p.provider_id === provider.provider_id);
                return (
                  <div
                    key={provider.provider_id}
                    className="flex flex-col gap-2.5 rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-sm text-zinc-100">{provider.display_name}</span>
                          <span className="rounded border border-zinc-700 bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-300">
                            {provider.category}
                          </span>
                        </div>
                        <div className="text-[11px] text-zinc-400">{provider.provider_id} · {provider.cost_tier}</div>
                      </div>
                      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${authBadgeClass(provider.auth_status)}`}>
                        {provider.auth_status}
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      <span className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 ${
                        provider.healthy
                          ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                          : 'border-rose-500/30 bg-rose-500/10 text-rose-300'
                      }`}>
                        {provider.healthy ? <CheckCircle2 className="h-3 w-3" /> : <AlertTriangle className="h-3 w-3" />}
                        {provider.healthy ? 'Healthy' : 'Unhealthy'}
                      </span>
                      {pool && (
                        <>
                          <span className={`rounded border px-1.5 py-0.5 ${confidenceBadgeClass(pool.confidence)}`}>
                            {pool.confidence}
                          </span>
                          <span className="rounded border border-zinc-700 bg-zinc-800/80 px-1.5 py-0.5 text-zinc-300">
                            Pool: {pool.account_id} ({pool.window_type})
                          </span>
                        </>
                      )}
                    </div>

                    {pool && provider.healthy && pool.confidence !== 'unknown' && (
                      <div className="flex items-center justify-between rounded bg-zinc-950/60 px-2.5 py-1.5 text-[11px] text-zinc-300">
                        <span className="inline-flex items-center gap-1 text-zinc-400">
                          <Clock className="h-3 w-3" />
                          Reset:
                        </span>
                        <span className="font-mono text-amber-300">{formatCountdown(pool.reset_at, nowMs)}</span>
                      </div>
                    )}

                    {(() => {
                      const availableModels = provider.healthy
                        ? provider.models.filter(m => m.available !== false)
                        : [];
                      return (
                        <div className="text-[11px] text-zinc-400">
                          {availableModels.length} models available
                          {availableModels.length > 0 && (
                            <div className="mt-1 flex flex-wrap gap-1">
                              {availableModels.slice(0, 4).map(m => (
                                <span key={m.model_id} className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-300">
                                  {m.display_name || m.model_id}
                                </span>
                              ))}
                              {availableModels.length > 4 && (
                                <span className="text-[10px] text-zinc-500">+{availableModels.length - 4} more</span>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })()}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* 2. Capability Matrix */}
      {subTab === 'capabilities' && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative flex-1 min-w-[200px]">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-zinc-500" />
              <input
                type="text"
                value={capSearch}
                onChange={e => setCapSearch(e.target.value)}
                placeholder="Search model or profile key..."
                className="w-full rounded-md border border-zinc-700 bg-zinc-900 py-1.5 pl-8 pr-3 text-xs text-zinc-100 placeholder:text-zinc-500"
              />
            </div>
            <select
              value={capProviderFilter}
              onChange={e => setCapProviderFilter(e.target.value)}
              className="rounded-md border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
            >
              <option value="all">All Providers</option>
              {uniqueProviders.map(p => (
                <option key={p} value={p}>{p}</option>
              ))}
            </select>
            <select
              value={capSourceFilter}
              onChange={e => setCapSourceFilter(e.target.value)}
              className="rounded-md border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
            >
              <option value="all">All Sources</option>
              {uniqueSources.map(s => (
                <option key={s} value={s}>{s}</option>
              ))}
            </select>
          </div>

          <div className="overflow-x-auto rounded-lg border border-zinc-800 bg-zinc-900/50">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-zinc-800 bg-zinc-900 text-zinc-400">
                  <th className="sticky left-0 bg-zinc-900 px-3 py-2 font-medium">Model</th>
                  <th className="px-2 py-2 font-medium">Source</th>
                  <th className="px-2 py-2 font-medium">Confidence</th>
                  {dimensions.map(dim => (
                    <th key={dim} className="px-2 py-2 font-medium whitespace-nowrap" title={dim}>
                      {dim.replace(/_/g, ' ').slice(0, 12)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filteredProfiles.length === 0 ? (
                  <tr>
                    <td colSpan={3 + dimensions.length} className="px-3 py-6 text-center text-zinc-500">
                      No capability profiles match the current filters.
                    </td>
                  </tr>
                ) : (
                  filteredProfiles.map(profile => (
                    <tr key={profile.profile_key} className="border-b border-zinc-800/60 hover:bg-zinc-800/30">
                      <td className="sticky left-0 bg-zinc-950/90 px-3 py-2 font-medium text-zinc-200 whitespace-nowrap">
                        <div>{profile.model_id}</div>
                        <div className="text-[10px] text-zinc-500">{profile.provider_id}</div>
                      </td>
                      <td className="px-2 py-2 text-zinc-400">{profile.source}</td>
                      <td className="px-2 py-2">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] ${confidenceBadgeClass(profile.confidence)}`}>
                          {profile.confidence}
                        </span>
                      </td>
                      {dimensions.map(dim => {
                        const val = profile.capabilities[dim] ?? 0;
                        const pct = Math.round(val * 100);
                        const bg =
                          val >= 0.8
                            ? 'bg-emerald-500/25 text-emerald-200'
                            : val >= 0.5
                            ? 'bg-amber-500/20 text-amber-200'
                            : 'bg-zinc-800 text-zinc-400';
                        return (
                          <td key={dim} className="px-1.5 py-1.5 text-center">
                            <span className={`inline-block w-10 rounded py-0.5 font-mono text-[10px] ${bg}`}>
                              {pct}%
                            </span>
                          </td>
                        );
                      })}
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* 3. Resources & Limits */}
      {subTab === 'resources' && (
        <div className="grid gap-4 lg:grid-cols-3">
          <div className="lg:col-span-2 flex flex-col gap-3">
            {resources?.warnings && resources.warnings.length > 0 && (
              <div className="flex flex-col gap-2">
                {resources.warnings.map(w => (
                  <div
                    key={w.warning_id}
                    className={`flex items-center justify-between rounded-md border px-3 py-2 text-xs ${
                      w.severity === 'critical'
                        ? 'border-rose-500/40 bg-rose-500/10 text-rose-200'
                        : 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                    }`}
                  >
                    <span className="flex items-center gap-2">
                      <AlertTriangle className="h-4 w-4" />
                      <strong>{w.provider_id}:</strong> {w.message}
                    </span>
                    <span className="font-mono">{Math.round(w.remaining_ratio * 100)}% left</span>
                  </div>
                ))}
              </div>
            )}

            <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5">
              <h3 className="mb-3 text-sm font-medium text-zinc-200">Shared Allowance Pools</h3>
              {!resources || resources.pools.length === 0 ? (
                <p className="text-xs text-zinc-500">No allowance pools recorded yet.</p>
              ) : (
                <div className="flex flex-col gap-3">
                  {resources.pools.map(pool => {
                    const total = pool.total_units || 1;
                    const usedPct = Math.min(100, Math.round((pool.used_units / total) * 100));
                    const reservedPct = Math.min(100 - usedPct, Math.round((pool.reserved_units / total) * 100));
                    const forecast = resources.forecasts.find(f => f.pool_id === pool.pool_id);
                    return (
                      <div key={pool.pool_id} className="rounded border border-zinc-800 bg-zinc-950/60 p-2.5 text-xs">
                        <div className="flex items-center justify-between mb-1.5">
                          <span className="font-medium text-zinc-200">
                            {pool.provider_id} ({pool.account_id}) · {pool.window_type}
                          </span>
                          <span className="font-mono text-zinc-400">
                            {pool.confidence === 'unknown'
                              ? `${pool.used_units.toLocaleString()} used · Unknown limit`
                              : `${pool.used_units.toLocaleString()} / ${pool.total_units.toLocaleString()} ${pool.unit_name}`}
                          </span>
                        </div>
                        <div className="h-2 w-full overflow-hidden rounded-full bg-zinc-800 flex">
                          <div className="bg-indigo-500 h-full" style={{ width: `${usedPct}%` }} />
                          <div className="bg-amber-500/80 h-full" style={{ width: `${reservedPct}%` }} title="Critical-role reserve" />
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center justify-between text-[11px] text-zinc-400">
                          <span>Reserved: {pool.reserved_units.toLocaleString()} {pool.unit_name}</span>
                          {forecast && pool.confidence !== 'unknown' && (
                            <span>
                              Burn: {forecast.burn_rate_per_hour.toFixed(1)}/hr
                              {forecast.estimated_hours_remaining !== null && forecast.estimated_hours_remaining !== undefined
                                ? ` · ~${forecast.estimated_hours_remaining.toFixed(1)}h left`
                                : ''}
                            </span>
                          )}
                          <span className="font-mono text-amber-300">
                            {pool.confidence === 'unknown' ? 'Unverified' : formatCountdown(pool.reset_at, nowMs)}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          <form
            onSubmit={e => void handleSaveSpendingLimit(e)}
            className="flex flex-col gap-3 rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5 h-fit"
          >
            <h3 className="text-sm font-medium text-zinc-200">Project Spending Limits</h3>
            <label className="flex flex-col gap-1 text-xs text-zinc-400">
              Max Daily USD
              <input
                type="number"
                min="0"
                step="0.5"
                value={limitDaily}
                onChange={e => setLimitDaily(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-zinc-100"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-zinc-400">
              Max Monthly USD
              <input
                type="number"
                min="0"
                step="1"
                value={limitMonthly}
                onChange={e => setLimitMonthly(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-zinc-100"
              />
            </label>
            <label className="flex items-center gap-2 text-xs text-zinc-300">
              <input
                type="checkbox"
                checked={limitHardStop}
                onChange={e => setLimitHardStop(e.target.checked)}
              />
              Enforce hard stop on limit breach
            </label>
            <button
              type="submit"
              disabled={savingLimit}
              className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {savingLimit ? 'Saving...' : 'Save Spending Limits'}
            </button>
          </form>
        </div>
      )}

      {/* 4. Assignments & Policies */}
      {subTab === 'assignments' && (
        <div className="grid gap-4 lg:grid-cols-3">
          <div className="lg:col-span-2 flex flex-col gap-3">
            <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5">
              <h3 className="mb-2.5 text-sm font-medium text-zinc-200">
                Assignment Decisions ({decisions.length})
              </h3>
              {decisions.length === 0 ? (
                <p className="text-xs text-zinc-500">No assignment decisions recorded yet.</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {decisions.map(d => {
                    const expanded = expandedDecisionId === d.decision_id;
                    return (
                      <div key={d.decision_id} className="rounded border border-zinc-800 bg-zinc-950/60 p-2.5 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <div>
                            <span className="font-medium text-zinc-100">{d.task_id}</span>
                            <span className="mx-1.5 text-zinc-500">·</span>
                            <span className="text-indigo-300">{d.role}</span>
                            <span className="mx-1.5 text-zinc-500">→</span>
                            <span className="font-mono text-emerald-300">
                              {d.selected_provider}/{d.selected_model}
                            </span>
                          </div>
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-zinc-300">Score: {d.total_score.toFixed(2)}</span>
                            <button
                              type="button"
                              onClick={() => setExpandedDecisionId(expanded ? null : d.decision_id)}
                              className="rounded border border-zinc-700 px-2 py-0.5 text-[11px] text-zinc-300 hover:bg-zinc-800"
                            >
                              {expanded ? 'Hide Factors' : 'Decision Factors'}
                            </button>
                          </div>
                          <div className="mt-1.5 grid gap-x-4 gap-y-1 text-[11px] text-zinc-400 sm:grid-cols-2">
                            <span>Responsibility: {d.responsibility}</span>
                            <span>
                              Selection: {d.selection_mode}
                              {d.requested_provider ? ` · requested ${d.requested_provider}` : ''}
                              {d.requested_model ? `/${d.requested_model}` : ''}
                              {d.allow_fallback ? ' · fallback allowed' : ''}
                            </span>
                            <span className="sm:col-span-2">Rationale: {d.assignment_rationale}</span>
                            <span>
                              Model developer: {d.model_developer}
                              {' '}({d.model_developer_confidence}; {d.model_developer_source})
                            </span>
                            <span>
                              Model version: {d.model_version_confidence === 'unknown' ? 'Not reported' : d.model_version}
                              {' '}({d.model_version_confidence})
                            </span>
                            <span>
                              Execution config: {d.execution_config_confidence === 'unknown' ? 'Not reported' : d.execution_config}
                              {' '}({d.execution_config_confidence})
                            </span>
                            <span>
                              Resource pool: {d.resource_pool_id} ({d.resource_pool_confidence})
                            </span>
                          </div>
                        </div>
                        {expanded && (
                          <div className="mt-2.5 flex flex-col gap-1.5 border-t border-zinc-800 pt-2">
                            {d.factor_scores.map(f => (
                              <div key={f.factor} className="grid grid-cols-12 items-center gap-2 text-[11px]">
                                <span className="col-span-3 truncate text-zinc-300">{f.factor}</span>
                                <div className="col-span-4 h-1.5 rounded-full bg-zinc-800 overflow-hidden">
                                  <div
                                    className="h-full bg-indigo-500"
                                    style={{ width: `${Math.min(100, Math.max(0, Math.round(f.raw_score * 100)))}%` }}
                                  />
                                </div>
                                <span className="col-span-2 font-mono text-zinc-400">
                                  {f.weighted_score.toFixed(2)} (w={f.weight})
                                </span>
                                <span className="col-span-3 truncate text-zinc-500" title={f.reason}>
                                  {f.reason}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5">
              <h3 className="mb-2 text-sm font-medium text-zinc-200">
                Active Authoritative Leases ({activeLeases.length})
              </h3>
              {activeLeases.length === 0 ? (
                <p className="text-xs text-zinc-500">No active Orchestrator/PM leases.</p>
              ) : (
                <div className="flex flex-col gap-1.5 text-xs">
                  {activeLeases.map(lease => (
                    <div key={lease.lease_key} className="flex items-center justify-between rounded border border-zinc-800 bg-zinc-950/60 px-2.5 py-1.5">
                      <span className="font-mono text-zinc-200">{lease.lease_key}</span>
                      <span className="text-zinc-400">Owner: {lease.owner_id} (fence #{lease.fence_token})</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="flex flex-col gap-3">
            <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5">
              <div className="flex items-center justify-between mb-2">
                <h3 className="text-sm font-medium text-zinc-200 flex items-center gap-1.5">
                  <Shield className="h-4 w-4 text-indigo-400" />
                  Governance & Strategy
                </h3>
              </div>
              <div className="mb-3 flex items-center justify-between rounded border border-zinc-800 bg-zinc-950/60 p-2.5 text-xs">
                <div>
                  <div className="font-medium text-zinc-200">Paid API Consumption</div>
                  <div className="text-[11px] text-zinc-500">Explicit opt-in required for metered APIs</div>
                </div>
                <button
                  type="button"
                  onClick={() => void handleTogglePaidOptIn()}
                  className={`rounded px-2.5 py-1 text-[11px] font-medium ${
                    projectPolicy?.paid_consumption_authorized
                      ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40'
                      : 'bg-zinc-800 text-zinc-300 border border-zinc-700'
                  }`}
                >
                  {projectPolicy?.paid_consumption_authorized ? 'Authorized' : 'Disabled'}
                </button>
              </div>
              <div className="flex flex-col gap-2">
                {(rolePolicies.length > 0
                  ? rolePolicies
                  : (['orchestrator', 'project_manager', 'worker', 'auditor'] as const).map(role => ({
                      role,
                      scheduling_strategy: 'balanced' as SchedulingStrategy,
                      preferred_providers: [] as string[],
                      preferred_models: [] as string[],
                      preferred_model_developers: [] as string[],
                    }))
                ).map(rp => (
                  <div key={rp.role} className="grid gap-2 text-xs sm:grid-cols-[minmax(90px,1fr)_auto_repeat(3,minmax(120px,1fr))]">
                    <span className="self-center text-zinc-300 truncate">{rp.role}</span>
                    <select
                      value={rp.scheduling_strategy}
                      onChange={e => void handleStrategyChange(rp.role, e.target.value as SchedulingStrategy)}
                      className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
                    >
                      {STRATEGIES.map(s => (
                        <option key={s} value={s}>{s}</option>
                      ))}
                    </select>
                    <input
                      type="text"
                      key={`${rp.role}-providers-${rp.preferred_providers.join(',')}`}
                      aria-label={`Preferred providers for ${rp.role}`}
                      placeholder="Preferred providers"
                      defaultValue={rp.preferred_providers.join(', ')}
                      onBlur={e => void handleRoleListPreferenceChange(rp.role, 'preferred_providers', e.target.value)}
                      className="w-full rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
                    />
                    <input
                      type="text"
                      key={`${rp.role}-models-${rp.preferred_models.join(',')}`}
                      aria-label={`Preferred models for ${rp.role}`}
                      placeholder="Preferred models"
                      defaultValue={rp.preferred_models.join(', ')}
                      onBlur={e => void handleRoleListPreferenceChange(rp.role, 'preferred_models', e.target.value)}
                      className="w-full rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
                    />
                    <input
                      type="text"
                      key={`${rp.role}-developers-${rp.preferred_model_developers.join(',')}`}
                      aria-label={`Preferred model developers for ${rp.role}`}
                      placeholder="Preferred developers"
                      defaultValue={rp.preferred_model_developers.join(', ')}
                      onBlur={e => void handleRoleListPreferenceChange(rp.role, 'preferred_model_developers', e.target.value)}
                      className="w-full rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
                    />
                  </div>
                ))}
              </div>
            </div>

            <form
              onSubmit={e => void handleManualReassign(e)}
              className="flex flex-col gap-2.5 rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5"
            >
              <h3 className="text-sm font-medium text-zinc-200">Manual Reassignment</h3>
              <input
                type="text"
                placeholder="Task ID"
                value={reassignTaskId}
                onChange={e => setReassignTaskId(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <input
                type="text"
                placeholder="Run ID"
                value={reassignRunId}
                onChange={e => setReassignRunId(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <input
                type="text"
                placeholder="Role (e.g. developer)"
                value={reassignRole}
                onChange={e => setReassignRole(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <input
                type="text"
                placeholder="Responsibility (optional)"
                value={reassignResponsibility}
                onChange={e => setReassignResponsibility(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <input
                type="text"
                placeholder="Target Provider (optional)"
                value={reassignProvider}
                onChange={e => setReassignProvider(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <input
                type="text"
                placeholder="Target Model (optional)"
                value={reassignModel}
                onChange={e => setReassignModel(e.target.value)}
                className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <button
                type="submit"
                disabled={reassigning}
                className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                {reassigning ? 'Reassigning...' : 'Reassign Task'}
              </button>
            </form>
          </div>
        </div>
      )}

      {/* 5. Historical Performance */}
      {subTab === 'analytics' && (
        <div className="overflow-x-auto rounded-lg border border-zinc-800 bg-zinc-900/50">
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-zinc-800 bg-zinc-900 text-zinc-400">
                <th className="px-3 py-2 font-medium">Profile</th>
                <th className="px-3 py-2 font-medium">Role</th>
                <th className="px-3 py-2 font-medium">Runs</th>
                <th className="px-3 py-2 font-medium">Acceptance Rate</th>
                <th className="px-3 py-2 font-medium">Avg Latency</th>
                <th className="px-3 py-2 font-medium">Validated Score</th>
                <th className="px-3 py-2 font-medium">Total Cost</th>
              </tr>
            </thead>
            <tbody>
              {summaries.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-3 py-6 text-center text-zinc-500">
                    No historical performance outcomes recorded yet.
                  </td>
                </tr>
              ) : (
                summaries.map(s => (
                  <tr key={`${s.profile_key}-${s.role}`} className="border-b border-zinc-800/60 hover:bg-zinc-800/30">
                    <td className="px-3 py-2 font-mono text-zinc-200">{s.profile_key}</td>
                    <td className="px-3 py-2 text-zinc-300">{s.role}</td>
                    <td className="px-3 py-2 font-mono text-zinc-300">{s.total_runs}</td>
                    <td className="px-3 py-2 font-mono text-emerald-300">{(s.success_rate * 100).toFixed(1)}%</td>
                    <td className="px-3 py-2 font-mono text-zinc-300">{Math.round(s.avg_latency_ms)} ms</td>
                    <td className="px-3 py-2 font-mono text-indigo-300">
                      {s.avg_quality_score !== null && s.avg_quality_score !== undefined
                        ? s.avg_quality_score.toFixed(2)
                        : '—'}
                    </td>
                    <td className="px-3 py-2 font-mono text-zinc-300">${s.total_cost_usd.toFixed(4)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {/* 6. Failovers & Audit */}
      {subTab === 'failovers' && (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5">
            <h3 className="mb-2.5 text-sm font-medium text-zinc-200">Failover Event Timeline ({failovers.length})</h3>
            {failovers.length === 0 ? (
              <p className="text-xs text-zinc-500">No failover events recorded.</p>
            ) : (
              <div className="flex flex-col gap-2">
                {failovers.map(ev => (
                  <div key={ev.event_id} className="rounded border border-zinc-800 bg-zinc-950/60 p-2.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="rounded border border-amber-500/30 bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                        {ev.reason}
                      </span>
                      <span className="text-[11px] text-zinc-500">{new Date(ev.occurred_at).toLocaleString()}</span>
                    </div>
                    <div className="mt-1.5 flex items-center gap-1.5 font-mono text-[11px] text-zinc-200">
                      <span>{ev.from_provider}/{ev.from_model}</span>
                      <ArrowRight className="h-3 w-3 text-zinc-500" />
                      <span className="text-emerald-300">
                        {ev.to_provider ? `${ev.to_provider}/${ev.to_model}` : 'Unassigned'}
                      </span>
                    </div>
                    {ev.error_detail && (
                      <div className="mt-1 text-[11px] text-zinc-400">{ev.error_detail}</div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3.5">
            <h3 className="mb-2.5 text-sm font-medium text-zinc-200 flex items-center gap-1.5">
              <Database className="h-4 w-4 text-zinc-400" />
              Governance Audit Log ({auditEvents.length})
            </h3>
            {auditEvents.length === 0 ? (
              <p className="text-xs text-zinc-500">No governance audit events recorded.</p>
            ) : (
              <div className="flex flex-col gap-2">
                {auditEvents.map(ae => (
                  <div key={ae.event_id} className="rounded border border-zinc-800 bg-zinc-950/60 p-2.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-medium text-zinc-200">{ae.action}</span>
                      <span className={`rounded px-1.5 py-0.5 text-[10px] ${
                        ae.allowed ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-300'
                      }`}>
                        {ae.allowed ? 'Allowed' : 'Denied'}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-zinc-400">
                      Actor: {ae.actor} {ae.provider_id ? `· Provider: ${ae.provider_id}` : ''}
                    </div>
                    {ae.reason && <div className="mt-0.5 text-[11px] text-zinc-500">{ae.reason}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
