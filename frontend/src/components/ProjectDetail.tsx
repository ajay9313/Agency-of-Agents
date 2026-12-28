import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { AgentRole, ProjectDetailData, User } from "../types";

interface Props {
  projectId: string;
  user: User;
  onBack: () => void;
}

type Tab = "tasks" | "requests" | "requirements" | "milestones" | "approvals" | "failures" | "artifacts";

export function ProjectDetail({ projectId, user, onBack }: Props) {
  const [data, setData] = useState<ProjectDetailData | null>(null);
  const [roles, setRoles] = useState<AgentRole[]>([]);
  const [tab, setTab] = useState<Tab>("tasks");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Project edit state
  const [editStatus, setEditStatus] = useState("CREATED");
  const [editDesc, setEditDesc] = useState("");

  // Create forms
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
      setEditStatus(detail.project.status);
      setEditDesc(detail.project.description || "");
    } catch (err) {
      setError(err instanceof ApiError ? `Load failed (${err.code})` : "Failed to load project.");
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
      setError(err instanceof ApiError ? `Action failed (${err.code})` : "Action failed.");
    }
  }

  async function handleProjectUpdate(e: FormEvent) {
    e.preventDefault();
    await runAction(
      () => api.updateProject(projectId, { status: editStatus, description: editDesc }),
      "Project updated."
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
    }, "Task created.");
  }

  async function handleCreateRequest(e: FormEvent) {
    e.preventDefault();
    await runAction(async () => {
      await api.createRequest(projectId, { request_type: reqType, request_content: reqContent.trim() });
      setReqContent("");
    }, "Project request recorded.");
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
    }, "Requirement added.");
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

  return (
    <div>
      <div className="space-between" style={{ marginBottom: 14 }}>
        <div className="row">
          <button className="secondary" onClick={onBack}>
            &larr; All Projects
          </button>
          <h2 style={{ margin: 0 }}>{project.name}</h2>
          <span className={`badge ${project.status}`}>{project.status}</span>
        </div>
        <button className="secondary" onClick={() => void load()}>
          Refresh
        </button>
      </div>

      {error && <div className="alert">{error}</div>}
      {notice && <div className="alert info">{notice}</div>}

      <div className="card">
        <form onSubmit={handleProjectUpdate} className="row" style={{ alignItems: "flex-end" }}>
          <div className="field" style={{ maxWidth: 180 }}>
            <label>Project Status</label>
            <select value={editStatus} onChange={(e) => setEditStatus(e.target.value)} disabled={!user.is_admin}>
              {["CREATED", "ACTIVE", "PAUSED", "COMPLETED", "ARCHIVED"].map((s) => (
                <option key={s} value={s}>{s}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label>Description</label>
            <input value={editDesc} onChange={(e) => setEditDesc(e.target.value)} disabled={!user.is_admin} />
          </div>
          {user.is_admin && (
            <div style={{ marginBottom: 12 }}>
              <button type="submit">Save Project</button>
            </div>
          )}
        </form>
        <div className="muted">
          ID: {project.project_id} &middot; Version: v{project.version}
          {project.workspace_path ? ` ? Workspace: ${project.workspace_path}` : ""}
        </div>
      </div>

      <div className="tabs">
        {(
          [
            ["tasks", `Tasks (${data.tasks.length})`],
            ["requests", `Requests (${data.requests.length})`],
            ["requirements", `Requirements (${data.requirements.length})`],
            ["milestones", `Milestones (${data.milestones.length})`],
            ["approvals", `Approvals (${data.approvals.length})`],
            ["failures", `Failures (${data.failures.length})`],
            ["artifacts", `Artifacts (${data.artifacts.length})`],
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
                <div className="field" style={{ maxWidth: 160 }}>
                  <label>Assigned Role</label>
                  <select value={taskRole} onChange={(e) => setTaskRole(e.target.value)}>
                    {roles.map((r) => (
                      <option key={r.role_code} value={r.role_code}>
                        {r.role_code} ({r.workflow_code})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>Task Title</label>
                  <input value={taskTitle} onChange={(e) => setTaskTitle(e.target.value)} required minLength={2} />
                </div>
                <div className="field" style={{ maxWidth: 130 }}>
                  <label>Priority</label>
                  <select value={taskPriority} onChange={(e) => setTaskPriority(Number(e.target.value))}>
                    <option value={25}>25 (Low)</option>
                    <option value={50}>50 (Normal)</option>
                    <option value={75}>75 (High)</option>
                    <option value={100}>100 (Critical)</option>
                  </select>
                </div>
              </div>
              <div className="field">
                <label>Instruction</label>
                <textarea value={taskInstr} onChange={(e) => setTaskInstr(e.target.value)} required minLength={3} />
              </div>
              <div className="space-between">
                <label className="row" style={{ margin: 0, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={taskEnqueue}
                    onChange={(e) => setTaskEnqueue(e.target.checked)}
                    style={{ width: "auto" }}
                  />
                  Enqueue immediately (PENDING)
                </label>
                <button type="submit">+ Create Task</button>
              </div>
            </form>
          )}

          <div className="card">
            <table>
              <thead>
                <tr>
                  <th>Role</th>
                  <th>Title</th>
                  <th>Status</th>
                  <th>Priority</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {data.tasks.map((t) => (
                  <tr key={t.task_id}>
                    <td><strong>{t.assigned_role_code}</strong></td>
                    <td>
                      <div>{t.title}</div>
                      {t.waiting_reason && <div className="muted">{t.waiting_reason}</div>}
                    </td>
                    <td><span className={`badge ${t.status}`}>{t.status}</span></td>
                    <td>{t.priority}</td>
                    <td>
                      <div className="row">
                        {user.is_admin && ["FAILED", "TIMED_OUT", "REJECTED", "BLOCKED"].includes(t.status) && (
                          <button
                            className="secondary"
                            onClick={() => {
                              const r = window.prompt("Retry reason:", "Operator retry from UI");
                              if (r) void runAction(() => api.retryTask(t.task_id, r, 0), "Task requeued for retry.");
                            }}
                          >
                            Retry
                          </button>
                        )}
                        {user.is_admin && !["COMPLETED", "CANCELLED"].includes(t.status) && (
                          <button
                            className="danger"
                            onClick={() => {
                              const r = window.prompt("Cancellation reason:", "Cancelled from UI");
                              if (r) void runAction(() => api.cancelTask(t.task_id, r, false), "Cancellation requested.");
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
      )}

      {tab === "requests" && (
        <div>
          <form className="card" onSubmit={handleCreateRequest}>
            <div className="row">
              <div className="field" style={{ maxWidth: 180 }}>
                <label>Request Type</label>
                <select value={reqType} onChange={(e) => setReqType(e.target.value)}>
                  {["FEATURE", "BUGFIX", "REFACTOR", "SECURITY", "INFRA", "RESEARCH", "GENERAL"].map((t) => (
                    <option key={t} value={t}>{t}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Request Content</label>
                <input value={reqContent} onChange={(e) => setReqContent(e.target.value)} required minLength={3} />
              </div>
              <div style={{ marginBottom: 12 }}>
                <button type="submit">+ Add Request</button>
              </div>
            </div>
          </form>
          <div className="card">
            <table>
              <thead><tr><th>Type</th><th>Content</th><th>Channel</th><th>Status</th></tr></thead>
              <tbody>
                {data.requests.map((r) => (
                  <tr key={r.request_id}>
                    <td><strong>{r.request_type}</strong></td>
                    <td>{r.request_content}</td>
                    <td className="muted">{r.source_channel}</td>
                    <td><span className={`badge ${r.status}`}>{r.status}</span></td>
                  </tr>
                ))}
                {data.requests.length === 0 && <tr><td colSpan={4} className="muted">No requests yet.</td></tr>}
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
                <label>Description</label>
                <textarea value={rqDesc} onChange={(e) => setRqDesc(e.target.value)} required />
              </div>
              <button type="submit">+ Add Requirement</button>
            </form>
          )}
          <div className="card">
            <table>
              <thead><tr><th>Code</th><th>Title</th><th>Description</th><th>Status</th></tr></thead>
              <tbody>
                {data.requirements.map((r) => (
                  <tr key={r.requirement_id}>
                    <td><strong>{r.requirement_code}</strong> v{r.version}</td>
                    <td>{r.title}</td>
                    <td>{r.description}</td>
                    <td><span className={`badge ${r.status}`}>{r.status}</span></td>
                  </tr>
                ))}
                {data.requirements.length === 0 && <tr><td colSpan={4} className="muted">No requirements yet.</td></tr>}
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
                  <label>Milestone Title</label>
                  <input value={msTitle} onChange={(e) => setMsTitle(e.target.value)} required />
                </div>
                <div className="field" style={{ maxWidth: 180 }}>
                  <label>Target Date</label>
                  <input type="date" value={msDate} onChange={(e) => setMsDate(e.target.value)} />
                </div>
                <div style={{ marginBottom: 12 }}>
                  <button type="submit">+ Add Milestone</button>
                </div>
              </div>
            </form>
          )}
          <div className="card">
            <table>
              <thead><tr><th>Title</th><th>Target Date</th><th>Status</th><th>Update</th></tr></thead>
              <tbody>
                {data.milestones.map((m) => (
                  <tr key={m.milestone_id}>
                    <td>{m.title}</td>
                    <td className="muted">{m.target_date || "?"}</td>
                    <td><span className={`badge ${m.status}`}>{m.status}</span></td>
                    <td>
                      {user.is_admin && (
                        <select
                          value={m.status}
                          onChange={(e) => void runAction(() => api.updateMilestone(m.milestone_id, e.target.value), "Milestone updated.")}
                          style={{ maxWidth: 150 }}
                        >
                          {["PENDING", "IN_PROGRESS", "COMPLETED", "CANCELLED"].map((s) => (
                            <option key={s} value={s}>{s}</option>
                          ))}
                        </select>
                      )}
                    </td>
                  </tr>
                ))}
                {data.milestones.length === 0 && <tr><td colSpan={4} className="muted">No milestones yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "approvals" && (
        <div className="card">
          <table>
            <thead><tr><th>Gate</th><th>Operation</th><th>Task</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              {data.approvals.map((a) => (
                <tr key={a.approval_id}>
                  <td><strong>{a.gate_code}</strong></td>
                  <td>{a.operation_key} <span className="muted">v{a.target_version}</span></td>
                  <td>{a.task_title || "?"}</td>
                  <td><span className={`badge ${a.status}`}>{a.status}</span></td>
                  <td>
                    {user.is_admin && a.status === "PENDING" && (
                      <div className="row">
                        <button
                          className="ok"
                          onClick={() => {
                            const r = window.prompt("Approval reason:", "Approved via UI");
                            if (r) void runAction(() => api.decideApproval(a.approval_id, "APPROVED", r), "Approval granted.");
                          }}
                        >
                          Approve
                        </button>
                        <button
                          className="danger"
                          onClick={() => {
                            const r = window.prompt("Rejection reason:", "Rejected via UI");
                            if (r) void runAction(() => api.decideApproval(a.approval_id, "REJECTED", r), "Approval rejected.");
                          }}
                        >
                          Reject
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {data.approvals.length === 0 && <tr><td colSpan={5} className="muted">No approval gates for this project.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "failures" && (
        <div className="card">
          <table>
            <thead><tr><th>Role</th><th>Task</th><th>Error</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              {data.failures.map((f) => (
                <tr key={f.failure_id}>
                  <td><strong>{f.assigned_role_code}</strong></td>
                  <td>{f.task_title}</td>
                  <td>
                    <div>{f.error_code}</div>
                    <div className="muted">{f.error_message}</div>
                  </td>
                  <td><span className={`badge ${f.status}`}>{f.status}</span></td>
                  <td>
                    {user.is_admin && ["PENDING_REVIEW", "UNDER_INVESTIGATION", "AUTHORIZED"].includes(f.status) && (
                      <div className="row">
                        <button
                          className="secondary"
                          onClick={() => {
                            const r = window.prompt("Retry reason:", "Retrying after review");
                            if (r) void runAction(() => api.retryTask(f.task_id, r, 0), "Task requeued for retry.");
                          }}
                        >
                          Retry Task
                        </button>
                        <button
                          className="danger"
                          onClick={() => {
                            const r = window.prompt("Close reason:", "Closed as obsolete");
                            if (r) void runAction(() => api.closeFailure(f.failure_id, r), "Failure closed.");
                          }}
                        >
                          Close
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {data.failures.length === 0 && <tr><td colSpan={5} className="muted">No failures recorded.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "artifacts" && (
        <div className="card">
          <table>
            <thead><tr><th>Name</th><th>Type</th><th>Path</th><th>Created By</th><th>Status</th></tr></thead>
            <tbody>
              {data.artifacts.map((a) => (
                <tr key={a.artifact_id}>
                  <td><strong>{a.name}</strong> v{a.version}</td>
                  <td>{a.artifact_type}</td>
                  <td className="muted">{a.relative_path}</td>
                  <td>{a.created_by}</td>
                  <td><span className={`badge ${a.validation_status}`}>{a.validation_status}</span></td>
                </tr>
              ))}
              {data.artifacts.length === 0 && <tr><td colSpan={5} className="muted">No artifacts yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
