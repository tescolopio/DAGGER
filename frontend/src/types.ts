export * from './types/project';

export type TaskStatus = 'Backlog' | 'Planning' | 'Running' | 'DoD Audit' | 'Review' | 'Done' | 'Failed';
export type BacklogReadiness = 'unreviewed' | 'reviewing' | 'ready' | 'needs_clarification' | 'error';

export interface BacklogReview {
  readiness: BacklogReadiness;
  summary: string;
  refined_spec?: string | null;
  acceptance_criteria: string[];
  target_paths: string[];
  questions: string[];
  answered_questions?: QuestionAnswer[];
  missing_requirements: string[];
  auto_promoted: boolean;
  reviewed_at?: string | null;
  review_attempts: number;
}

export type GraphEventType = 'NODE_SPAWNED' | 'EDGE_TRAVERSED' | 'DOD_PASSED' | 'DOD_FAILED' | 'HUMAN_GATE' | 'COMPLETED' | 'FAILED' | 'FALLBACK' | 'SWARM_POST';

export interface Task {
  task_id: string;
  title: string;
  description: string;
  status: TaskStatus;
  run_id?: string | null;
  milestones?: { milestone_id: string; title: string; status: string }[];
  readiness?: BacklogReadiness;
  backlog_review?: BacklogReview | null;
  auto_promote?: boolean;
  intake_thread_id?: string | null;
  project_id?: string | null;
  work_item_id?: string | null;
  work_item_type?: string;
  ref_code?: string | null;
  parent_id?: string | null;
  epic_ref?: string | null;
  sprint_id?: string | null;
  sprint_name?: string | null;
  requirement_refs?: string[];
  dependency_refs?: string[];
  blocking_reason?: string | null;
  pending_decision_count?: number;
  lifecycle_column?: string | null;
  development_authorized?: boolean;
}

export interface Agent {
  container_id: string;
  name: string;
  role: string;
  provider: string;
  model: string | null;
  cost_tier?: string;
  base_url?: string | null;
  strengths?: string[];
  skills?: string[];
  allowed_tools?: string[];
  allowed_write_paths?: string[];
  system_prompt?: string;
  active: boolean;
  [key: string]: unknown;
}

export interface PatchContainerRequest {
  active?: boolean;
  model?: string | null;
}

export interface PatchContainerResponse {
  status: string;
  container: Agent;
}

export interface BulkToggleContainersRequest {
  provider?: string | null;
  read_only?: boolean | null;
  active: boolean;
}

export interface BulkToggleContainersResponse {
  status: string;
  updated_count: number;
  containers: Agent[];
}

export type DiscoverySource = 'live' | 'curated' | 'fallback' | 'static';
export type ProviderCategory = 'llm' | 'tool' | 'local';
export type DiscoveryStatus = 'ok' | 'fallback' | 'unverified' | 'error';

export interface AvailableModel {
  provider_id: string;
  model_id: string;
  display_name?: string | null;
  model_developer?: string | null;
  model_developer_confidence?: DataConfidence;
  model_developer_source?: string | null;
  model_version?: string | null;
  model_version_confidence?: DataConfidence;
  execution_config?: string | null;
  execution_config_confidence?: DataConfidence;
  available: boolean;
  is_llm: boolean;
  context_window?: number;
  discovery_source?: DiscoverySource | string;
  last_checked?: string | null;
}

export interface Capability {
  provider: string;
  model_name: string;
  cost_tier: string;
  max_context_tokens: number;
  strengths: string[];
  weaknesses: string[];
  recommended_roles: string[];
  healthy: boolean;
  last_checked?: string | null;
  available?: boolean;
  service_provider?: string | null;
  display_name?: string | null;
  is_llm?: boolean;
  discovery_source?: DiscoverySource | string;
}

export interface GraphEventMetadata extends Record<string, unknown> {
  skills?: string[];
  allowed_mcp_tools?: string[];
}

export interface GraphEvent {
  event_id: string;
  timestamp: string;
  run_id: string;
  kanban_id: string;
  event_type: GraphEventType;
  source_node?: string | null;
  target_node: string;
  node_id?: string | null;
  summary?: string;
  provider: string;
  container_id?: string | null;
  label: string;
  metadata: GraphEventMetadata;
}

export type ProviderStatusKind = 'subscription_cli' | 'api_key' | 'local';
export type ProviderAuthStatus =
  | 'authenticated'
  | 'configured'
  | 'unauthenticated'
  | 'expired'
  | 'missing_binary'
  | 'unreachable'
  | 'error'
  | 'api_key_configured'
  | 'unconfigured';

