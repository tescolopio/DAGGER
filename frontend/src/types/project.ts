export type SetupMode =
  | 'guided_discovery'
  | 'import_existing'
  | 'import_requirements'
  | 'quick_setup'
  | 'manual_planning';

export type ProjectAIMode = 'AI_DRIVEN' | 'ASSISTED_TEMPLATE' | 'MANUAL';

export type ProjectLifecycleStatus =
  | 'Created'
  | 'Discovery'
  | 'Awaiting User Input'
  | 'Requirements Review'
  | 'Architecture Review'
  | 'Backlog Generation'
  | 'Sprint Planning'
  | 'Awaiting Project Approval'
  | 'Approved'
  | 'Completed'
  | 'Paused'
  | 'Cancelled';

export type ExperienceLevel = 'beginner' | 'intermediate' | 'expert';

export type DataConfidence = 'verified' | 'estimated' | 'unknown' | 'unavailable';

export type SchedulingStrategy =
  | 'milestone_based'
  | 'time_based'
  | 'resource_capacity_based'
  | 'continuous_delivery'
  | 'manual_progression';

export interface ProjectRecord {
  project_id: string;
  name: string;
  description?: string;
  setup_mode: SetupMode;
  ai_mode: ProjectAIMode;
  deployment_profile?: 'PERSONAL_LOCAL' | 'HIGH_ASSURANCE';
  lifecycle_status: ProjectLifecycleStatus;
  experience_level?: ExperienceLevel;
  scheduling_strategy?: SchedulingStrategy;
  required_reviewer_independence: 'IR-0' | 'IR-1' | 'IR-2' | 'IR-3' | 'IR-4' | 'IR-5';
  assurance_policy_revision: number;
  assurance_policy_updated_by?: string | null;
  workspace_path?: string | null;
  setup_task_id?: string | null;
  development_authorized: boolean;
  active: boolean;
  reopened_count?: number;
  created_at?: string;
  updated_at?: string;
}

export interface ProjectSetupSession {
  session_id: string;
  project_id: string;
  setup_mode: SetupMode;
  setup_task_id?: string | null;
  status: string;
  active: boolean;
  reopened_count: number;
  owner_role?: string;
  priority?: string;
  created_at?: string;
  updated_at?: string;
}

export interface ProjectOverviewSummary {
  project: ProjectRecord;
  active_setup?: ProjectSetupSession | null;
  readiness?: ReadinessAssessment | null;
  work_item_counts: Record<string, number>;
  sprint_counts: Record<string, number>;
  pending_decisions: number;
  open_change_requests: number;
  latest_plan_version?: PlanVersion | null;
}

export type DiscoveryQuestionType =
  | 'free_text'
  | 'single_select'
  | 'multi_select'
  | 'yes_no'
  | 'numeric'
  | 'ranked'
  | 'file_attachment';

export type DiscoveryAnswerDisposition =
  | 'answered'
  | 'recommended_accepted'
  | 'delegated'
  | 'deferred'
  | 'unknown'
  | 'revisited';

export type DiscoveryImportance = 'blocking' | 'important' | 'optional' | 'deferred';

export interface DiscoveryQuestion {
  question_id: string;
  turn_id?: string;
  prompt: string;
  question_type: DiscoveryQuestionType;
  importance: DiscoveryImportance;
  options?: string[];
  recommended_answer?: unknown;
  rationale?: string;
  why_it_matters?: string;
  answer_value?: unknown;
  disposition?: DiscoveryAnswerDisposition | null;
  delegated_to?: string | null;
  answer_notes?: string | null;
  answered_at?: string | null;
}

export interface DiscoveryTurn {
  turn_id: string;
  project_id: string;
  turn_index: number;
  user_message?: string;
  assistant_summary?: string;
  questions: DiscoveryQuestion[];
  provider_id?: string | null;
  model?: string | null;
  generation_provenance?: ProjectAIGenerationProvenance | null;
  created_at?: string;
}

export interface ProjectAIAttempt {
  provider_id: string;
  model: string;
  status: 'succeeded' | 'failed';
  reason?: string;
  latency_ms: number;
  generation_method?: 'native_json_schema' | 'native_json_object' | 'prompt_json' | 'unknown';
  error_category?: 'provider_http_5xx' | 'provider_failure' | 'timeout' | null;
  finish_reason?: 'stop' | 'length' | 'content_filter' | 'tool_calls' | 'unknown' | null;
  response_length?: number | null;
  validation_errors?: { path: string; category: string; requirement_refs?: string[] }[];
}

