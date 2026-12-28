import { type FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { APPROVAL_STATUS_OPTIONS, gateLabel, roleLabel, statusLabel } from "../labels";
import type { ApprovalItem, ProjectSummary, TaskItem, User } from "../types";
import { PageHeader, StatusBadge } from "./ui";

interface Props {
  onOpenGuide: () => void;
  user: User;
  onOpenProject: (projectId: string) => void;
}

const GATES = ["AG01", "AG02", "AG03", "AG04", "AG05", "AG06", "AG07"] as const;

async function sha256Hex(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export function ApprovalsQueue({ user, onOpenProject , onOpenGuide }: Props) {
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
    } catch {
      setError("Could not load approvals.");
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
      setError(err instanceof ApiError ? `Could not complete action (${err.code}).` : "Action failed.");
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
      setNotice("Approval requested.");
      await refresh();
    } catch (err) {
      setError(err instanceof ApiError ? `Could not submit request (${err.code}).` : "Request failed.");
    } finally {
      setReqSubmitting(false);
    }
  }

  return (
    <div>
      <PageHeader title="Approvals" description="Review and decide on gated actions waiting for human sign-off before agents continue." onOpenGuide={onOpenGuide} />
      {error && <div className="alert">{error}</div>}
      {notice && <div className="alert info">{notice}</div>}

      <div className="kpi-grid">
        <div className="kpi">
          <div className="kpi-label">Total</div>
          <div className="kpi-val">{approvals.length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Waiting</div>
          <div className="kpi-val">{approvals.filter((a) => a.status === "PENDING").length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Approved</div>
          <div className="kpi-val">{approvals.filter((a) => ["APPROVED", "CONSUMED"].includes(a.status)).length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Declined / Revoked</div>
          <div className="kpi-val">{approvals.filter((a) => ["REJECTED", "REVOKED"].includes(a.status)).length}</div>
        </div>
      </div>

      <div className="card">
        <div className="space-between" style={{ marginBottom: showRequestForm ? 16 : 0 }}>
          <div className="row">
            <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} style={{ maxWidth: 165 }}>
              <option value="ALL">All statuses</option>
              {APPROVAL_STATUS_OPTIONS.map((s) => (
                <option key={s} value={s}>
                  {statusLabel(s)}
                </option>
              ))}
            </select>
            <select value={projectFilter} onChange={(e) => setProjectFilter(e.target.value)} style={{ maxWidth: 230 }}>
              <option value="ALL">All projects</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
            <button className="secondary small" onClick={() => void refresh()} disabled={loading}>
              Refresh
            </button>
          </div>
          <div className="row">
            {user.is_admin && (
              <button
                className="secondary small"
                onClick={() => void runAction(() => api.expireApprovals(), "Expired items cleared.")}
              >
                Clear expired
              </button>
            )}
            <button onClick={() => setShowRequestForm((v) => !v)}>
              {showRequestForm ? "Close" : "+ New approval"}
            </button>
          </div>
        </div>

        {showRequestForm && (
          <form onSubmit={handleRequestApproval} style={{ borderTop: "1px solid var(--border)", paddingTop: 14 }}>
            <div className="row">
              <div className="field">
                <label>Project *</label>
                <select value={reqProjectId} onChange={(e) => setReqProjectId(e.target.value)} required>
                  <option value="">Choose project...</option>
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
                  <option value="">Choose task...</option>
                  {tasks.map((t) => (
                    <option key={t.task_id} value={t.task_id}>
                      {t.title} ({statusLabel(t.status)})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ maxWidth: 120 }}>
                <label>Gate</label>
                <select value={reqGate} onChange={(e) => setReqGate(e.target.value)}>
                  {GATES.map((g) => (
                    <option key={g} value={g}>{gateLabel(g)}</option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ maxWidth: 200 }}>
                <label>What needs review</label>
                <input value={reqOpKey} onChange={(e) => setReqOpKey(e.target.value)} required />
              </div>
              <div className="field" style={{ maxWidth: 110 }}>
                <label>Version</label>
                <input value={reqTargetVersion} onChange={(e) => setReqTargetVersion(e.target.value)} required />
              </div>
            </div>
            <button type="submit" disabled={reqSubmitting || !reqTaskId}>
              {reqSubmitting ? "Submitting..." : "Submit"}
            </button>
          </form>
        )}
      </div>

      <div className="card">
        {loading ? (
          <div className="muted">Loading approvals...</div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Item</th>
                  <th>Task &amp; project</th>
                  <th>People</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {approvals.map((a) => (
                  <tr key={a.approval_id}>
                    <td>
                      <div><strong>{a.operation_key}</strong></div>
                      <div className="muted" title={a.gate_code}>{gateLabel(a.gate_code)} &middot; v{a.target_version}</div>
                    </td>
                    <td>
                      <div>{a.task_title || "?"}</div>
                      <div className="muted">
                        <button className="link-btn" onClick={() => onOpenProject(a.project_id)}>
                          {a.project_name || "Project"}
                        </button>
                        {a.assigned_role_code ? ` ? ${roleLabel(a.assigned_role_code)}` : ""}
                      </div>
                    </td>
                    <td className="muted">
                      <div>From: {a.requested_by_username || "?"}</div>
                      <div>Reviewer: {a.reviewer_username || "?"}</div>
                    </td>
                    <td>
                      <StatusBadge status={a.status} />
                      {a.decision_reason && <div className="muted">{a.decision_reason}</div>}
                    </td>
                    <td>
                      {user.is_admin && (
                        <div className="row">
                          {a.status === "PENDING" && (
                            <>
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
                            </>
                          )}
                          {a.status === "APPROVED" && (
                            <button
                              className="danger small"
                              onClick={() => {
                                const r = window.prompt("Reason for revoking:", "Withdrawn");
                                if (r) void runAction(() => api.revokeApproval(a.approval_id, r), "Revoked.");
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
                    <td colSpan={5} className="muted">No approvals waiting right now.</td>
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