export interface ProviderStatus {
  provider_id: string;
  display_name: string;
  kind: ProviderStatusKind | string;
  status: ProviderAuthStatus | string;
  detail: string;
  executable_path?: string | null;
  cli_version?: string | null;
  supports_login: boolean;
  supports_api_key: boolean;
  supports_base_url?: boolean;
  requires_api_key?: boolean;
  base_url?: string | null;
  category?: ProviderCategory | string;
  available_models?: AvailableModel[];
  available_model_count?: number;
  discovery_status?: DiscoveryStatus | string;
  discovery_error?: string | null;
  last_discovered_at?: string | null;
}

export interface ProviderLoginResponse {
  provider_id: string;
  status: string;
  message: string;
  requires_callback?: boolean;
  auth_url?: string | null;
  device_url?: string | null;
  device_code?: string | null;
  available_models?: AvailableModel[];
  provider_status?: ProviderStatus | null;
}

export interface ProviderCredentialResponse {
  status: string;
  provider: string;
  catalog_count: number;
  available_models?: AvailableModel[];
  available_model_count?: number;
  provider_status?: ProviderStatus | null;
}

export interface RefreshRegistryResponse {
  capabilities?: Capability[];
  providers?: ProviderStatus[];
  models?: AvailableModel[];
  [key: string]: unknown;
}

export interface ModelsResponse {
  models: AvailableModel[];
}

export interface SubscriptionUsage {
  provider: string;
  calls_3h: number;
  calls_24h: number;
  soft_limit_3h: number;
  soft_limit_24h: number;
  utilization_3h: number;
}

export interface DailyTrendPoint {
  date: string;
  cost_usd: number;
  calls: number;
}

export interface MeteredUsage {
  total_cost_usd: number;
  cost_7d_usd: number;
  total_calls: number;
  daily_trend: DailyTrendPoint[];
}

export interface DownshiftSuggestion {
  container_id: string;
  current_model: string;
  suggested_container_id: string;
  suggested_model: string;
  reason: string;
  estimated_savings_pct: number;
}

export interface UsageSummary {
  subscriptions: SubscriptionUsage[];
  metered: MeteredUsage;
  downshift_suggestions: DownshiftSuggestion[];
  total_events: number;
}

export interface RolodexEntry {
  container_id: string;
  provider: string;
  service_provider?: string;
  model: string | null;
  role: string;
  cost_tier: string;
  cost_rank: number;
  skills: string[];
  active: boolean;
  downshift_suggestion?: string | null;
  line: string;
}

export interface RolodexResponse {
  entries: RolodexEntry[];
  text: string;
}

export interface DownshiftResponse {
  status: string;
  container: Agent;
}

export type SkillSource = 'dagger_local' | 'skillforge' | 'workspace';

export interface SkillSummary {
  name: string;
  description: string;
  source: SkillSource | string;
  path: string;
  locations: string[];
  tags: string[];
  allowed_tools: string[];
  valid: boolean;
  validation_errors: string[];
}

export interface SkillsResponse {
  skills: SkillSummary[];
  count: number;
  sources: Record<string, number>;
}

export type CardLogChannel = 'dialogue' | 'stdout' | 'stderr' | 'command' | 'system';

export interface CardLogEntry {
  event_type?: 'CARD_LOG';
  log_id: string;
  kanban_id: string;
  run_id: string;
  milestone_id?: string | null;
  node_id: string;
  provider: string;
  channel: CardLogChannel;
  text: string;
  ts: string;
}

export interface CardLogsResponse {
  task_id: string;
  run_id: string | null;
  logs: CardLogEntry[];
}

export interface IntakeAttachment {
  attachment_id?: string;
  name: string;
  source: 'upload' | 'repo_file';
  mime_type: string;
  repo_path?: string | null;
  content_text?: string;
  byte_size?: number;
}

export interface ProposedTask {
  proposal_id: string;
  title: string;
  description: string;
  acceptance_criteria: string[];
  target_paths: string[];
  ready_hint: boolean;
  added_task_id?: string | null;
}

export interface QuestionAnswer {
  question: string;
  answer: string;
  answered_at?: string | null;
  related_task_id?: string | null;
  source_message_id?: string | null;
  source?: 'user' | 'pm_agent';
  evidence?: string | null;
}

