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

export interface SystemStatus {
  service: string;
  status: string;
  dispatch_enabled: boolean;
  project_count: number;
  open_leases: number;
  pending_approvals: number;
  open_failures: number;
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
  request_id: string | null;
  parent_task_id: string | null;
  assigned_role_code: string;
  title: string;
  instruction: string;
  priority: number;
  status: string;
  waiting_reason: string | null;
  created_at: string;
  completed_at: string | null;
  active_execution_id: string | null;
  active_lease_epoch: number | null;
  active_lease_state: string | null;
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
  task_id: string | null;
  gate_code: string;
  operation_key: string;
  target_version: string;
  status: string;
  decision_reason: string | null;
  created_at: string;
  expires_at: string;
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
