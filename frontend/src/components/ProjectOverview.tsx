import { useCallback, useEffect, useState } from 'react';
import {
  ArrowRight,
  CheckCircle2,
  GitBranch,
  Inbox,
  Layers,
  LoaderCircle,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react';
import { api } from '../api';
import type {
  DynamicProviderDescriptor,
  ProjectOverviewSummary,
  ProjectProviderPolicy,
} from '../types';

export type ProjectSubTab =
  | 'overview'
  | 'discovery'
  | 'knowledge'
  | 'plan'
  | 'backlog'
  | 'sprints'
  | 'decisions'
  | 'change_requests'
  | 'activity';

export default function ProjectOverview({
  projectId,
  onNavigateTab,
}: {
  projectId: string;
  onNavigateTab: (tab: ProjectSubTab) => void;
}) {
  const [overview, setOverview] = useState<ProjectOverviewSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [providers, setProviders] = useState<DynamicProviderDescriptor[]>([]);
  const [trustedProviderIds, setTrustedProviderIds] = useState<string[]>([]);
  const [executionTrustConfirmed, setExecutionTrustConfirmed] = useState(false);
  const [selectionMode, setSelectionMode] = useState<'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL'>('AUTOMATIC');
  const [preferredProvider, setPreferredProvider] = useState('');
  const [preferredModel, setPreferredModel] = useState('');
  const [allowFallback, setAllowFallback] = useState(false);
  const [providerPolicyLoading, setProviderPolicyLoading] = useState(false);
  const [providerPolicySaving, setProviderPolicySaving] = useState(false);
  const [providerDiscoveryBusy, setProviderDiscoveryBusy] = useState(false);
  const [providerPolicyError, setProviderPolicyError] = useState('');
  const [providerPolicyNotice, setProviderPolicyNotice] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await api.projects.getOverview(projectId);
      setOverview(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load project overview.');
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  const loadProviderTrust = useCallback(async () => {
    if (overview?.project.deployment_profile !== 'PERSONAL_LOCAL') return;
    setProviderPolicyLoading(true);
    setProviderPolicyError('');
    try {
      const [providerResult, policyResult] = await Promise.all([
        api.dynamic.providers(),
        api.dynamic.policies(projectId),
      ]);
      const policy: ProjectProviderPolicy | null = policyResult.project_policy;
      setProviders(providerResult.providers ?? []);
      setTrustedProviderIds(policy?.allowed_providers ?? []);
      setExecutionTrustConfirmed(Boolean(policy?.execution_trust_confirmed));
      setSelectionMode(policy?.selection_mode ?? 'AUTOMATIC');
      setPreferredProvider(policy?.preferred_provider ?? '');
      setPreferredModel(policy?.preferred_model ?? '');
      setAllowFallback(Boolean(policy?.allow_fallback));
    } catch (err) {
      setProviderPolicyError(
        err instanceof Error ? err.message : 'Failed to load provider trust settings.',
      );
    } finally {
      setProviderPolicyLoading(false);
    }
  }, [overview?.project.deployment_profile, projectId]);

  useEffect(() => {
    void loadProviderTrust();
  }, [loadProviderTrust]);

  const discoverProviders = async () => {
    setProviderDiscoveryBusy(true);
    setProviderPolicyError('');
    setProviderPolicyNotice('');
    try {
      const result = await api.dynamic.discoverProviders();
      setProviders(result.providers ?? []);
      setProviderPolicyNotice(`Discovered ${result.discovered_count} provider(s). Review trust before enabling execution.`);
    } catch (err) {
      setProviderPolicyError(
        err instanceof Error ? err.message : 'Failed to discover providers.',
      );
    } finally {
      setProviderDiscoveryBusy(false);
    }
  };

  const saveProviderTrust = async () => {
    setProviderPolicySaving(true);
    setProviderPolicyError('');
    setProviderPolicyNotice('');
    try {
      await api.dynamic.updateProjectPolicy(projectId, {
        allowed_providers: trustedProviderIds,
        execution_trust_confirmed: executionTrustConfirmed,
        selection_mode: selectionMode,
        preferred_provider: preferredProvider || null,
        preferred_model: preferredModel || null,
        allow_fallback: allowFallback,
      });
      setProviderPolicyNotice('Provider trust settings saved.');
      await loadProviderTrust();
    } catch (err) {
      setProviderPolicyError(
        err instanceof Error ? err.message : 'Failed to save provider trust settings.',
      );
    } finally {
      setProviderPolicySaving(false);
    }
  };

  if (loading) {
    return (
      <div className="panel" style={{ padding: 24, display: 'flex', alignItems: 'center', gap: 10, color: '#9c9eab' }}>
        <LoaderCircle size={16} className="spin" /> Loading project overview...
      </div>
    );
  }

  if (error || !overview) {
    return (
      <div className="error-banner" role="alert">
        <span>{error || 'Overview unavailable.'}</span>
        <button type="button" onClick={() => void load()}>Retry</button>
      </div>
    );
  }

  const { project, readiness, work_item_counts, sprint_counts, pending_decisions, open_change_requests, latest_plan_version } = overview;
  const totalWork = Object.values(work_item_counts ?? {}).reduce((a, b) => a + b, 0);
  const completedWork = work_item_counts?.Done ?? work_item_counts?.done ?? 0;
  const blockedWork = work_item_counts?.Blocked ?? work_item_counts?.blocked ?? 0;
  const totalSprints = Object.values(sprint_counts ?? {}).reduce((a, b) => a + b, 0);
  const trustedProviders = providers.filter(provider =>
    trustedProviderIds.includes(provider.provider_id),
  );
  const preferredProviderDescriptor = trustedProviders.find(
    provider => provider.provider_id === preferredProvider,
  );
  const preferredModels = preferredProviderDescriptor?.models.filter(
    model => model.available && model.is_llm,
  ) ?? [];

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="panel" style={{ padding: 16, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h2 style={{ fontSize: 18 }}>{project.name}</h2>
            <span className="pill" style={{ fontSize: 11, color: '#c4b5fd' }}>{project.lifecycle_status}</span>
            <span className="pill" style={{ fontSize: 11, color: '#93c5fd' }}>
              {project.deployment_profile ?? 'HIGH_ASSURANCE'}
            </span>
            <span
              className="pill"
              style={{
                fontSize: 11,
                background: project.development_authorized ? 'rgba(16, 185, 129, 0.16)' : 'rgba(245, 158, 11, 0.16)',
                color: project.development_authorized ? '#6ee7b7' : '#fcd34d',
              }}
            >
              {project.development_authorized ? 'Development Authorized' : 'Awaiting Authorization'}
            </span>
          </div>
          {project.description && (
            <p style={{ fontSize: 13, color: '#9c9eab', marginTop: 4 }}>{project.description}</p>
          )}
        </div>
        <button type="button" className="secondary-button" onClick={() => void load()}>
          <RefreshCw size={14} /> Refresh
        </button>
      </div>

      <div className="stats-grid">
        <div className="stat-card">
          <div className="stat-head"><span>DISCOVERY READINESS</span><ShieldCheck size={16} /></div>
          <div className="stat-value">{readiness ? `${Math.round(readiness.score)}%` : '—'}</div>
          <div className="stat-note">{readiness?.ready_for_planning ? 'Ready for planning' : `${readiness?.blocking_count ?? 0} blocking items`}</div>
        </div>
        <div className="stat-card">
          <div className="stat-head"><span>SPRINTS &amp; PLAN</span><Layers size={16} /></div>
          <div className="stat-value">{totalSprints}</div>
          <div className="stat-note">{latest_plan_version ? `Plan v${latest_plan_version.version_number} (${latest_plan_version.status})` : 'No plan generated'}</div>
        </div>
        <div className="stat-card" style={{ cursor: 'pointer' }} onClick={() => onNavigateTab('decisions')}>
          <div className="stat-head"><span>PENDING DECISIONS</span><Inbox size={16} /></div>
          <div className="stat-value">{pending_decisions ?? 0}</div>
          <div className="stat-note">{open_change_requests ?? 0} open change requests</div>
        </div>
        <div className="stat-card">
          <div className="stat-head"><span>WORK PROGRESS</span><CheckCircle2 size={16} /></div>
          <div className="stat-value">{completedWork}/{totalWork}</div>
          <div className="stat-note">{blockedWork} blocked items</div>
        </div>
      </div>

      <div className="panel" style={{ padding: 16 }}>
        {project.deployment_profile === 'PERSONAL_LOCAL' && (
          <section aria-labelledby="provider-trust-heading" style={{ marginBottom: 20 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
              <h3 id="provider-trust-heading" style={{ fontSize: 14, marginBottom: 6 }}>
                Trusted provider execution
              </h3>
              <button
                type="button"
                className="secondary-button"
                onClick={() => void discoverProviders()}
                disabled={providerDiscoveryBusy || providerPolicyLoading || providerPolicySaving}
              >
                {providerDiscoveryBusy ? 'Discovering…' : providers.length ? 'Refresh providers' : 'Discover providers'}
              </button>
            </div>
            <p style={{ fontSize: 12, color: '#9c9eab', margin: '0 0 12px' }}>
              Select providers DAGGER may use for this project. Subscription and local providers
              run with the local user's permissions; this setting is not OS-level isolation.
              Metered API providers are excluded.
            </p>
            {providerPolicyLoading || providerDiscoveryBusy ? (
              <div style={{ color: '#9c9eab', fontSize: 12 }}>Loading provider trust settings…</div>
            ) : providers.length === 0 ? (
              <div style={{ color: '#fcd34d', fontSize: 12 }}>
                No providers are currently discovered. Discover providers before selecting trust.
              </div>
            ) : (
              <div style={{ display: 'grid', gap: 8 }}>
                {providers.map(provider => {
                  const eligible =
                    provider.enabled &&
                    provider.healthy &&
                    ['subscription_cli', 'local_inference'].includes(provider.category) &&
                    ['flat_subscription', 'local_free'].includes(provider.cost_tier) &&
                    ['authenticated', 'not_required'].includes(provider.auth_status) &&
                    provider.models.some(model => model.is_llm);
                  return (
                    <label
                      key={provider.provider_id}
                      style={{
                        display: 'flex',
                        alignItems: 'flex-start',
                        gap: 8,
                        fontSize: 12,
                        margin: 0,
                        opacity: eligible ? 1 : 0.6,
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={trustedProviderIds.includes(provider.provider_id)}
                        disabled={!eligible || providerPolicyLoading || providerPolicySaving}
                        onChange={event => {
                          const next = event.target.checked
                            ? [...trustedProviderIds, provider.provider_id]
                            : trustedProviderIds.filter(id => id !== provider.provider_id);
                          setTrustedProviderIds(next);
                          if (!next.includes(preferredProvider)) {
                            setPreferredProvider('');
                            setPreferredModel('');
                          }
                          if (next.length === 0) setExecutionTrustConfirmed(false);
                        }}
                      />
                      <span>
                        <strong>{provider.display_name}</strong> · {provider.auth_status} ·{' '}
                        {provider.models.filter(model => model.is_llm).length} available models
                        {!eligible && <span style={{ color: '#9c9eab' }}> · not currently eligible</span>}
                      </span>
                    </label>
                  );
                })}
              </div>
            )}
            <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 12, margin: '12px 0' }}>
              <input
                type="checkbox"
                checked={executionTrustConfirmed}
                disabled={
                  trustedProviderIds.length === 0 ||
                  providerPolicyLoading ||
                  providerPolicySaving
                }
                onChange={event => setExecutionTrustConfirmed(event.target.checked)}
              />
              I explicitly trust the selected providers to execute locally without a verified OS
              sandbox.
            </label>
            <div style={{ display: 'grid', gap: 8, maxWidth: 420, marginTop: 16 }}>
              <label>
                Assignment selection mode
                <select
                  value={selectionMode}
                  onChange={event => setSelectionMode(event.target.value as typeof selectionMode)}
                  disabled={providerPolicyLoading || providerPolicySaving}
                >
                  <option value="AUTOMATIC">Automatic</option>
                  <option value="PROVIDER_PREFERENCE">Prefer one provider</option>
                  <option value="MANUAL">Manual provider and model</option>
                </select>
              </label>
              {selectionMode !== 'AUTOMATIC' && (
                <label>
                  Preferred provider
                  <select
                    value={preferredProvider}
                    onChange={event => {
                      setPreferredProvider(event.target.value);
                      setPreferredModel('');
                    }}
                    disabled={providerPolicyLoading || providerPolicySaving}
                  >
                    <option value="">Select a trusted provider</option>
                    {trustedProviders.map(provider => (
                      <option key={provider.provider_id} value={provider.provider_id}>
                        {provider.display_name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {selectionMode === 'MANUAL' && (
                <label>
                  Requested model
                  <select
                    value={preferredModel}
                    onChange={event => setPreferredModel(event.target.value)}
                    disabled={!preferredProviderDescriptor || providerPolicyLoading || providerPolicySaving}
                  >
                    <option value="">Select an available model</option>
                    {preferredModels.map(model => (
                      <option key={model.model_id} value={model.model_id}>
                        {model.display_name || model.model_id}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {selectionMode !== 'AUTOMATIC' && (
                <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 12, margin: 0 }}>
                  <input
                    type="checkbox"
                    checked={allowFallback}
                    onChange={event => setAllowFallback(event.target.checked)}
                    disabled={providerPolicyLoading || providerPolicySaving}
                  />
                  Allow fallback when the requested provider or model is unavailable.
                </label>
              )}
            </div>
            {providerPolicyError && <div className="error-banner" role="alert">{providerPolicyError}</div>}
            {providerPolicyNotice && <div style={{ color: '#6ee7b7', fontSize: 12 }}>{providerPolicyNotice}</div>}
            <button
              type="button"
              className="secondary-button"
              disabled={
                providerPolicySaving ||
                providerPolicyLoading ||
                (selectionMode === 'PROVIDER_PREFERENCE' && !preferredProvider) ||
                (selectionMode === 'MANUAL' && (!preferredProvider || !preferredModel)) ||
                (executionTrustConfirmed && trustedProviderIds.length === 0)
              }
              onClick={() => void saveProviderTrust()}
              style={{ marginTop: 10 }}
            >
              {providerPolicySaving ? 'Saving…' : 'Save provider trust'}
            </button>
          </section>
        )}
        <h3 style={{ fontSize: 14, marginBottom: 10 }}>Quick Navigation</h3>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          {(
            [
              ['discovery', 'Guided Discovery'],
              ['knowledge', 'Requirements & Knowledge'],
              ['plan', 'Plan Review & Approval'],
              ['backlog', 'Backlog Hierarchy'],
              ['sprints', 'Sprint Roadmap'],
              ['decisions', 'Decisions Inbox'],
              ['change_requests', 'Change Requests'],
              ['activity', 'Activity & Audit'],
            ] as [ProjectSubTab, string][]
          ).map(([tab, label]) => (
            <button key={tab} type="button" className="secondary-button" onClick={() => onNavigateTab(tab)}>
              <GitBranch size={13} /> {label} <ArrowRight size={12} />
            </button>
          ))}
        </div>
      </div>

    </div>
  );
}
