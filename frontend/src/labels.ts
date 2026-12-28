export type Tone = "ok" | "info" | "warn" | "danger" | "neutral";

const STATUS_LABELS: Record<string, string> = {
  ALL: "All statuses",
  CREATED: "New",
  ACTIVE: "Active",
  PAUSED: "Paused",
  COMPLETED: "Done",
  ARCHIVED: "Archived",
  PENDING: "Queued",
  ASSIGNED: "Assigned",
  IN_PROGRESS: "In progress",
  VALIDATING: "Checking",
  UNDER_REVIEW: "In review",
  BLOCKED: "Blocked",
  FAILED: "Failed",
  TIMED_OUT: "Timed out",
  REJECTED: "Declined",
  CANCELLED: "Cancelled",
  PENDING_REVIEW: "Needs review",
  UNDER_INVESTIGATION: "Investigating",
  AUTHORIZED: "Queued to retry",
  APPROVED: "Approved",
  CONSUMED: "Used",
  EXPIRED: "Expired",
  REVOKED: "Revoked",
  DRAFT: "Draft",
  VALIDATED: "Ready",
  RUNNING: "Running",
  STOPPING: "Stopping",
  RELEASED: "Finished",
};

const ROLE_PREFIX_LABELS: Record<string, string> = {
  PM: "Project Manager",
  ARCH: "Architect",
  SYS: "Systems",
  FE: "Frontend",
  BE: "Backend",
  FS: "Full Stack",
  MOB: "Mobile",
  DEVOPS: "DevOps",
  CLOUD: "Cloud",
  DBA: "Database",
  DB: "Database",
  QA: "QA",
  TEST: "Testing",
  SEC: "Security",
  RCA: "Diagnostics",
  UI: "Design",
  UX: "Design",
  DOC: "Docs",
  DOCS: "Docs",
  ML: "ML",
  AI: "AI",
  DATA: "Data",
  API: "API",
  MASTER: "Coordinator",
  ORCH: "Coordinator",
};

const ACTION_LABELS: Record<string, string> = {
  LOGIN_SUCCEEDED: "Signed in",
  LOGIN_FAILED: "Sign-in failed",
  LOGOUT: "Signed out",
  PROJECT_CREATED: "Created project",
  PROJECT_UPDATED: "Updated project",
  PROJECT_REQUEST_CREATED: "Added request",
  REQUIREMENT_CREATED: "Added requirement",
  MILESTONE_CREATED: "Added milestone",
  MILESTONE_UPDATED: "Updated milestone",
  TASK_CREATED: "Created task",
  TASK_CANCEL_REQUESTED: "Requested cancellation",
  TASK_RETRY_AUTHORIZED: "Queued retry",
  APPROVAL_REQUESTED: "Requested approval",
  APPROVAL_APPROVED: "Approved item",
  APPROVAL_REJECTED: "Declined item",
  APPROVAL_REVOKED: "Revoked approval",
  APPROVAL_CONSUMED: "Used approval",
  DISPATCH_ENABLED: "Resumed system",
  DISPATCH_DISABLED: "Paused system",
};

const RESOURCE_LABELS: Record<string, string> = {
  ALL: "All items",
  PROJECT: "Project",
  REQUEST: "Request",
  REQUIREMENT: "Requirement",
  MILESTONE: "Milestone",
  TASK: "Task",
  APPROVAL: "Approval",
  EXECUTION: "Run",
  FAILURE: "Issue",
  SESSION: "Session",
  USER: "Account",
};

