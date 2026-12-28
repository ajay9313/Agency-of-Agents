import type {
  AgentRole,
  AuthSession,
  ProjectDetailData,
  ProjectSummary,
  SystemStatus,
  User,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") || "http://127.0.0.1:8002";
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
  login: (username: string, password: string) =>
    request<AuthSession>("/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password, ttl_hours: 12 }),
    }),
  me: () => request<{ session_id: string; expires_at: string; user: User }>("/v1/auth/me"),
  logout: () => request<{ status: string }>("/v1/auth/logout", { method: "POST" }),

  status: () => request<SystemStatus>("/v1/status"),
  setDispatch: (enabled: boolean, reason: string) =>
    request("/v1/dispatch", { method: "POST", body: JSON.stringify({ enabled, reason }) }),
  roles: () => request<{ count: number; roles: AgentRole[] }>("/v1/roles"),

  listProjects: (params?: { status?: string; search?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status && params.status !== "ALL") qs.set("status", params.status);
    if (params?.search?.trim()) qs.set("search", params.search.trim());
    const q = qs.toString();
    return request<{ count: number; projects: ProjectSummary[] }>(`/v1/projects${q ? `?${q}` : ""}`);
  },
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

  decideApproval: (approvalId: string, decision: "APPROVED" | "REJECTED", reason: string) =>
    request(`/v1/approvals/${approvalId}/decide`, {
      method: "POST",
      body: JSON.stringify({ decision, reason }),
    }),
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
  closeFailure: (failureId: string, reason: string) =>
    request(`/v1/failures/${failureId}/close`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
};
