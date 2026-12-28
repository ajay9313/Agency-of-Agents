import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { ApprovalItem, ProjectSummary, TaskItem, User } from "../types";

interface Props {
  user: User;
  onOpenProject: (projectId: string) => void;
}

const APPROVAL_STATUSES = ["ALL", "PENDING", "APPROVED", "CONSUMED", "REJECTED", "EXPIRED", "REVOKED"] as const;
const GATES = ["AG01", "AG02", "AG03", "AG04", "AG05", "AG06", "AG07"] as const;

async function sha256Hex(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export function ApprovalsQueue({ user, onOpenProject }: Props) {
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [tasks, setTasks] = useState<TaskItem[]>([]);

  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [projectFilter, setProjectFilter] = useState<string>("ALL");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [showRequestForm, setShowRequestForm] = useState(false);
  const [reqProjectId, setReqProjectId] = useState("");
  const [reqTaskId, setReqTaskId] = useState("");
  const [reqGate, setReqGate] = useState<string>("AG01");
  const [reqOpKey, setReqOpKey] = useState("release-check");
  const [reqTargetVersion, setReqTargetVersion] = useState("v1");
  const [reqSubmitting, setReqSubmitting] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [aRes, pRes] = await Promise.all([
        api.listApprovals({
          status: statusFilter === "ALL" ? undefined : statusFilter,
          project_id: projectFilter === "ALL" ? undefined : projectFilter,
          limit: 150,
        }),
        api.listProjects(),
      ]);
      setApprovals(aRes.approvals);
      setProjects(pRes.projects);
    } catch (err) {
      setError(err instanceof ApiError ? `Failed to load approvals (${err.code})` : "Failed to load approvals.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, projectFilter]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!reqProjectId) {
      setTasks([]);
      setReqTaskId("");
      return;
    }
    api
      .listTasks({ project_id: reqProjectId, limit: 100 })
      .then((res) => {
        setTasks(res.tasks);
        setReqTaskId(res.tasks[0]?.task_id || "");
      })
      .catch(() => setTasks([]));
  }, [reqProjectId]);

  async function runAction(fn: () => Promise<unknown>, msg: string) {
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(msg);
      await refresh();
    } catch (err) {
      setError(err instanceof ApiError ? `Action failed (${err.code})` : "Action failed.");
    }
  }

  async function handleRequestApproval(e: FormEvent) {
    e.preventDefault();
    if (!reqProjectId || !reqTaskId) return;
    setReqSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      const hash = await sha256Hex(`${reqProjectId}:${reqTaskId}:${reqGate}:${reqOpKey}:${reqTargetVersion}`);
      await api.requestApproval({
        project_id: reqProjectId,
        task_id: reqTaskId,
        gate_code: reqGate,
        operation_key: reqOpKey.trim(),
        target_version: reqTargetVersion.trim(),
        target_hash: hash,
      });
      setShowRequestForm(false);
      setNotice("Approval gate request created.");
      await refresh();
    } catch (err) {
      setError(err instanceof ApiError ? `Request failed (${err.code})` : "Approval request failed.");
    } finally {
      setReqSubmitting(false);
    }
  }

  const pendingCount = approvals.filter((a) => a.status === "PENDING").length;

  return (
    <div>
      {error && <div className="alert">{error}</div>}
      {notice && <div className="alert info">{notice}</div>}

      <div className="kpi-grid">
        <div className="kpi">
          <div className="kpi-label">Total Shown</div>
          <div className="kpi-val">{approvals.length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Pending Review</div>
          <div className="kpi-val">{pendingCount}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Approved / Consumed</div>
          <div className="kpi-val">{approvals.filter((a) => ["APPROVED", "CONSUMED"].includes(a.status)).length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Rejected / Revoked</div>
          <div className="kpi-val">{approvals.filter((a) => ["REJECTED", "REVOKED"].includes(a.status)).length}</div>
        </div>
      </div>

      <div className="card">
        <div className="space-between" style={{ marginBottom: showRequestForm ? 16 : 0 }}>
          <div className="row">
            <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} style={{ maxWidth: 180 }}>
              {APPROVAL_STATUSES.map((s) => (
                <option key={s} value={s}>
                  Status: {s}
                </option>
              ))}
            </select>
            <select value={projectFilter} onChange={(e) => setProjectFilter(e.target.value)} style={{ maxWidth: 240 }}>
              <option value="ALL">All Projects</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
            <button className="secondary" onClick={() => void refresh()} disabled={loading}>
              Refresh
            </button>
          </div>
          <div className="row">
            {user.is_admin && (
              <button
                className="secondary"
                onClick={() => void runAction(() => api.expireApprovals(), "Stale approval sweep completed.")}
              >
                Expire Stale
              </button>
            )}
            <button onClick={() => setShowRequestForm((v) => !v)}>
              {showRequestForm ? "Close Form" : "+ Request Approval"}
            </button>
          </div>
        </div>

        {showRequestForm && (
          <form onSubmit={handleRequestApproval} style={{ borderTop: "1px solid var(--border)", paddingTop: 14 }}>
            <div className="row">
              <div className="field">
                <label>Project *</label>
                <select value={reqProjectId} onChange={(e) => setReqProjectId(e.target.value)} required>
                  <option value="">Select project...</option>
                  {projects.map((p) => (
                    <option key={p.project_id} value={p.project_id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Task *</label>
                <select value={reqTaskId} onChange={(e) => setReqTaskId(e.target.value)} required>
                  <option value="">Select task...</option>
                  {tasks.map((t) => (
                    <option key={t.task_id} value={t.task_id}>
                      [{t.assigned_role_code}] {t.title} ({t.status})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ maxWidth: 120 }}>
                <label>Gate</label>
                <select value={reqGate} onChange={(e) => setReqGate(e.target.value)}>
                  {GATES.map((g) => (
                    <option key={g} value={g}>{g}</option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ maxWidth: 200 }}>
                <label>Operation Key</label>
                <input value={reqOpKey} onChange={(e) => setReqOpKey(e.target.value)} required />
              </div>
              <div className="field" style={{ maxWidth: 130 }}>
                <label>Target Version</label>
                <input value={reqTargetVersion} onChange={(e) => setReqTargetVersion(e.target.value)} required />
              </div>
            </div>
            <button type="submit" disabled={reqSubmitting || !reqTaskId}>
              {reqSubmitting ? "Submitting..." : "Submit Approval Request"}
            </button>
          </form>
        )}
      </div>

      <div className="card">
        {loading ? (
          <div className="muted">Loading approvals queue...</div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Gate</th>
                  <th>Project &amp; Task</th>
                  <th>Operation</th>
                  <th>Requester / Reviewer</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {approvals.map((a) => (
                  <tr key={a.approval_id}>
                    <td><strong>{a.gate_code}</strong></td>
                    <td>
                      <div>{a.task_title || "?"}</div>
                      <div className="muted">
                        <button className="link-btn" onClick={() => onOpenProject(a.project_id)}>
                          {a.project_name || a.project_id.slice(0, 8)}
                        </button>
                        {a.assigned_role_code ? ` ? ${a.assigned_role_code}` : ""}
                      </div>
                    </td>
                    <td>
                      <div>{a.operation_key}</div>
                      <div className="muted">v{a.target_version}</div>
                    </td>
                    <td className="muted">
                      <div>Req: {a.requested_by_username || "?"}</div>
                      <div>Rev: {a.reviewer_username || "?"}</div>
                    </td>
                    <td>
                      <span className={`badge ${a.status}`}>{a.status}</span>
                      {a.decision_reason && <div className="muted">{a.decision_reason}</div>}
                    </td>
                    <td>
                      {user.is_admin && (
                        <div className="row">
                          {a.status === "PENDING" && (
                            <>
                              <button
                                className="ok"
                                onClick={() => {
                                  const r = window.prompt("Approval reason:", "Approved via Approvals Queue");
                                  if (r) void runAction(() => api.decideApproval(a.approval_id, "APPROVED", r), "Approval granted.");
                                }}
                              >
                                Approve
                              </button>
                              <button
                                className="danger"
                                onClick={() => {
                                  const r = window.prompt("Rejection reason:", "Rejected via Approvals Queue");
                                  if (r) void runAction(() => api.decideApproval(a.approval_id, "REJECTED", r), "Approval rejected.");
                                }}
                              >
                                Reject
                              </button>
                            </>
                          )}
                          {a.status === "APPROVED" && (
                            <button
                              className="danger"
                              onClick={() => {
                                const r = window.prompt("Revocation reason:", "Revoked before consumption");
                                if (r) void runAction(() => api.revokeApproval(a.approval_id, r), "Approval revoked.");
                              }}
                            >
                              Revoke
                            </button>
                          )}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
                {approvals.length === 0 && (
                  <tr>
                    <td colSpan={6} className="muted">
                      No approvals match the current filter.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