export interface ProjectAIGenerationProvenance {
  mode: ProjectAIMode;
  operation: 'discovery' | 'planning';
  source: 'provider_model' | 'deterministic_template' | 'manual';
  execution_id?: string | null;
  provider_id?: string | null;
  model?: string | null;
  assignment_id?: string | null;
  attempts: ProjectAIAttempt[];
  estimated_input_tokens?: number | null;
  estimated_output_tokens?: number | null;
  usage_confidence: 'observed' | 'estimated' | 'unknown';
  started_at: string;
  completed_at: string;
}

export interface DiscoveryAnswerInput {
  question_id: string;
  answer_value?: unknown;
  disposition: DiscoveryAnswerDisposition;
  delegated_to?: string | null;
  answer_notes?: string | null;
}

export interface DiscoveryInvalidation {
  invalidation_id: string;
  trigger_question_id: string;
  affected_question_ids: string[];
  affected_knowledge_ids: string[];
  reason: string;
  severity: 'info' | 'warning' | 'blocking';
  created_at?: string;
}

export type KnowledgeItemKind =
  | 'charter'
  | 'objective'
  | 'stakeholder'
  | 'persona'
  | 'requirement'
  | 'nfr'
  | 'constraint'
  | 'assumption'
  | 'decision'
  | 'open_question'
  | 'risk'
  | 'architecture_decision'
  | 'artifact'
  | 'scope_boundary'
  | 'release_objective'
  | 'acceptance_criterion';

export type KnowledgeProvenance =
  | 'user_explicit'
  | 'ai_recommendation'
  | 'user_approved_recommendation'
  | 'working_assumption'
  | 'technical_constraint'
  | 'deferred'
  | 'rejected';

export interface KnowledgeItem {
  knowledge_id: string;
  project_id: string;
  ref_code: string;
  kind: KnowledgeItemKind;
  title: string;
  description: string;
  provenance: KnowledgeProvenance;
  validation_status: 'draft' | 'approved' | 'needs_review' | 'rejected';
  mvp?: boolean;
  acceptance_criteria?: string[];
  dependencies?: string[];
  related_decisions?: string[];
  related_work_items?: string[];
  contradicts?: string[];
  revision?: number;
  created_at?: string;
  updated_at?: string;
}

export interface ReadinessDimension {
  name: string;
  label?: string;
  score: number;
  weight: number;
  status: string;
  details?: string;
}

export interface ReadinessAssessment {
  project_id: string;
  score: number;
  score_formula_explanation: string;
  dimensions: ReadinessDimension[];
  blocking_count: number;
  important_count: number;
  optional_count: number;
  deferred_count: number;
  contradiction_count: number;
  ready_for_planning: boolean;
  blockers: string[];
  approved_assumptions: string[];
  completion_summary: string;
}

export type WorkItemType =
  | 'project_setup'
  | 'release'
  | 'epic'
  | 'user_story'
  | 'task'
  | 'subtask'
  | 'research'
  | 'architecture_decision'
  | 'technical_task'
  | 'bug'
  | 'change_request'
  | 'security_review'
  | 'quality_assurance'
  | 'documentation'
  | 'deployment'
  | 'user_decision'
  | 'maintenance'
  | 'technical_debt';

