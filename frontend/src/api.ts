import { projectApi } from './api/project';
import type {
  Agent,
  AssignmentDecision,
  AuthoritativeLease,
  BulkToggleContainersRequest,
  BulkToggleContainersResponse,
  Capability,
  CardLogsResponse,
  DownshiftResponse,
  DynamicProviderDescriptor,
  FailoverEvent,
  GovernanceAuditEvent,
  GraphEvent,
  IntakeAttachment,
  IntakeCommitTasksResponse,
  IntakeProvidersResponse,
  IntakeSendMessageResponse,
  IntakeThread,
  IntakeThreadDetailResponse,
  IntakeThreadsResponse,
  ModelCapabilityProfile,
  ModelsResponse,
  PatchContainerRequest,
  PatchContainerResponse,
  PerformanceSummary,
  ProjectProviderPolicy,
  ProviderCredentialResponse,
  ProviderLoginResponse,
  ProviderStatus,
  QuestionAnswer,
  RefreshRegistryResponse,
  ResourceOverview,
  RolePolicy,
  RolodexResponse,
  SkillsResponse,
  SpendingLimitConfig,
  Task,
  TaskStatus,
  UsageSummary,
} from './types';

function extractErrorMessage(text: string, status: number): string {
  const trimmed = text.trim();
  if (!trimmed) return `Request failed (${status})`;
  try {
    const parsed = JSON.parse(trimmed) as { detail?: unknown; message?: unknown };
    if (typeof parsed.detail === 'string' && parsed.detail.trim()) {
      return parsed.detail.trim();
    }
    if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
      const parts = parsed.detail
        .map(item => {
          if (typeof item === 'string') return item;
          if (item && typeof item === 'object' && 'msg' in item) {
            const msg = String((item as { msg?: unknown }).msg ?? '').trim();
            const loc = Array.isArray((item as { loc?: unknown }).loc)
              ? ((item as { loc: unknown[] }).loc).map(String).join('.')
              : '';
            return loc && msg ? `${loc}: ${msg}` : msg;
          }
          return '';
        })
        .filter(Boolean);
      if (parts.length > 0) return parts.join('; ');
    }
    if (typeof parsed.message === 'string' && parsed.message.trim()) {
      return parsed.message.trim();
    }
  } catch {
    // Fall back to plain text response body.
  }
  return trimmed;
}

let sessionBootstrapped = false;
let sessionRenewal: Promise<void> | undefined;
let sessionRevision: string | null = null;
const SESSION_REVISION_KEY = 'dagger-api-session-revision';

function storedSessionRevision(): string | null {
  try {
    return localStorage.getItem(SESSION_REVISION_KEY);
  } catch (error) {
    if (!(error instanceof DOMException) || error.name !== 'SecurityError') throw error;
    console.warn('Session coordination storage is unavailable; using per-tab recovery.');
    return null;
  }
}

export interface LocalIdentityStatus {
  authenticated: boolean;
  owner_enrollment_required: boolean;
  local_trust_mode?: boolean;
  identity: {
    id: string;
    kind: 'human' | 'agent';
    display_name: string;
    username: string | null;
    instance_owner: boolean;
  } | null;
}

export async function ensureSession(failedRevision?: string | null): Promise<void> {
  if (sessionRenewal) return sessionRenewal;
  if (sessionBootstrapped && (failedRevision === undefined
      || failedRevision !== (storedSessionRevision() ?? sessionRevision))) return;
  const previousRevision = failedRevision === undefined ? storedSessionRevision() : failedRevision;
  const renew = async () => {
    const currentRevision = storedSessionRevision();
    if (currentRevision !== null && currentRevision !== previousRevision) {
      sessionRevision = currentRevision;
      sessionBootstrapped = true;
      return;
    }
    const res = await fetch('/api/auth/session', { credentials: 'same-origin' });
    if (!res.ok) throw new Error(extractErrorMessage(await res.text(), res.status));
    sessionRevision = crypto.randomUUID();
    try {
      localStorage.setItem(SESSION_REVISION_KEY, sessionRevision);
    } catch (error) {
      if (!(error instanceof DOMException) || !['SecurityError', 'QuotaExceededError'].includes(error.name)) throw error;
      console.warn('Session coordination storage is unavailable; using per-tab recovery.');
    }
    sessionBootstrapped = true;
  };
  sessionRenewal = (async () => {
    try {
      if (navigator.locks) {
        await navigator.locks.request('dagger-api-session-renewal', renew);
      } else {
        await renew();
      }
    } catch (error) {
      sessionBootstrapped = false;
      throw error;
    } finally {
      sessionRenewal = undefined;
    }
  })();
  return sessionRenewal;
}

