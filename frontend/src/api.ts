import type {
  AgentRole,
  ApprovalItem,
  AuditLogItem,
  AuthSession,
  ErrorLogItem,
  OpenExecutionItem,
  ProjectDetailData,
  ProjectSummary,
  ReportSummaryData,
  SystemStatus,
  TaskHistoryData,
  TaskItem,
  User,
} from "./types";

const API_BASE =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ||
  (window.location.port === "5173" || window.location.port === "4173" ? "http://127.0.0.1:8002" : "");
const TOKEN_KEY = "agency_access_token";

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message?: string) {
    super(message || code);
    this.status = status;
    this.code = code;
  }
}

export function getStoredToken(): string | null {
  return sessionStorage.getItem(TOKEN_KEY);
}

export function setStoredToken(token: string | null): void {
  if (token) {
    sessionStorage.setItem(TOKEN_KEY, token);
  } else {
    sessionStorage.removeItem(TOKEN_KEY);
  }
}

function buildQuery(params?: Record<string, string | number | boolean | undefined | null>): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "" || v === "ALL") continue;
    qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : "";
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(init.body ? { "Content-Type": "application/json" } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...((init.headers as Record<string, string>) || {}),
  };

  const res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  const text = await res.text();
  const data = text ? JSON.parse(text) : {};

  if (!res.ok) {
    const code = data?.detail?.error_code || (typeof data?.detail === "string" ? data.detail : `HTTP_${res.status}`);
    throw new ApiError(res.status, code);
  }
  return data as T;
}