export interface IntakeMessage {
  message_id: string;
  thread_id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  provider_id?: string | null;
  model?: string | null;
  selection_mode?: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL' | null;
  allow_fallback?: boolean;
  assignment_provenance?: Record<string, unknown>;
  attachments: IntakeAttachment[];
  proposed_tasks: ProposedTask[];
  open_questions?: string[];
  question_answers?: QuestionAnswer[];
  readiness_score?: number | null;
  related_task_id?: string | null;
  created_at: string;
}

export interface IntakeThread {
  thread_id: string;
  title: string;
  provider_id?: string | null;
  model?: string | null;
  selection_mode?: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL' | null;
  allow_fallback: boolean;
  grill_mode: boolean;
  created_at: string;
  updated_at: string;
}

export interface IntakeProviderModel {
  model_id: string;
  display_name?: string | null;
  available: boolean;
  is_llm: boolean;
}

export interface IntakeProviderOption {
  provider_id: string;
  display_name: string;
  status: string;
  active: boolean;
  default_model?: string | null;
  models: IntakeProviderModel[];
}

export interface IntakeProvidersResponse {
  providers: IntakeProviderOption[];
  default_provider_id: string | null;
  default_model: string | null;
}

export interface IntakeThreadsResponse {
  threads: IntakeThread[];
}

export interface IntakeThreadDetailResponse {
  thread: IntakeThread;
  messages: IntakeMessage[];
}

export interface IntakeSendMessageResponse {
  thread: IntakeThread;
  user_message: IntakeMessage;
  assistant_message: IntakeMessage;
  updated_tasks: Task[];
  updated_source_messages?: IntakeMessage[];
}

export interface IntakeCommitTasksResponse {
  tasks: Task[];
  message: IntakeMessage;
}

// --- Phase 9: Dynamic Orchestration & Resource Management ---

export type DataConfidence = 'verified' | 'estimated' | 'unknown';
export type DynamicProviderCategory = 'subscription_cli' | 'local_inference' | 'metered_api' | 'aggregator' | 'custom';
export type DynamicAuthStatus = 'authenticated' | 'unauthenticated' | 'expired' | 'unknown' | 'not_required';
export type SchedulingStrategy =
  | 'subscription_first'
  | 'local_first'
  | 'quality_first'
  | 'balanced'
  | 'cost_minimization'
  | 'latency_first';

export type FailoverReason =
  | 'usage_exhaustion'
  | 'provider_outage'
  | 'auth_expiration'
  | 'model_unavailable'
  | 'excessive_latency'
  | 'repeated_failure'
  | 'context_limit'
  | 'resource_constraint'
  | 'manual_override';

export interface DynamicDiscoveredModel {
  provider_id: string;
  model_id: string;
  display_name?: string | null;
  model_version: string;
  model_version_confidence: DataConfidence;
  execution_config: string;
  execution_config_confidence: DataConfidence;
  model_developer: string;
  model_developer_confidence: DataConfidence;
  model_developer_source: string;
  available: boolean;
  is_llm: boolean;
  context_window: number;
  supports_tools: boolean;
  supports_vision: boolean;
  cost_tier: string;
  estimated_cost_per_1k_tokens: number;
  discovery_source: string;
  last_checked: string;
}

export interface DynamicProviderDescriptor {
  provider_id: string;
  display_name: string;
  category: DynamicProviderCategory;
  cost_tier: string;
  auth_status: DynamicAuthStatus;
  enabled: boolean;
  healthy: boolean;
  base_url?: string | null;
  binary_path?: string | null;
  api_key_env?: string | null;
  models: DynamicDiscoveredModel[];
  metadata: Record<string, unknown>;
  updated_at: string;
}

export interface ModelCapabilityProfile {
  profile_key: string;
  provider_id: string;
  model_id: string;
  model_version: string;
  model_version_confidence: DataConfidence;
  execution_config: string;
  execution_config_confidence: DataConfidence;
  model_developer: string;
  model_developer_confidence: DataConfidence;
  model_developer_source: string;
  capabilities: Record<string, number>;
  source: string;
  confidence: DataConfidence;
  sample_count: number;
  context_window: number;
  supports_tools: boolean;
  supports_vision: boolean;
  cost_tier: string;
  estimated_cost_per_1k_tokens: number;
  updated_at: string;
}

export interface AllowancePool {
  pool_id: string;
  provider_id: string;
  account_id: string;
  window_type: 'rolling_5h' | 'daily' | 'monthly' | 'unlimited' | 'custom';
  total_units: number;
  used_units: number;
  reserved_units: number;
  unit_name: string;
  confidence: DataConfidence;
  reset_at?: string | null;
  updated_at: string;
}