export async function identityStatus(): Promise<LocalIdentityStatus> {
  return request<LocalIdentityStatus>('/api/auth/identity');
}

export async function login(username: string, password: string): Promise<LocalIdentityStatus> {
  const response = await fetch('/api/auth/login', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(extractErrorMessage(text, response.status));
  }
  return response.json() as Promise<LocalIdentityStatus>;
}

export async function acceptInvitation(
  invitation: string,
  password: string,
): Promise<LocalIdentityStatus> {
  const response = await fetch('/api/auth/accept-invitation', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ invitation, password }),
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(extractErrorMessage(text, response.status));
  }
  return response.json() as Promise<LocalIdentityStatus>;
}

export async function sessionFetch(path: string, init?: RequestInit): Promise<Response> {
  await ensureSession();
  const revision = storedSessionRevision() ?? sessionRevision;
  const options: RequestInit = {
    ...init,
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  };
  let response = await fetch(path, options);
  if (response.status === 401 && !init?.signal?.aborted
      && !['/api/auth/login', '/api/auth/accept-invitation'].includes(path)) {
    await ensureSession(revision);
    if (['GET', 'HEAD'].includes((init?.method ?? 'GET').toUpperCase())) {
      response = await fetch(path, options);
    }
  }
  return response;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await sessionFetch(path, init);
  if (!response.ok) {
    const text = await response.text();
    throw new Error(extractErrorMessage(text, response.status));
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  tasks: () => request<Task[]>('/api/tasks'),
  agents: () => request<Agent[]>('/api/containers'),
  capabilities: () => request<Capability[]>('/api/capabilities'),
  models: (params?: { provider_id?: string; available_only?: boolean; llm_only?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.provider_id) qs.set('provider_id', params.provider_id);
    if (params?.available_only !== undefined) qs.set('available_only', String(params.available_only));
    if (params?.llm_only !== undefined) qs.set('llm_only', String(params.llm_only));
    const query = qs.toString();
    return request<ModelsResponse>(`/api/models${query ? `?${query}` : ''}`);
  },
  events: (runId: string) => request<GraphEvent[]>(`/api/runs/${encodeURIComponent(runId)}/events`),
  taskLogs: (taskId: string, runId?: string | null, limit = 500, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    if (runId) params.set('run_id', runId);
    if (limit) params.set('limit', String(limit));
    const qs = params.toString();
    return request<CardLogsResponse>(`/api/tasks/${encodeURIComponent(taskId)}/logs${qs ? `?${qs}` : ''}`, { signal });
  },
  createTask: (
    title: string,
    description: string,
    autoStart: boolean,
    options?: { autoPromote?: boolean; intakeThreadId?: string | null },
  ) =>
    request<Task>('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({
        title,
        description,
        auto_start: autoStart,
        ...(options?.autoPromote !== undefined ? { auto_promote: options.autoPromote } : {}),
        ...(options?.intakeThreadId !== undefined ? { intake_thread_id: options.intakeThreadId } : {}),
      }),
    }),
  updateTask: (id: string, status: TaskStatus) =>
    request<Task>(`/api/tasks/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify({ status }),
    }),
  patchTask: (
    id: string,
    changes: Partial<{ title: string; description: string; status: TaskStatus; auto_promote: boolean }>,
  ) =>
    request<Task>(`/api/tasks/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(changes),
    }),
  groomTask: (id: string) =>
    request<Task>(`/api/tasks/${encodeURIComponent(id)}/groom`, { method: 'POST' }),
  clarifyTask: (
    id: string,
    payload: string | { answer?: string; question_answers?: QuestionAnswer[]; note?: string },
  ) =>
    request<Task>(`/api/tasks/${encodeURIComponent(id)}/clarify`, {
      method: 'POST',
      body: JSON.stringify(typeof payload === 'string' ? { answer: payload } : payload),
    }),
  intakeProviders: () => request<IntakeProvidersResponse>('/api/intake/providers'),
  intakeThreads: () => request<IntakeThreadsResponse>('/api/intake/threads'),
  createIntakeThread: (body?: {
    title?: string;
    provider_id?: string | null;
    model?: string | null;
    selection_mode?: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL';
    allow_fallback?: boolean;
    grill_mode?: boolean;
  }) =>
    request<IntakeThread>('/api/intake/threads', {
      method: 'POST',
      body: JSON.stringify(body ?? {}),
    }),
  getIntakeThread: (threadId: string) =>
    request<IntakeThreadDetailResponse>(`/api/intake/threads/${encodeURIComponent(threadId)}`),
  updateIntakeThread: (
    threadId: string,
    body: {
      title?: string;
      provider_id?: string | null;
      model?: string | null;
      selection_mode?: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL';
      allow_fallback?: boolean;
      grill_mode?: boolean;
    },
  ) =>
    request<IntakeThread>(`/api/intake/threads/${encodeURIComponent(threadId)}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  sendIntakeMessage: (
    threadId: string,
    body: {
      content: string;
      provider_id?: string | null;
      model?: string | null;
      selection_mode?: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL';
      allow_fallback?: boolean;
      grill_mode?: boolean;
      attachments?: IntakeAttachment[];
      question_answers?: QuestionAnswer[];
    },
  ) =>
    request<IntakeSendMessageResponse>(`/api/intake/threads/${encodeURIComponent(threadId)}/messages`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  commitIntakeTasks: (
    threadId: string,
    body: {
      message_id: string;
      proposal_ids?: string[];
      overrides?: Record<string, { title?: string; description?: string; acceptance_criteria?: string[] }>;
      auto_promote?: boolean;
    },
  ) =>
    request<IntakeCommitTasksResponse>(`/api/intake/threads/${encodeURIComponent(threadId)}/commit-tasks`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  approve: (id: string) => request<Task>(`/api/tasks/${encodeURIComponent(id)}/approve`, { method: 'POST' }),
  refreshRegistry: () => request<RefreshRegistryResponse>('/api/generator/refresh', { method: 'POST' }),
  providerStatus: () => request<{ providers: ProviderStatus[] }>('/api/providers/status'),
  refreshProvider: (providerId: string) =>
    request<ProviderStatus>(`/api/providers/${encodeURIComponent(providerId)}/refresh`, { method: 'POST' }),
  providerLogin: (providerId: string) =>
    request<ProviderLoginResponse>(`/api/providers/${encodeURIComponent(providerId)}/login`, { method: 'POST' }),
  completeProviderLogin: (providerId: string, input: string) =>
    request<ProviderStatus>(`/api/providers/${encodeURIComponent(providerId)}/login/complete`, {
      method: 'POST',
      body: JSON.stringify({ input }),
    }),
  saveProviderCredentials: (provider: string, apiKey?: string, baseUrl?: string) => {
    const body: { provider: string; api_key?: string; base_url?: string } = { provider };
    if (apiKey !== undefined) {
      body.api_key = apiKey.trim();
    }
    if (baseUrl !== undefined) {
      body.base_url = baseUrl.trim();
    }
    return request<ProviderCredentialResponse>('/api/providers/credentials', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  },
  usageSummary: () => request<UsageSummary>('/api/usage/summary'),
  rolodex: () => request<RolodexResponse>('/api/rolodex'),
  skills: () => request<SkillsResponse>('/api/skills'),
  downshiftContainer: (
    containerId: string,
    body?: { target_model?: string; target_container_id?: string },
  ) =>
    request<DownshiftResponse>(`/api/containers/${encodeURIComponent(containerId)}/downshift`, {
      method: 'POST',
      body: JSON.stringify(body ?? {}),
    }),
  patchContainer: (containerId: string, payload: PatchContainerRequest) =>
    request<PatchContainerResponse>(`/api/containers/${encodeURIComponent(containerId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  bulkToggleContainers: (payload: BulkToggleContainersRequest) =>
    request<BulkToggleContainersResponse>('/api/containers/bulk-toggle', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  toggleAgentActive: (agent: Agent) =>
    request<Agent>('/api/containers', {
      method: 'POST',
      body: JSON.stringify({ ...agent, active: !agent.active }),
    }),
  dynamic: {
    providers: () =>
      request<{ providers: DynamicProviderDescriptor[]; last_discovered_at: string | null }>('/api/dynamic/providers'),
    discoverProviders: () =>
      request<{ providers: DynamicProviderDescriptor[]; discovered_count: number }>('/api/dynamic/providers/discover', {
        method: 'POST',
      }),
    capabilities: () =>
      request<{ dimensions: string[]; profiles: ModelCapabilityProfile[] }>('/api/dynamic/capabilities'),
    updateCapability: (profileKey: string, payload: Partial<ModelCapabilityProfile>) =>
      request<{ profile: ModelCapabilityProfile }>(`/api/dynamic/capabilities/${encodeURIComponent(profileKey)}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      }),
    resources: (projectId = 'default') =>
      request<ResourceOverview>(`/api/dynamic/resources?project_id=${encodeURIComponent(projectId)}`),
    updateSpendingLimit: (payload: Partial<SpendingLimitConfig> & { scope_id: string }) =>
      request<{ limit: SpendingLimitConfig }>('/api/dynamic/resources/limits', {
        method: 'PUT',
        body: JSON.stringify(payload),
      }),
    assignments: (projectId = 'default', limit = 50) =>
      request<{
        decisions: AssignmentDecision[];
        active_leases: AuthoritativeLease[];
        policies: RolePolicy[];
        project_policy: ProjectProviderPolicy | null;
      }>(`/api/dynamic/assignments?project_id=${encodeURIComponent(projectId)}&limit=${limit}`),
    evaluateAssignment: (payload: {
      project_id?: string;
      run_id: string;
      task_id: string;
      role: string;
      responsibility?: string;
      scheduling_strategy?: string;
      required_context_tokens?: number;
      requires_tools?: boolean;
      requires_vision?: boolean;
      required_capabilities?: Record<string, number>;
      preferred_capabilities?: Record<string, number>;
      excluded_providers?: string[];
    }) =>
      request<{ decision: AssignmentDecision }>('/api/dynamic/assignments/evaluate', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    reassign: (payload: {
      project_id?: string;
      run_id: string;
      task_id: string;
      role: string;
      responsibility?: string;
      target_provider_id?: string;
      target_model_id?: string;
      reason?: string;
    }) =>
      request<{ decision: AssignmentDecision; failover: FailoverEvent | null }>('/api/dynamic/assignments/reassign', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    policies: (projectId = 'default') =>
      request<{
        role_policies: RolePolicy[];
        project_policy: ProjectProviderPolicy | null;
        scheduling_strategies: string[];
      }>(`/api/dynamic/policies?project_id=${encodeURIComponent(projectId)}`),
    updateRolePolicy: (role: string, payload: Partial<RolePolicy>) =>
      request<{ policy: RolePolicy }>(`/api/dynamic/policies/role/${encodeURIComponent(role)}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      }),
    updateProjectPolicy: (projectId: string, payload: Partial<ProjectProviderPolicy>) =>
      request<{ policy: ProjectProviderPolicy }>(`/api/dynamic/policies/project/${encodeURIComponent(projectId)}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      }),
    analytics: (role?: string, providerId?: string) => {
      const params = new URLSearchParams();
      if (role) params.set('role', role);
      if (providerId) params.set('provider_id', providerId);
      const q = params.toString();
      return request<{ summaries: PerformanceSummary[]; comparisons: Array<Record<string, unknown>> }>(
        `/api/dynamic/analytics${q ? `?${q}` : ''}`,
      );
    },
    failovers: (runId?: string, taskId?: string, limit = 50) => {
      const params = new URLSearchParams({ limit: String(limit) });
      if (runId) params.set('run_id', runId);
      if (taskId) params.set('task_id', taskId);
      return request<{ events: FailoverEvent[]; leases: AuthoritativeLease[] }>(`/api/dynamic/failovers?${params.toString()}`);
    },
    audit: (projectId = 'default', limit = 100) =>
      request<{ events: GovernanceAuditEvent[] }>(
        `/api/dynamic/audit?project_id=${encodeURIComponent(projectId)}&limit=${limit}`,
      ),
  },
  projects: projectApi,
};
