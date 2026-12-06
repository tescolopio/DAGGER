import type {
  Agent,
  BulkToggleContainersRequest,
  BulkToggleContainersResponse,
  Capability,
  CardLogsResponse,
  DownshiftResponse,
  GraphEvent,
  IntakeAttachment,
  IntakeCommitTasksResponse,
  IntakeProvidersResponse,
  IntakeSendMessageResponse,
  IntakeThread,
  IntakeThreadDetailResponse,
  IntakeThreadsResponse,
  ModelsResponse,
  PatchContainerRequest,
  PatchContainerResponse,
  ProviderCredentialResponse,
  ProviderLoginResponse,
  ProviderStatus,
  QuestionAnswer,
  RefreshRegistryResponse,
  RolodexResponse,
  SkillsResponse,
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  });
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
};