export interface SpendingLimitConfig {
  config_id: string;
  scope_type: 'global' | 'project' | 'provider' | 'run';
  scope_id: string;
  max_usd_daily: number;
  max_usd_monthly: number;
  spent_usd_daily: number;
  spent_usd_monthly: number;
  hard_stop: boolean;
  updated_at: string;
}

export interface ProviderHealthSnapshot {
  provider_id: string;
  healthy: boolean;
  auth_status: DynamicAuthStatus;
  latency_ms: number;
  error_rate: number;
  consecutive_failures: number;
  last_error?: string | null;
  checked_at: string;
}

export interface ConsumptionForecast {
  pool_id: string;
  provider_id: string;
  burn_rate_per_hour: number;
  estimated_hours_remaining?: number | null;
  confidence: DataConfidence;
  generated_at: string;
}

export interface ResourceExhaustionWarning {
  warning_id: string;
  pool_id: string;
  provider_id: string;
  severity: 'info' | 'warning' | 'critical';
  message: string;
  remaining_ratio: number;
  created_at: string;
}

export interface ResourceOverview {
  pools: AllowancePool[];
  health_snapshots: ProviderHealthSnapshot[];
  warnings: ResourceExhaustionWarning[];
  forecasts: ConsumptionForecast[];
  generated_at: string;
}

export interface RolePolicy {
  role: string;
  required_capabilities: Record<string, number>;
  preferred_capabilities: Record<string, number>;
  preferred_providers: string[];
  preferred_models: string[];
  preferred_model_developers: string[];
  min_context_window: number;
  requires_tools: boolean;
  requires_vision: boolean;
  allowed_cost_tiers: string[];
  scheduling_strategy: SchedulingStrategy;
  max_concurrency: number;
  updated_at: string;
}

export interface FactorScore {
  factor: string;
  weight: number;
  raw_score: number;
  weighted_score: number;
  reason: string;
}

export interface AssignmentDecision {
  decision_id: string;
  request_id: string;
  run_id: string;
  task_id: string;
  role: string;
  responsibility: string;
  selection_mode: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL';
  requested_provider?: string | null;
  requested_model?: string | null;
  allow_fallback: boolean;
  assignment_rationale: string;
  selected_provider: string;
  selected_model: string;
  model_developer: string;
  model_developer_confidence: DataConfidence;
  model_developer_source: string;
  model_version: string;
  model_version_confidence: DataConfidence;
  execution_config: string;
  execution_config_confidence: DataConfidence;
  resource_pool_id: string;
  resource_pool_confidence: DataConfidence;
  profile_key: string;
  cost_tier: string;
  total_score: number;
  factor_scores: FactorScore[];
  fallback_candidates: string[];
  decided_at: string;
}

export interface AuthoritativeLease {
  lease_key: string;
  owner_id: string;
  fence_token: number;
  acquired_at: string;
  expires_at: string;
  metadata: Record<string, unknown>;
}

export interface FailoverEvent {
  event_id: string;
  run_id: string;
  task_id: string;
  from_provider: string;
  from_model: string;
  to_provider?: string | null;
  to_model?: string | null;
  reason: FailoverReason;
  error_detail: string;
  occurred_at: string;
}

export interface PerformanceSummary {
  profile_key: string;
  role: string;
  total_runs: number;
  success_count: number;
  success_rate: number;
  avg_latency_ms: number;
  avg_quality_score?: number | null;
  total_cost_usd: number;
}

export interface ProjectProviderPolicy {
  project_id: string;
  allowed_providers: string[];
  selection_mode: 'AUTOMATIC' | 'PROVIDER_PREFERENCE' | 'MANUAL';
  preferred_provider?: string | null;
  preferred_model?: string | null;
  allow_fallback: boolean;
  execution_trust_confirmed: boolean;
  blocked_providers: string[];
  allowed_cost_tiers: string[];
  paid_consumption_authorized: boolean;
  paid_authorized_by?: string | null;
  paid_max_usd: number;
  paid_reason?: string | null;
  data_classification_max: string;
  updated_at: string;
}

export interface GovernanceAuditEvent {
  event_id: string;
  project_id: string;
  actor: string;
  action: string;
  provider_id?: string | null;
  allowed: boolean;
  reason: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface FallbackAlert {
  id: string;
  run_id?: string;
  task_id?: string;
  milestone_id?: string;
  fallback_mode: 'dynamic_to_legacy' | 'provider_failover' | string;
  reason: string;
  previous_provider?: string;
  previous_model?: string;
  provider?: string;
  model?: string;
  timestamp: string;
}
