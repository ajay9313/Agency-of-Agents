export interface User {
  user_id: string;
  username: string;
  is_admin: boolean;
}

export interface AuthSession {
  access_token: string;
  session_id: string;
  expires_at: string;
  user: User;
}

export interface AgentRole {
  role_code: string;
  role_type: string;
  workflow_code: string;
  parent_role_code: string | null;
  is_enabled: boolean;
}

export interface SlotItem {
  slot_id: string;
  kind: string;
  enabled: boolean;
  execution_id: string | null;
  lease_epoch: number | null;
  claimed_at: string | null;
}

export interface OpenExecutionItem {
  execution_id: string;
  project_id: string;
  task_id: string;
  role_code: string;
  attempt: number;
  owner_id: string;
  lease_epoch: number;
  state: string;
  heartbeat_at: string;
  expires_at: string;
  created_at: string;
  task_status: string;
  waiting_reason: string | null;
  task_title: string;
  workflow_code: string | null;
  agent_execution_id: string | null;
  open_llm_requests: number;
  open_operations: number;
}

export interface SystemStatus {
  service: string;
  status: string;
  dispatch_enabled: boolean;
  project_count: number;
  open_leases: number;
  pending_approvals: number;
  open_failures: number;
  slots?: SlotItem[];
  leases?: OpenExecutionItem[];
}

export interface ProjectSummary {
  project_id: string;
  name: string;
  description: string | null;
  status: "CREATED" | "ACTIVE" | "PAUSED" | "COMPLETED" | "ARCHIVED";
  workspace_path: string | null;
  repository_path: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  total_tasks: number;
  completed_tasks: number;
  active_tasks: number;
  attention_tasks: number;
  pending_approvals: number;
  open_failures: number;
  request_count: number;
  milestone_count: number;
  artifact_count: number;
}

export interface TaskItem {
  task_id: string;
  project_id: string;
  project_name?: string;
  request_id: string | null;
  parent_task_id: string | null;
  assigned_role_code: string;
  title: string;
  instruction: string;
  priority: number;
  status: string;
  waiting_reason: string | null;
  deadline_at?: string | null;
  created_at: string;
  updated_at?: string;
  completed_at: string | null;
  active_execution_id?: string | null;
  active_lease_epoch?: number | null;
  active_lease_state?: string | null;
  latest_execution_id?: string | null;
  latest_lease_epoch?: number | null;
  latest_lease_state?: string | null;
  latest_attempt?: number | null;
  latest_owner_id?: string | null;
  latest_heartbeat_at?: string | null;
  latest_expires_at?: string | null;
  latest_released_at?: string | null;
  open_failures?: number;
  pending_approvals?: number;
}

export interface TaskLeaseRecord {
  execution_id: string;
  role_code: string;
  attempt: number;
  owner_id: string;
  lease_epoch: number;
  state: string;
  heartbeat_at: string;
  expires_at: string;
  created_at: string;
  released_at: string | null;
}

export interface TaskHistoryData {
  task: TaskItem & {
    correlation_id?: string;
    acceptance_criteria?: string | null;
    next_eligible_at?: string | null;
    version?: number;
  };
  state_history: Record<string, unknown>[];
  leases: TaskLeaseRecord[];
  approvals: ApprovalItem[];
  errors: ErrorLogItem[];
}

export interface ProjectRequestItem {
  request_id: string;
  project_id: string;
  request_type: string;
  request_content: string;
  source_channel: string;
  status: string;
  created_at: string;
}

export interface RequirementItem {
  requirement_id: string;
  requirement_code: string;
  title: string;
  description: string;
  acceptance_criteria: string | null;
  status: string;
  version: number;
  created_at: string;
}

export interface MilestoneItem {
  milestone_id: string;
  title: string;
  description: string | null;
  target_date: string | null;
  status: "PENDING" | "IN_PROGRESS" | "COMPLETED" | "CANCELLED";
  completed_at: string | null;
}

export interface ArtifactItem {
  artifact_id: string;
  task_id: string | null;
  artifact_type: string;
  name: string;
  relative_path: string;
  file_size_bytes: number;
  version: number;
  validation_status: string;
  created_by: string;
  created_at: string;
}

export interface ApprovalItem {
  approval_id: string;
  project_id: string;
  project_name?: string | null;
  task_id: string | null;
  gate_code: string;
  operation_key: string;
  target_version: string;
  target_hash?: string;
  requested_by?: string | null;
  requested_by_username?: string | null;
  reviewer_id?: string | null;
  reviewer_username?: string | null;
  status: string;
  decision_reason: string | null;
  created_at: string;
  decided_at?: string | null;
  expires_at: string;
  consumed_at?: string | null;
  task_status?: string | null;
  task_title: string | null;
  assigned_role_code: string | null;
}

export interface FailureItem {
  failure_id: string;
  project_id: string;
  task_id: string;
  execution_id: string;
  error_code: string;
  error_message: string;
  status: string;
  redrive_count: number;
  created_at: string;
  task_status: string;
  assigned_role_code: string;
  task_title: string;
  attempt: number;
}

export interface AuditLogItem {
  audit_id: string;
  project_id: string | null;
  project_name: string | null;
  user_id: string | null;
  username: string | null;
  role_code: string | null;
  correlation_id: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  outcome: string;
  details: Record<string, unknown> | null;
  created_at: string;
}

export interface ErrorLogItem {
  error_id: string;
  project_id: string | null;
  project_name: string | null;
  task_id: string | null;
  task_title: string | null;
  assigned_role_code: string | null;
  execution_id: string | null;
  correlation_id: string | null;
  error_code: string;
  error_category: string;
  error_message: string;
  retryable: boolean;
  evidence: Record<string, unknown> | null;
  root_cause: string | null;
  corrective_action: string | null;
  source_workflow_id: string | null;
  source_execution_id: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface ReportSummaryData {
  generated_at: string;
  window_days: number;
  project_id: string | null;
  totals: {
    projects: number;
    tasks: number;
    completed_tasks: number;
    active_tasks: number;
    attention_tasks: number;
    cancelled_tasks: number;
    pending_approvals: number;
    approved_approvals: number;
    rejected_approvals: number;
    open_failures: number;
    total_errors: number;
    unresolved_errors: number;
    audit_events: number;
    artifacts: number;
  };
  tasks_by_status: { status: string; count: number }[];
  tasks_by_role: { role_code: string; total: number; completed: number; active: number; attention: number }[];
  approvals_by_gate: {
    gate_code: string;
    total: number;
    pending: number;
    approved: number;
    rejected: number;
    expired_or_revoked: number;
  }[];
  errors_by_category: { error_category: string; error_code: string; count: number; unresolved: number }[];
  project_health: ProjectSummary[];
  daily_activity: {
    day: string;
    tasks_created: number;
    tasks_completed: number;
    errors_logged: number;
    audit_events: number;
  }[];
}

export interface ProjectDetailData {
  project: {
    project_id: string;
    name: string;
    description: string | null;
    status: "CREATED" | "ACTIVE" | "PAUSED" | "COMPLETED" | "ARCHIVED";
    workspace_path: string | null;
    repository_path: string | null;
    version: number;
    created_at: string;
    updated_at: string;
  };
  tasks: TaskItem[];
  requests: ProjectRequestItem[];
  requirements: RequirementItem[];
  milestones: MilestoneItem[];
  artifacts: ArtifactItem[];
  approvals: ApprovalItem[];
  failures: FailureItem[];
}
