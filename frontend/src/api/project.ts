import { request } from '../api';
import type { Task } from '../types';
import type {
  BacklogTreeNode,
  ChangeRequest,
  DiscoveryAnswerInput,
  DiscoveryInvalidation,
  DiscoveryTurn,
  KnowledgeItem,
  KnowledgeItemKind,
  PlanVersion,
  ProjectAuditEvent,
  ProjectAIMode,
  ProjectOverviewSummary,
  ProjectPlanSnapshot,
  ProjectRecord,
  ProjectSetupSession,
  ReadinessAssessment,
  SemanticCorrectionExecution,
  SemanticReview,
  SemanticReviewDetail,
  SetupMode,
  SprintRecord,
  UserDecisionItem,
  WorkItem,
} from '../types/project';

export const projectApi = {
  // Projects & Setup
  listProjects: () => request<ProjectRecord[]>('/api/projects'),
  createProject: (payload: {
    name: string;
    description?: string;
    setup_mode: SetupMode;
    ai_mode?: ProjectAIMode;
    workspace_path?: string | null;
    requirements_doc?: string | null;
    experience_level?: string;
    scheduling_strategy?: string;
  }) =>
    request<{ project: ProjectRecord; setup_session?: ProjectSetupSession; setup_task?: Task }>('/api/projects', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getProject: (projectId: string) =>
    request<ProjectRecord>(`/api/projects/${encodeURIComponent(projectId)}`),
  getOverview: (projectId: string) =>
    request<ProjectOverviewSummary>(`/api/projects/${encodeURIComponent(projectId)}/overview`),
  reopenSetup: (projectId: string, reason?: string) =>
    request<ProjectSetupSession>(`/api/projects/${encodeURIComponent(projectId)}/setup/reopen`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),
  updateSetupStatus: (projectId: string, status: string) =>
    request<ProjectSetupSession>(`/api/projects/${encodeURIComponent(projectId)}/setup`, {
      method: 'PATCH',
      body: JSON.stringify({ status }),
    }),

  // Discovery
  getDiscovery: (projectId: string) =>
    request<{ turns: DiscoveryTurn[]; invalidations?: DiscoveryInvalidation[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/discovery`,
    ),
  startDiscoveryTurn: async (projectId: string, payload?: { context?: string; focus_area?: string }) => {
    const res = await request<{ turn: DiscoveryTurn; extracted_knowledge?: unknown[]; warnings?: string[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/discovery/turns`,
      {
        method: 'POST',
        body: JSON.stringify(payload ?? {}),
      },
    );
    return res.turn;
  },
  submitDiscoveryAnswers: (projectId: string, payload: { turn_id?: string; answers: DiscoveryAnswerInput[] }) =>
    request<{ turn?: DiscoveryTurn; invalidations?: DiscoveryInvalidation[]; readiness?: ReadinessAssessment }>(
      `/api/projects/${encodeURIComponent(projectId)}/discovery/answers`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    ),
  editDiscoveryAnswer: (
    projectId: string,
    questionId: string,
    payload: Omit<DiscoveryAnswerInput, 'question_id'>,
  ) =>
    request<{ invalidations?: DiscoveryInvalidation[]; readiness?: ReadinessAssessment }>(
      `/api/projects/${encodeURIComponent(projectId)}/discovery/questions/${encodeURIComponent(questionId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
    ),
  getReadiness: (projectId: string) =>
    request<ReadinessAssessment>(`/api/projects/${encodeURIComponent(projectId)}/readiness`),
  approveAssumptions: (projectId: string, itemIds: string[]) =>
    request<ReadinessAssessment>(`/api/projects/${encodeURIComponent(projectId)}/readiness/approve-assumptions`, {
      method: 'POST',
      body: JSON.stringify({ item_ids: itemIds }),
    }),

  // Knowledge Model
  listKnowledge: (projectId: string, kind?: KnowledgeItemKind) => {
    const qs = kind ? `?kind=${encodeURIComponent(kind)}` : '';
    return request<KnowledgeItem[]>(`/api/projects/${encodeURIComponent(projectId)}/knowledge${qs}`);
  },
  createKnowledgeItem: (projectId: string, payload: Partial<KnowledgeItem>) =>
    request<KnowledgeItem>(`/api/projects/${encodeURIComponent(projectId)}/knowledge`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateKnowledgeItem: (projectId: string, itemId: string, payload: Partial<KnowledgeItem>) =>
    request<KnowledgeItem>(
      `/api/projects/${encodeURIComponent(projectId)}/knowledge/${encodeURIComponent(itemId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
    ),
  checkContradictions: (projectId: string) =>
    request<{ contradictions: Array<{ item_a: string; item_b: string; reason: string; severity: string }> }>(
      `/api/projects/${encodeURIComponent(projectId)}/knowledge/contradictions`,
    ),

  // Planning & Versions
  generatePlan: (projectId: string, payload?: { notes?: string }) =>
    request<PlanVersion>(`/api/projects/${encodeURIComponent(projectId)}/plans/generate`, {
      method: 'POST',
      body: JSON.stringify(payload ?? {}),
    }),
  listPlans: (projectId: string) =>
    request<PlanVersion[]>(`/api/projects/${encodeURIComponent(projectId)}/plans`),
  updatePlanDraft: (projectId: string, planVersionId: string, payload: Partial<ProjectPlanSnapshot>) =>
    request<PlanVersion>(
      `/api/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(planVersionId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
    ),
  approvePlan: (projectId: string, planVersionId: string, payload?: { expenditure_approved?: boolean; notes?: string }) =>
    request<PlanVersion>(
      `/api/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(planVersionId)}/approve`,
      {
        method: 'POST',
        body: JSON.stringify(payload ?? {}),
      },
    ),
  publishBacklog: async (projectId: string, planVersionId: string, payload?: { idempotency_key?: string }) => {
    const res = await request<{ plan_version: PlanVersion } | PlanVersion>(
      `/api/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(planVersionId)}/publish`,
      {
        method: 'POST',
        body: JSON.stringify(payload ?? {}),
      },
    );
    return 'plan_version' in res ? res.plan_version : res;
  },
  authorizeDevelopment: (projectId: string, planVersionId: string, payload?: { expenditure_approved?: boolean }) =>
    request<PlanVersion>(
      `/api/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(planVersionId)}/authorize`,
      {
        method: 'POST',
        body: JSON.stringify(payload ?? {}),
      },
    ),
  exportPlan: (projectId: string, planVersionId: string) =>
    request<{ format: string; content: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(planVersionId)}/export`,
    ),
  listSemanticReviews: (projectId: string, planVersionId: string) => {
    const query = new URLSearchParams({ plan_version_id: planVersionId });
    return request<{ reviews: SemanticReview[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/semantic-reviews?${query.toString()}`,
    );
  },
  requestSemanticReview: (projectId: string, planVersionId: string, idempotencyKey: string) =>
    request<{ review: SemanticReview }>(
      `/api/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(planVersionId)}/semantic-reviews`,
      {
        method: 'POST',
        body: JSON.stringify({ idempotency_key: idempotencyKey }),
      },
    ),
  getSemanticReview: (projectId: string, reviewId: string) =>
    request<SemanticReviewDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/semantic-reviews/${encodeURIComponent(reviewId)}`,
    ),
  cancelSemanticReview: (projectId: string, reviewId: string) =>
    request<{ review: SemanticReview }>(
      `/api/projects/${encodeURIComponent(projectId)}/semantic-reviews/${encodeURIComponent(reviewId)}/cancel`,
      { method: 'POST' },
    ),
  createCorrectivePlan: (
    projectId: string,
    reviewId: string,
    resumeUncertain = false,
    retryFailed = false,
  ) =>
    request<{
      plan: PlanVersion | null;
      correction: SemanticCorrectionExecution;
      source_review_id: string;
      review_id?: string;
      re_review_required: boolean;
      approval_eligible: false;
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/semantic-reviews/${encodeURIComponent(reviewId)}/corrections`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': reviewId },
        body: JSON.stringify({
          resume_uncertain: resumeUncertain,
          retry_failed: retryFailed,
        }),
      },
    ),

  // Backlog Hierarchy & Sprints
  getBacklogTree: (projectId: string) =>
    request<BacklogTreeNode[]>(`/api/projects/${encodeURIComponent(projectId)}/backlog/tree`),
  listWorkItems: (projectId: string, filters?: { sprint_id?: string; item_type?: string; status?: string }) => {
    const qs = new URLSearchParams();
    if (filters?.sprint_id) qs.set('sprint_id', filters.sprint_id);
    if (filters?.item_type) qs.set('item_type', filters.item_type);
    if (filters?.status) qs.set('status', filters.status);
    const query = qs.toString();
    return request<WorkItem[]>(
      `/api/projects/${encodeURIComponent(projectId)}/work-items${query ? `?${query}` : ''}`,
    );
  },
  createWorkItem: (projectId: string, payload: Partial<WorkItem>) =>
    request<WorkItem>(`/api/projects/${encodeURIComponent(projectId)}/work-items`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateWorkItem: (projectId: string, workItemId: string, payload: Partial<WorkItem>) =>
    request<WorkItem>(
      `/api/projects/${encodeURIComponent(projectId)}/work-items/${encodeURIComponent(workItemId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
    ),
  listSprints: (projectId: string) =>
    request<SprintRecord[]>(`/api/projects/${encodeURIComponent(projectId)}/sprints`),
  createSprint: (projectId: string, payload: Partial<SprintRecord>) =>
    request<SprintRecord>(`/api/projects/${encodeURIComponent(projectId)}/sprints`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateSprint: (projectId: string, sprintId: string, payload: Partial<SprintRecord>) =>
    request<SprintRecord>(
      `/api/projects/${encodeURIComponent(projectId)}/sprints/${encodeURIComponent(sprintId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
    ),
  reorderSprints: (projectId: string, sprintIds: string[]) =>
    request<SprintRecord[]>(`/api/projects/${encodeURIComponent(projectId)}/sprints/reorder`, {
      method: 'POST',
      body: JSON.stringify({ sprint_ids: sprintIds }),
    }),
  moveWorkItemSprint: (projectId: string, workItemId: string, sprintId: string | null) =>
    request<WorkItem>(
      `/api/projects/${encodeURIComponent(projectId)}/work-items/${encodeURIComponent(workItemId)}/move-sprint`,
      {
        method: 'POST',
        body: JSON.stringify({ sprint_id: sprintId }),
      },
    ),
  splitSprint: (projectId: string, sprintId: string, payload: { new_name: string; work_item_ids: string[] }) =>
    request<{ original: SprintRecord; created: SprintRecord }>(
      `/api/projects/${encodeURIComponent(projectId)}/sprints/${encodeURIComponent(sprintId)}/split`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    ),
  mergeSprints: (projectId: string, payload: { source_sprint_id: string; target_sprint_id: string }) =>
    request<SprintRecord>(`/api/projects/${encodeURIComponent(projectId)}/sprints/merge`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  transitionSprint: (
    projectId: string,
    sprintId: string,
    action: 'pause' | 'resume' | 'approve' | 'start' | 'complete' | 'cancel',
    payload?: Record<string, unknown>,
  ) =>
    request<SprintRecord>(
      `/api/projects/${encodeURIComponent(projectId)}/sprints/${encodeURIComponent(sprintId)}/transition`,
      {
        method: 'POST',
        body: JSON.stringify({ action, ...payload }),
      },
    ),

  // User Decisions Inbox (cross-project + per-project)
  listDecisions: (projectId?: string, status?: string) => {
    const qs = new URLSearchParams();
    if (projectId) qs.set('project_id', projectId);
    if (status) qs.set('status', status);
    const query = qs.toString();
    return request<UserDecisionItem[]>(`/api/decisions${query ? `?${query}` : ''}`);
  },
  createDecision: (projectId: string, payload: Partial<UserDecisionItem>) =>
    request<UserDecisionItem>(`/api/projects/${encodeURIComponent(projectId)}/decisions`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  resolveDecision: (
    decisionId: string,
    action: 'answer' | 'accept' | 'delegate' | 'defer' | 'reopen',
    payload?: Record<string, unknown>,
  ) =>
    request<UserDecisionItem>(`/api/decisions/${encodeURIComponent(decisionId)}/resolve`, {
      method: 'POST',
      body: JSON.stringify({ action, ...payload }),
    }),

  // Change Requests & Audit
  listChangeRequests: (projectId: string) =>
    request<ChangeRequest[]>(`/api/projects/${encodeURIComponent(projectId)}/change-requests`),
  createChangeRequest: (projectId: string, payload: { title: string; description: string }) =>
    request<ChangeRequest>(`/api/projects/${encodeURIComponent(projectId)}/change-requests`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  assessChangeRequest: (projectId: string, crId: string) =>
    request<ChangeRequest>(
      `/api/projects/${encodeURIComponent(projectId)}/change-requests/${encodeURIComponent(crId)}/assess`,
      { method: 'POST' },
    ),
  approveChangeRequest: (projectId: string, crId: string) =>
    request<ChangeRequest>(
      `/api/projects/${encodeURIComponent(projectId)}/change-requests/${encodeURIComponent(crId)}/approve`,
      { method: 'POST' },
    ),
  applyChangeRequest: (projectId: string, crId: string) =>
    request<ChangeRequest>(
      `/api/projects/${encodeURIComponent(projectId)}/change-requests/${encodeURIComponent(crId)}/apply`,
      { method: 'POST' },
    ),
  deferChangeRequest: (projectId: string, crId: string, targetRelease?: string) =>
    request<ChangeRequest>(
      `/api/projects/${encodeURIComponent(projectId)}/change-requests/${encodeURIComponent(crId)}/defer`,
      {
        method: 'POST',
        body: JSON.stringify({ target_release: targetRelease }),
      },
    ),
  listActivity: (projectId: string, limit = 100) =>
    request<ProjectAuditEvent[]>(
      `/api/projects/${encodeURIComponent(projectId)}/activity?limit=${limit}`,
    ),
};