export const PROJECT_STATUS_OPTIONS = ["CREATED", "ACTIVE", "PAUSED", "COMPLETED", "ARCHIVED"] as const;
export const TASK_STATUS_OPTIONS = [
  "CREATED",
  "PENDING",
  "ASSIGNED",
  "IN_PROGRESS",
  "VALIDATING",
  "UNDER_REVIEW",
  "COMPLETED",
  "BLOCKED",
  "FAILED",
  "TIMED_OUT",
  "REJECTED",
  "CANCELLED",
] as const;
export const APPROVAL_STATUS_OPTIONS = ["PENDING", "APPROVED", "CONSUMED", "REJECTED", "EXPIRED", "REVOKED"] as const;
export const MILESTONE_STATUS_OPTIONS = ["PENDING", "IN_PROGRESS", "COMPLETED", "CANCELLED"] as const;
export const RESOURCE_TYPE_OPTIONS = [
  "ALL",
  "PROJECT",
  "REQUEST",
  "REQUIREMENT",
  "MILESTONE",
  "TASK",
  "APPROVAL",
  "EXECUTION",
  "FAILURE",
  "SESSION",
  "USER",
] as const;

export function humanizeCode(raw: string | null | undefined): string {
  if (!raw) return "?";
  const clean = raw.trim().replace(/[_-]+/g, " ").toLowerCase();
  return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : "?";
}

export function statusLabel(status: string | null | undefined): string {
  if (!status) return "?";
  const key = status.trim().toUpperCase();
  return STATUS_LABELS[key] || humanizeCode(key);
}

export function statusTone(status: string | null | undefined): Tone {
  const key = (status || "").trim().toUpperCase();
  if (["ACTIVE", "COMPLETED", "APPROVED", "CONSUMED", "VALIDATED", "RELEASED", "ALLOWED"].includes(key)) {
    return "ok";
  }
  if (["CREATED", "PENDING", "ASSIGNED", "IN_PROGRESS", "VALIDATING", "UNDER_REVIEW", "RUNNING", "AUTHORIZED"].includes(key)) {
    return "info";
  }
  if (["PAUSED", "BLOCKED", "PENDING_REVIEW", "UNDER_INVESTIGATION", "STOPPING", "EXPIRED"].includes(key)) {
    return "warn";
  }
  if (["FAILED", "TIMED_OUT", "REJECTED", "CANCELLED", "ARCHIVED", "REVOKED", "DENIED"].includes(key)) {
    return "danger";
  }
  return "neutral";
}

export function roleLabel(code: string | null | undefined, withNumber = false): string {
  if (!code) return "Unassigned";
  const upper = code.trim().toUpperCase();
  const match = upper.match(/^([A-Z]+)-(\d+)$/);
  const prefix = match ? match[1] : upper;
  const num = match ? String(Number(match[2])) : null;
  const base = ROLE_PREFIX_LABELS[prefix] || humanizeCode(prefix);
  return withNumber && num ? `${base} ${num}` : base;
}

export function priorityLabel(priority: number): string {
  if (priority >= 100) return "Urgent";
  if (priority >= 75) return "High";
  if (priority >= 50) return "Normal";
  return "Low";
}

export function gateLabel(code: string | null | undefined): string {
  if (!code) return "Gate";
  const match = code.trim().toUpperCase().match(/^AG0*(\d+)$/);
  return match ? `Gate ${match[1]}` : humanizeCode(code);
}

export function actionLabel(action: string | null | undefined): string {
  if (!action) return "Activity";
  const key = action.trim().toUpperCase();
  return ACTION_LABELS[key] || humanizeCode(key);
}

export function resourceLabel(resourceType: string | null | undefined): string {
  if (!resourceType) return "Item";
  const key = resourceType.trim().toUpperCase();
  return RESOURCE_LABELS[key] || humanizeCode(key);
}

export function outcomeLabel(outcome: string | null | undefined): string {
  const key = (outcome || "").trim().toUpperCase();
  if (key === "ALLOWED") return "OK";
  if (key === "DENIED") return "Blocked";
  return humanizeCode(key);
}

export function requestTypeLabel(reqType: string | null | undefined): string {
  const key = (reqType || "").trim().toUpperCase();
  if (key === "BUGFIX") return "Bug fix";
  if (key === "INFRA") return "Setup";
  return humanizeCode(key);
}

export function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "?";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtShortDate(iso: string | null | undefined): string {
  if (!iso) return "?";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}