export const api = {
  // Auth
  login: (username: string, password: string) =>
    request<AuthSession>("/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password, ttl_hours: 12 }),
    }),
  me: () => request<{ session_id: string; expires_at: string; user: User }>("/v1/auth/me"),
  logout: () => request<{ status: string }>("/v1/auth/logout", { method: "POST" }),

  // System & Roles
  status: () => request<SystemStatus>("/v1/status"),
  setDispatch: (enabled: boolean, reason: string) =>
    request("/v1/dispatch", { method: "POST", body: JSON.stringify({ enabled, reason }) }),
  roles: () => request<{ count: number; roles: AgentRole[] }>("/v1/roles"),

  // Projects
  listProjects: (params?: { status?: string; search?: string }) =>
    request<{ count: number; projects: ProjectSummary[] }>(`/v1/projects${buildQuery(params)}`),
  createProject: (body: { name: string; description?: string; workspace_path?: string; repository_path?: string }) =>
    request<{ project_id: string }>("/v1/projects", { method: "POST", body: JSON.stringify(body) }),
  getProject: (projectId: string) => request<ProjectDetailData>(`/v1/projects/${projectId}`),
  updateProject: (
    projectId: string,
    body: { name?: string; description?: string; status?: string; workspace_path?: string; repository_path?: string }
  ) => request(`/v1/projects/${projectId}`, { method: "PATCH", body: JSON.stringify(body) }),

  createRequest: (projectId: string, body: { request_type: string; request_content: string }) =>
    request(`/v1/projects/${projectId}/requests`, { method: "POST", body: JSON.stringify(body) }),
  createRequirement: (
    projectId: string,
    body: { requirement_code: string; title: string; description: string; acceptance_criteria?: string }
  ) => request(`/v1/projects/${projectId}/requirements`, { method: "POST", body: JSON.stringify(body) }),
  createMilestone: (projectId: string, body: { title: string; description?: string; target_date?: string }) =>
    request(`/v1/projects/${projectId}/milestones`, { method: "POST", body: JSON.stringify(body) }),
  updateMilestone: (milestoneId: string, status: string) =>
    request(`/v1/milestones/${milestoneId}`, { method: "PATCH", body: JSON.stringify({ status }) }),
  createTask: (
    projectId: string,
    body: { assigned_role_code: string; title: string; instruction: string; priority: number; enqueue_immediately: boolean }
  ) => request(`/v1/projects/${projectId}/tasks`, { method: "POST", body: JSON.stringify(body) }),

  // Global Task Monitoring & Recovery
  listTasks: (params?: { project_id?: string; status?: string; role_code?: string; search?: string; limit?: number }) =>
    request<{ count: number; tasks: TaskItem[] }>(`/v1/tasks${buildQuery(params)}`),
  getTaskHistory: (taskId: string) => request<TaskHistoryData>(`/v1/tasks/${taskId}/history`),
  openExecutions: () => request<{ count: number; executions: OpenExecutionItem[] }>("/v1/executions/open"),
  sweepLeases: () => request<Record<string, unknown>>("/v1/recovery/sweep", { method: "POST" }),
  recoverExecution: (executionId: string, leaseEpoch: number, evidenceRef: string) =>
    request(`/v1/recovery/executions/${executionId}/recover`, {
      method: "POST",
      body: JSON.stringify({
        lease_epoch: leaseEpoch,
        evidence_ref: evidenceRef,
        llm_resolution: "CONFIRMED_CONSUMED",
        op_resolution: "FAILED",
      }),
    }),
  enqueueRetries: () => request<Record<string, unknown>>("/v1/retries/enqueue", { method: "POST" }),
  retryTask: (taskId: string, reason: string, delaySeconds = 0) =>
    request(`/v1/tasks/${taskId}/retry`, {
      method: "POST",
      body: JSON.stringify({ reason, delay_seconds: delaySeconds }),
    }),
  cancelTask: (taskId: string, reason: string, cascade = false) =>
    request(`/v1/tasks/${taskId}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason, cascade_children: cascade }),
    }),
  finalizeCancel: (executionId: string, leaseEpoch: number, evidenceRef: string) =>
    request(`/v1/executions/${executionId}/cancel/finalize`, {
      method: "POST",
      body: JSON.stringify({ lease_epoch: leaseEpoch, evidence_ref: evidenceRef }),
    }),
  closeFailure: (failureId: string, reason: string) =>
    request(`/v1/failures/${failureId}/close`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  // Global Approvals Queue
  listApprovals: (params?: { status?: string; project_id?: string; task_id?: string; limit?: number }) =>
    request<{ count: number; approvals: ApprovalItem[] }>(`/v1/approvals${buildQuery(params)}`),
  requestApproval: (body: {
    project_id: string;
    task_id: string;
    gate_code: string;
    operation_key: string;
    target_version: string;
    target_hash: string;
    expires_in_minutes?: number;
  }) => request("/v1/approvals/request", { method: "POST", body: JSON.stringify(body) }),
  decideApproval: (approvalId: string, decision: "APPROVED" | "REJECTED", reason: string) =>
    request(`/v1/approvals/${approvalId}/decide`, {
      method: "POST",
      body: JSON.stringify({ decision, reason }),
    }),
  revokeApproval: (approvalId: string, reason: string) =>
    request(`/v1/approvals/${approvalId}/revoke`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  expireApprovals: () => request<Record<string, unknown>>("/v1/approvals/expire", { method: "POST" }),

  // Reports & Exports
  reportSummary: (params?: { project_id?: string; days?: number }) =>
    request<ReportSummaryData>(`/v1/reports/summary${buildQuery(params)}`),
  downloadExport: async (
    dataset: "projects" | "tasks" | "approvals" | "audit_logs" | "errors",
    format: "csv" | "json",
    projectId?: string
  ) => {
    const token = getStoredToken();
    const q = buildQuery({ dataset, format, project_id: projectId });
    const res = await fetch(`${API_BASE}/v1/reports/export${q}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) {
      throw new ApiError(res.status, `EXPORT_HTTP_${res.status}`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `agency-${dataset}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  // Logs
  listAuditLogs: (params?: {
    project_id?: string;
    action?: string;
    resource_type?: string;
    outcome?: string;
    search?: string;
    limit?: number;
  }) => request<{ count: number; logs: AuditLogItem[] }>(`/v1/logs/audit${buildQuery(params)}`),
  listErrorLogs: (params?: {
    project_id?: string;
    category?: string;
    unresolved_only?: boolean;
    search?: string;
    limit?: number;
  }) => request<{ count: number; errors: ErrorLogItem[] }>(`/v1/logs/errors${buildQuery(params)}`),
};
