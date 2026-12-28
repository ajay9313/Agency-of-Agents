import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import {
  fmtShortDate,
  MILESTONE_STATUS_OPTIONS,
  priorityLabel,
  PROJECT_STATUS_OPTIONS,
  requestTypeLabel,
  roleLabel,
  statusLabel,
  statusTone,
} from "../labels";
import type { AgentRole, ProjectDetailData, User } from "../types";

interface Props {
  projectId: string;
  user: User;
  onBack: () => void;
}

type Tab = "tasks" | "requests" | "requirements" | "milestones" | "approvals" | "issues" | "files";

export function ProjectDetail({ projectId, user, onBack }: Props) {
  const [data, setData] = useState<ProjectDetailData | null>(null);
  const [roles, setRoles] = useState<AgentRole[]>([]);
  const [tab, setTab] = useState<Tab>("tasks");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [editName, setEditName] = useState("");
  const [editStatus, setEditStatus] = useState("CREATED");
  const [editDesc, setEditDesc] = useState("");
  const [editWorkspace, setEditWorkspace] = useState("");
  const [editRepo, setEditRepo] = useState("");

  const [taskRole, setTaskRole] = useState("PM");
  const [taskTitle, setTaskTitle] = useState("");
  const [taskInstr, setTaskInstr] = useState("");
  const [taskPriority, setTaskPriority] = useState(50);
  const [taskEnqueue, setTaskEnqueue] = useState(false);

  const [reqType, setReqType] = useState("FEATURE");
  const [reqContent, setReqContent] = useState("");

  const [rqCode, setRqCode] = useState("REQ-01");
  const [rqTitle, setRqTitle] = useState("");
  const [rqDesc, setRqDesc] = useState("");

  const [msTitle, setMsTitle] = useState("");
  const [msDate, setMsDate] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [detail, roleRes] = await Promise.all([api.getProject(projectId), api.roles()]);
      setData(detail);
      setRoles(roleRes.roles);
      setEditName(detail.project.name);
      setEditStatus(detail.project.status);
      setEditDesc(detail.project.description || "");
      setEditWorkspace(detail.project.workspace_path || "");
      setEditRepo(detail.project.repository_path || "");
    } catch {
      setError("Could not load this project.");
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function runAction(fn: () => Promise<unknown>, successMsg: string) {
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(successMsg);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? `Could not complete action (${err.code}).` : "Action failed.");
    }
  }

  async function handleProjectUpdate(e: FormEvent) {
    e.preventDefault();
    await runAction(
      () =>
        api.updateProject(projectId, {
          name: editName.trim(),
          status: editStatus,
          description: editDesc,
          workspace_path: editWorkspace.trim() || undefined,
          repository_path: editRepo.trim() || undefined,
        }),
      "Saved changes."
    );
  }

  async function handleCreateTask(e: FormEvent) {
    e.preventDefault();
    await runAction(async () => {
      await api.createTask(projectId, {
        assigned_role_code: taskRole,
        title: taskTitle.trim(),
        instruction: taskInstr.trim(),
        priority: taskPriority,
        enqueue_immediately: taskEnqueue,
      });
      setTaskTitle("");
      setTaskInstr("");
      setTaskEnqueue(false);
    }, "Task added.");
  }

  async function handleCreateRequest(e: FormEvent) {
    e.preventDefault();
    await runAction(async () => {
      await api.createRequest(projectId, { request_type: reqType, request_content: reqContent.trim() });
      setReqContent("");
    }, "Request saved.");
  }

  async function handleCreateReq(e: FormEvent) {
    e.preventDefault();
    await runAction(async () => {
      await api.createRequirement(projectId, {
        requirement_code: rqCode.trim(),
        title: rqTitle.trim(),
        description: rqDesc.trim(),
      });
      setRqTitle("");
      setRqDesc("");
    }, "Requirement saved.");
  }

  async function handleCreateMilestone(e: FormEvent) {
    e.preventDefault();
    await runAction(async () => {
      await api.createMilestone(projectId, {
        title: msTitle.trim(),
        target_date: msDate || undefined,
      });
      setMsTitle("");
      setMsDate("");
    }, "Milestone added.");
  }

  if (loading && !data) return <div className="card muted">Loading project...</div>;
  if (!data) return <div className="alert">{error || "Project not found."}</div>;

  const { project } = data;
  const openIssues = data.failures.filter((f) => ["PENDING_REVIEW", "UNDER_INVESTIGATION", "AUTHORIZED"].includes(f.status));

  return (
    <div>
      <div className="space-between" style={{ marginBottom: 14 }}>
        <div className="row">
          <button className="secondary small" onClick={onBack}>
            &larr; Projects
          </button>
          <h2 style={{ margin: 0, fontSize: 20 }}>{project.name}</h2>
          <span className={`badge ${statusTone(project.status)}`}>{statusLabel(project.status)}</span>
        </div>
        <button className="secondary small" onClick={() => void load()}>
          Refresh
        </button>
      </div>

      {error && <div className="alert">{error}</div>}
      {notice && <div className="alert info">{notice}</div>}

      <div className="card">
        <form onSubmit={handleProjectUpdate}>
          <div className="row" style={{ alignItems: "flex-end" }}>
            <div className="field" style={{ maxWidth: 260 }}>
              <label>Project name</label>
              <input value={editName} onChange={(e) => setEditName(e.target.value)} disabled={!user.is_admin} required minLength={2} />
            </div>
            <div className="field" style={{ maxWidth: 160 }}>
              <label>Status</label>
              <select value={editStatus} onChange={(e) => setEditStatus(e.target.value)} disabled={!user.is_admin}>
                {PROJECT_STATUS_OPTIONS.map((s) => (
                  <option key={s} value={s}>{statusLabel(s)}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>Summary</label>
              <input value={editDesc} onChange={(e) => setEditDesc(e.target.value)} disabled={!user.is_admin} placeholder="Short description" />
            </div>
            {user.is_admin && (
              <div style={{ marginBottom: 12 }}>
                <button type="submit">Save</button>
              </div>
            )}
          </div>

          <details className="disclosure">
            <summary>Technical details</summary>
            <div className="disclosure-body">
              <div className="row">
                <div className="field">
                  <label>Local folder path</label>
                  <input value={editWorkspace} onChange={(e) => setEditWorkspace(e.target.value)} disabled={!user.is_admin} placeholder="Not set" />
                </div>
                <div className="field">
                  <label>Repository URL</label>
                  <input value={editRepo} onChange={(e) => setEditRepo(e.target.value)} disabled={!user.is_admin} placeholder="Not set" />
                </div>
              </div>
              <div className="muted">
                ID: {project.project_id} &middot; Version: v{project.version}
              </div>
            </div>
          </details>
        </form>
      </div>

      <div className="tabs">
        {(
          [
            ["tasks", `Tasks (${data.tasks.length})`],
            ["requests", `Requests (${data.requests.length})`],
            ["requirements", `Requirements (${data.requirements.length})`],
            ["milestones", `Milestones (${data.milestones.length})`],
            ["approvals", `Approvals (${data.approvals.length})`],
            ["issues", `Issues (${openIssues.length})`],
            ["files", `Files (${data.artifacts.length})`],
          ] as [Tab, string][]
        ).map(([k, label]) => (
          <button key={k} className={`tab ${tab === k ? "active" : ""}`} onClick={() => setTab(k)}>
            {label}
          </button>
        ))}
      </div>

      {tab === "tasks" && (
        <div>
          {user.is_admin && (
            <form className="card" onSubmit={handleCreateTask}>
              <div className="row">
                <div className="field" style={{ maxWidth: 190 }}>
                  <label>Assign to</label>
                  <select value={taskRole} onChange={(e) => setTaskRole(e.target.value)}>
                    {roles.map((r) => (
                      <option key={r.role_code} value={r.role_code}>
                        {roleLabel(r.role_code, true)}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>Task title</label>
                  <input value={taskTitle} onChange={(e) => setTaskTitle(e.target.value)} required minLength={2} placeholder="What needs to be done?" />
                </div>
                <div className="field" style={{ maxWidth: 130 }}>
                  <label>Priority</label>
                  <select value={taskPriority} onChange={(e) => setTaskPriority(Number(e.target.value))}>
                    <option value={25}>Low</option>
                    <option value={50}>Normal</option>
                    <option value={75}>High</option>
                    <option value={100}>Urgent</option>
                  </select>
                </div>
              </div>
              <div className="field">
                <label>Instructions</label>
                <textarea value={taskInstr} onChange={(e) => setTaskInstr(e.target.value)} required minLength={3} placeholder="Describe the expected result..." />
              </div>
              <div className="space-between">
                <label className="row" style={{ margin: 0, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={taskEnqueue}
                    onChange={(e) => setTaskEnqueue(e.target.checked)}
                    style={{ width: "auto" }}
                  />
                  Start right away
                </label>
                <button type="submit">+ Add task</button>
              </div>
            </form>
          )}

          <div className="card">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Task</th>
                    <th>Assigned to</th>
                    <th>Status</th>
                    <th>Priority</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {data.tasks.map((t) => (
                    <tr key={t.task_id}>
                      <td>
                        <div>{t.title}</div>
                        {t.waiting_reason && <div className="muted">{t.waiting_reason}</div>}
                      </td>
                      <td title={t.assigned_role_code}>{roleLabel(t.assigned_role_code)}</td>
                      <td><span className={`badge ${statusTone(t.status)}`}>{statusLabel(t.status)}</span></td>
                      <td className="muted">{priorityLabel(t.priority)}</td>
                      <td>
                        <div className="row">
                          {user.is_admin && ["FAILED", "TIMED_OUT", "REJECTED", "BLOCKED"].includes(t.status) && (
                            <button
                              className="secondary small"
                              onClick={() => {
                                const r = window.prompt("Note for retrying this task:", "Retrying");
                                if (r) void runAction(() => api.retryTask(t.task_id, r, 0), "Task queued to retry.");
                              }}
                            >
                              Retry
                            </button>
                          )}
                          {user.is_admin && !["COMPLETED", "CANCELLED"].includes(t.status) && (
                            <button
                              className="danger small"
                              onClick={() => {
                                const r = window.prompt("Reason for cancelling:", "No longer needed");
                                if (r) void runAction(() => api.cancelTask(t.task_id, r, false), "Task cancelled.");
                              }}
                            >
                              Cancel
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                  {data.tasks.length === 0 && (
                    <tr><td colSpan={5} className="muted">No tasks yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {tab === "requests" && (
        <div>
          <form className="card" onSubmit={handleCreateRequest}>
            <div className="row" style={{ alignItems: "flex-end" }}>
              <div className="field" style={{ maxWidth: 160 }}>
                <label>Type</label>
                <select value={reqType} onChange={(e) => setReqType(e.target.value)}>
                  {["FEATURE", "BUGFIX", "REFACTOR", "SECURITY", "INFRA", "RESEARCH", "GENERAL"].map((t) => (
                    <option key={t} value={t}>{requestTypeLabel(t)}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Request</label>
                <input value={reqContent} onChange={(e) => setReqContent(e.target.value)} required minLength={3} placeholder="What should be added or fixed?" />
              </div>
              <div style={{ marginBottom: 12 }}>
                <button type="submit">+ Add request</button>
              </div>
            </div>
          </form>
          <div className="card">
            <table>
              <thead><tr><th>Type</th><th>Request</th><th>Status</th></tr></thead>
              <tbody>
                {data.requests.map((r) => (
                  <tr key={r.request_id}>
                    <td>{requestTypeLabel(r.request_type)}</td>
                    <td>{r.request_content}</td>
                    <td><span className={`badge ${statusTone(r.status)}`}>{statusLabel(r.status)}</span></td>
                  </tr>
                ))}
                {data.requests.length === 0 && <tr><td colSpan={3} className="muted">No requests yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "requirements" && (
        <div>
          {user.is_admin && (
            <form className="card" onSubmit={handleCreateReq}>
              <div className="row">
                <div className="field" style={{ maxWidth: 140 }}>
                  <label>Code</label>
                  <input value={rqCode} onChange={(e) => setRqCode(e.target.value)} required />
                </div>
                <div className="field">
                  <label>Title</label>
                  <input value={rqTitle} onChange={(e) => setRqTitle(e.target.value)} required />
                </div>
              </div>
              <div className="field">
                <label>Details</label>
                <textarea value={rqDesc} onChange={(e) => setRqDesc(e.target.value)} required />
              </div>
              <button type="submit">+ Add requirement</button>
            </form>
          )}
          <div className="card">
            <table>
              <thead><tr><th>Title</th><th>Details</th><th>Status</th></tr></thead>
              <tbody>
                {data.requirements.map((r) => (
                  <tr key={r.requirement_id}>
                    <td>
                      <div><strong>{r.title}</strong></div>
                      <div className="muted">{r.requirement_code} &middot; v{r.version}</div>
                    </td>
                    <td>{r.description}</td>
                    <td><span className={`badge ${statusTone(r.status)}`}>{statusLabel(r.status)}</span></td>
                  </tr>
                ))}
                {data.requirements.length === 0 && <tr><td colSpan={3} className="muted">No requirements yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "milestones" && (
        <div>
          {user.is_admin && (
            <form className="card" onSubmit={handleCreateMilestone}>
              <div className="row" style={{ alignItems: "flex-end" }}>
                <div className="field">
                  <label>Milestone</label>
                  <input value={msTitle} onChange={(e) => setMsTitle(e.target.value)} required placeholder="e.g. First working release" />
                </div>
                <div className="field" style={{ maxWidth: 180 }}>
                  <label>Due date</label>
                  <input type="date" value={msDate} onChange={(e) => setMsDate(e.target.value)} />
                </div>
                <div style={{ marginBottom: 12 }}>
                  <button type="submit">+ Add milestone</button>
                </div>
              </div>
            </form>
          )}
          <div className="card">
            <table>
              <thead><tr><th>Milestone</th><th>Due</th><th>Status</th></tr></thead>
              <tbody>
                {data.milestones.map((m) => (
                  <tr key={m.milestone_id}>
                    <td>{m.title}</td>
                    <td className="muted">{fmtShortDate(m.target_date)}</td>
                    <td>
                      {user.is_admin ? (
                        <select
                          value={m.status}
                          onChange={(e) => void runAction(() => api.updateMilestone(m.milestone_id, e.target.value), "Milestone updated.")}
                          style={{ maxWidth: 145 }}
                        >
                          {MILESTONE_STATUS_OPTIONS.map((s) => (
                            <option key={s} value={s}>{statusLabel(s)}</option>
                          ))}
                        </select>
                      ) : (
                        <span className={`badge ${statusTone(m.status)}`}>{statusLabel(m.status)}</span>
                      )}
                    </td>
                  </tr>
                ))}
                {data.milestones.length === 0 && <tr><td colSpan={3} className="muted">No milestones yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "approvals" && (
        <div className="card">
          <table>
            <thead><tr><th>Item</th><th>Task</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              {data.approvals.map((a) => (
                <tr key={a.approval_id}>
                  <td>
                    <div>{a.operation_key}</div>
                    <div className="muted">v{a.target_version}</div>
                  </td>
                  <td>{a.task_title || "?"}</td>
                  <td><span className={`badge ${statusTone(a.status)}`}>{statusLabel(a.status)}</span></td>
                  <td>
                    {user.is_admin && a.status === "PENDING" && (
                      <div className="row">
                        <button
                          className="ok small"
                          onClick={() => {
                            const r = window.prompt("Approval note:", "Approved");
                            if (r) void runAction(() => api.decideApproval(a.approval_id, "APPROVED", r), "Approved.");
                          }}
                        >
                          Approve
                        </button>
                        <button
                          className="danger small"
                          onClick={() => {
                            const r = window.prompt("Reason for declining:", "Needs changes");
                            if (r) void runAction(() => api.decideApproval(a.approval_id, "REJECTED", r), "Declined.");
                          }}
                        >
                          Decline
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {data.approvals.length === 0 && <tr><td colSpan={4} className="muted">No approvals for this project.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "issues" && (
        <div className="card">
          <table>
            <thead><tr><th>Task</th><th>Problem</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              {data.failures.map((f) => (
                <tr key={f.failure_id}>
                  <td>
                    <div>{f.task_title}</div>
                    <div className="muted" title={f.assigned_role_code}>{roleLabel(f.assigned_role_code)}</div>
                  </td>
                  <td>
                    <div>{f.error_message || f.error_code}</div>
                  </td>
                  <td><span className={`badge ${statusTone(f.status)}`}>{statusLabel(f.status)}</span></td>
                  <td>
                    {user.is_admin && ["PENDING_REVIEW", "UNDER_INVESTIGATION", "AUTHORIZED"].includes(f.status) && (
                      <div className="row">
                        <button
                          className="secondary small"
                          onClick={() => {
                            const r = window.prompt("Note for retrying:", "Retrying");
                            if (r) void runAction(() => api.retryTask(f.task_id, r, 0), "Task queued to retry.");
                          }}
                        >
                          Retry
                        </button>
                        <button
                          className="danger small"
                          onClick={() => {
                            const r = window.prompt("Reason for closing:", "Resolved");
                            if (r) void runAction(() => api.closeFailure(f.failure_id, r), "Issue closed.");
                          }}
                        >
                          Close
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {data.failures.length === 0 && <tr><td colSpan={4} className="muted">No issues recorded.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "files" && (
        <div className="card">
          <table>
            <thead><tr><th>File</th><th>Created by</th><th>Status</th></tr></thead>
            <tbody>
              {data.artifacts.map((a) => (
                <tr key={a.artifact_id}>
                  <td>
                    <div><strong>{a.name}</strong> <span className="muted">v{a.version}</span></div>
                    <div className="muted">{a.relative_path}</div>
                  </td>
                  <td title={a.created_by}>{roleLabel(a.created_by)}</td>
                  <td><span className={`badge ${statusTone(a.validation_status)}`}>{statusLabel(a.validation_status)}</span></td>
                </tr>
              ))}
              {data.artifacts.length === 0 && <tr><td colSpan={3} className="muted">No files yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