export interface WorkItem {
  work_item_id: string;
  project_id: string;
  ref_code: string;
  title: string;
  description: string;
  item_type: WorkItemType;
  parent_id?: string | null;
  child_ids?: string[];
  related_requirements?: string[];
  priority?: string;
  severity?: string | null;
  complexity_estimate?: string | null;
  estimated_resources?: Record<string, unknown>;
  estimate_confidence?: DataConfidence;
  dependencies?: string[];
  blocking_ids?: string[];
  acceptance_criteria?: string[];
  definition_of_done?: string[];
  required_capabilities?: string[];
  recommended_role?: string | null;
  assignment_status?: string;
  sprint_id?: string | null;
  milestone?: string | null;
  release_id?: string | null;
  relevant_files?: string[];
  test_requirements?: string[];
  review_requirements?: string[];
  status: string;
  kanban_task_id?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface BacklogTreeNode {
  item: WorkItem;
  children: BacklogTreeNode[];
}

export type SprintStatus =
  | 'Draft'
  | 'Planned'
  | 'Ready'
  | 'Active'
  | 'Paused'
  | 'Review'
  | 'Completed'
  | 'Cancelled';

export interface SprintRecord {
  sprint_id: string;
  project_id: string;
  name: string;
  goal?: string;
  sequence_number: number;
  status: SprintStatus;
  start_date?: string | null;
  end_date?: string | null;
  capacity_points?: number | null;
  usage_basis?: DataConfidence;
  approved: boolean;
  work_item_ids?: string[];
  created_at?: string;
  updated_at?: string;
}

export interface ReleaseRecord {
  release_id: string;
  project_id: string;
  name: string;
  version?: string;
  target_date?: string | null;
  status: string;
  objectives?: string[];
}

export interface ArchitectureTradeoff {
  topic: string;
  chosen_option: string;
  alternatives: string[];
  rationale: string;
  consequences?: string;
}

export interface ProjectPlanSnapshot {
  executive_summary: string;
  objectives: string[];
  mvp_scope: string[];
  out_of_scope: string[];
  future_releases?: string[];
  tech_stack: string[];
  architecture_overview: string;
  components?: Record<string, unknown>[];
  data_model_summary?: string;
  integrations?: string[];
  infrastructure?: string[];
  security_considerations?: string[];
  external_dependencies?: string[];
  risks?: Record<string, unknown>[];
  mitigations?: string[];
  testing_strategy?: string;
  deployment_strategy?: string;
  definition_of_done?: string[];
  mermaid_diagrams?: Record<string, string>;
  tradeoffs?: ArchitectureTradeoff[];
  expenditure_items?: Record<string, unknown>[];
  resource_estimates?: Record<string, unknown>;
  mvp_coverage?: Record<string, unknown>;
  release_boundaries?: Record<string, unknown>[];
}

export interface PlanVersion {
  plan_version_id: string;
  project_id: string;
  version_number: number;
  status: 'draft' | 'approved' | 'published' | 'superseded';
  immutable: boolean;
  snapshot: ProjectPlanSnapshot;
  generation_provenance?: ProjectAIGenerationProvenance | null;
  approved_at?: string | null;
  published_at?: string | null;
  published_idempotency_key?: string | null;
  development_authorized: boolean;
  authorized_at?: string | null;
  expenditure_approved?: boolean;
  created_at?: string;
}

export type SemanticReviewStatus =
  | 'PENDING'
  | 'IN_PROGRESS'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED'
  | 'INVALIDATED'
  | 'SUPERSEDED';

export type SemanticReviewOutcome =
  | 'NOT_ASSESSED'
  | 'PASSED'
  | 'PASSED_WITH_OBSERVATIONS'
  | 'CORRECTIONS_REQUIRED'
  | 'BLOCKED';

export interface SemanticReview {
  review_id: string;
  project_id: string;
  plan_version_id: string;
  plan_revision: number;
  content_digest: string;
  requirements_digest: string;
  reviewer_assignment_id?: string | null;
  reviewer_provider?: string | null;
  reviewer_model?: string | null;
  reviewer_execution_id?: string | null;
  independence: 'DIFFERENT_PROVIDER' | 'DIFFERENT_MODEL' | 'ISOLATED_CONTEXT' | 'HUMAN_REVIEW' | 'UNVERIFIED';
  required_assurance: 'IR-0' | 'IR-1' | 'IR-2' | 'IR-3' | 'IR-4' | 'IR-5';
  achieved_assurance: 'IR-0' | 'IR-1' | 'IR-2' | 'IR-3' | 'IR-4' | 'IR-5';
  reviewer_canonical_model_id?: string | null;
  reviewer_model_family?: string | null;
  reviewer_model_identity_confidence: 'unknown' | 'estimated' | 'verified';
  provider_isolation_status: 'unverified' | 'configured' | 'verified';
  status: SemanticReviewStatus;
  outcome: SemanticReviewOutcome;
  started_at?: string | null;
  completed_at?: string | null;
  invalidated_at?: string | null;
  invalidation_reason?: string | null;
  superseded_by?: string | null;
  evidence_refs: string[];
  schema_version: number;
  created_at: string;
}

export interface SemanticReviewFinding {
  finding_id: string;
  review_id: string;
  project_id: string;
  requirement_ref: string;
  work_item_ids: string[];
  category: string;
  severity: 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  description: string;
  rationale: string;
  corrective_action: string;
  blocking?: boolean;
  requires_user_decision?: boolean;
  resolution_status: 'OPEN' | 'RESOLVED' | 'DISMISSED';
  resolution_evidence: string[];
  created_at: string;
  resolved_at?: string | null;
}

export interface ReviewRevisionRequirementEvidence {
  knowledge_id: string;
  ref_code: string;
  kind: 'requirement' | 'nfr';
  title: string;
  description: string;
  revision: number;
  mvp: boolean;
  acceptance_criteria: string[];
  dependencies: string[];
  related_decisions: string[];
  contradicts: string[];
}

export interface ReviewRevisionWorkItemEvidence {
  work_item_id: string;
  ref_code: string;
  in_plan: boolean;
  coverage_eligible: boolean;
  title: string;
  description: string;
  item_type: string;
  parent_id: string | null;
  child_ids: string[];
  related_requirements: string[];
  dependencies: string[];
  blocking_ids: string[];
  acceptance_criteria: string[];
  definition_of_done: string[];
  test_requirements: string[];
  review_requirements: string[];
  sprint_id: string | null;
  release_id: string | null;
}

export interface ReviewRevisionSprintEvidence {
  sprint_id: string;
  in_plan: boolean;
  name: string;
  sequence_number: number;
  goal: string;
  release_id: string | null;
  work_item_ids: string[];
  capacity_points: number;
}

export interface ReviewRevisionEvidence {
  review_id: string;
  project_id: string;
  plan_version_id: string;
  plan_revision: number;
  fingerprint_version: number;
  content_digest: string;
  requirements_digest: string;
  content: {
    requirements?: ReviewRevisionRequirementEvidence[];
    work_items?: ReviewRevisionWorkItemEvidence[];
    sprints?: ReviewRevisionSprintEvidence[];
  };
}

export interface RequirementCoverageRecord {
  project_id: string;
  requirement_id: string;
  requirement_revision: number;
  review_id: string;
  plan_version_id: string;
  work_item_ids: string[];
  acceptance_criteria: string[];
  verification_activities: string[];
  reference_coverage: 'REFERENCED' | 'MISSING';
  semantic_coverage:
    | 'UNREVIEWED'
    | 'MISSING_COVERAGE'
    | 'INSUFFICIENT_COVERAGE'
    | 'PARTIAL_COVERAGE'
    | 'COVERED'
    | 'CONFLICTING'
    | 'REQUIRES_USER_DECISION';
  implementation_status: string;
  verification_status: string;
  acceptance_status: string;
  evidence_refs: string[];
  assessment_rationale?: string;
  assessment_severity?: 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL' | null;
  confidence?: number | null;
  requires_user_decision?: boolean;
  assessment_dimensions?: Record<string, string>;
}

export interface SemanticReviewDetail {
  review: SemanticReview;
  correction_execution?: SemanticCorrectionExecution | null;
  findings: SemanticReviewFinding[];
  coverage: RequirementCoverageRecord[];
  evidence?: ReviewRevisionEvidence | null;
  fresh: boolean;
  approval_eligible: boolean;
  approval_eligibility?: {
    eligible: boolean;
    blocking_reasons: string[];
  };
}

export interface SemanticCorrectionExecution {
  correction_id: string;
  request_id: string;
  project_id: string;
  source_plan_version_id: string;
  source_review_id: string;
  findings_digest: string;
  finding_ids: string[];
  assigned_planner: string;
  provider_id?: string | null;
  model_id?: string | null;
  attempts: Array<Record<string, unknown>>;
  attempt_count: number;
  attempt_budget: number;
  status:
    | 'PENDING'
    | 'IN_PROGRESS'
    | 'INTERRUPTED'
    | 'RECOVERABLE'
    | 'COMPLETED'
    | 'FAILED'
    | 'ESCALATED';
  created_at: string;
  updated_at: string;
  last_checkpoint?: string | null;
  last_checkpoint_at?: string | null;
  resulting_draft_version_id?: string | null;
  resulting_re_review_id?: string | null;
  failure_reason?: string | null;
}

export interface UserDecisionOption {
  option_id: string;
  label: string;
  description?: string;
  recommended?: boolean;
}

export interface UserDecisionItem {
  decision_id: string;
  project_id: string;
  project_name?: string;
  title: string;
  description: string;
  status: 'pending' | 'resolved' | 'deferred' | 'cancelled';
  blocking?: boolean;
  options?: UserDecisionOption[];
  recommended_option_id?: string | null;
  selected_option_id?: string | null;
  resolution_notes?: string | null;
  delegated_to?: string | null;
  deferred_until?: string | null;
  related_work_item_ids?: string[];
  related_requirement_refs?: string[];
  created_at?: string;
  resolved_at?: string | null;
}

export interface ChangeRequestImpact {
  affected_requirements: string[];
  affected_work_items: string[];
  affected_sprints: string[];
  completed_work_preserved?: string[];
  estimated_effort_delta?: string | null;
  cost_impact?: string | null;
  schedule_impact?: string | null;
  risk_summary?: string | null;
}

export interface ChangeRequest {
  change_request_id: string;
  project_id: string;
  title: string;
  description: string;
  status: 'proposed' | 'assessed' | 'approved' | 'applied' | 'deferred' | 'rejected';
  impact?: ChangeRequestImpact | null;
  target_release?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface ProjectAuditEvent {
  event_id: string;
  project_id: string;
  event_type: string;
  actor: string;
  summary: string;
  details?: Record<string, unknown>;
  created_at: string;
}

export type KanbanLifecycleColumn =
  | 'Discovery'
  | 'Awaiting User'
  | 'Backlog'
  | 'Refinement'
  | 'Ready'
  | 'In Progress'
  | 'Blocked'
  | 'Review'
  | 'Done';
