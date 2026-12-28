import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import {
  fmtShortTime,
  priorityLabel,
  roleLabel,
  statusLabel,
  statusTone,
  TASK_STATUS_OPTIONS,
} from "../labels";
import type {
  AgentRole,
  OpenExecutionItem,
  ProjectSummary,
  SlotItem,
  TaskHistoryData,
  TaskItem,
  User,
} from "../types";

interface Props {
  user: User;
  onOpenProject: (projectId: string) => void;
}

export function TaskMonitor({ user, onOpenProject }: Props) {
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [openExecs, setOpenExecs] = useState<OpenExecutionItem[]>([]);
  const [slots, setSlots] = useState<SlotItem[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [roles, setRoles] = useState<AgentRole[]>([]);

  const [projectId, setProjectId] = useState("ALL");
  const [status, setStatus] = useState("ALL");
  const [roleCode, setRoleCode] = useState("ALL");
  const [search, setSearch] = useState("");
  const [autoRefresh, setAutoRefresh] = useState(false);

  const [selectedHistory, setSelectedHistory] = useState<TaskHistoryData | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadMeta = useCallback(async () => {
    try {
      const [pRes, rRes] = await Promise.all([api.listProjects(), api.roles()]);
      setProjects(pRes.projects);
      setRoles(rRes.roles);
    } catch {
      // Handled by main refresh
    }
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [tRes, eRes, stRes] = await Promise.all([
        api.listTasks({
          project_id: projectId === "ALL" ? undefined : projectId,
          status: status === "ALL" ? undefined : status,
          role_code: roleCode === "ALL" ? undefined : roleCode,
          search: search.trim() || undefined,
          limit: 150,
        }),
        api.openExecutions(),
        api.status(),
      ]);
      setTasks(tRes.tasks);
      setOpenExecs(eRes.executions);
      setSlots(stRes.slots || []);
    } catch {
      setError("Could not load tasks right now.");
    } finally {
      setLoading(false);
    }
  }, [projectId, status, roleCode, search]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!autoRefresh) return;
    const id = window.setInterval(() => {
      void refresh();
    }, 5000);
    return () => window.clearInterval(id);
  }, [autoRefresh, refresh]);

  async function inspectTask(taskId: string) {
    setHistoryLoading(true);
    setError(null);
    try {
      const hist = await api.getTaskHistory(taskId);
      setSelectedHistory(hist);
    } catch {
      setError("Could not load task details.");
    } finally {
      setHistoryLoading(false);
    }
  }

  async function runAction(fn: () => Promise<unknown>, msg: string) {
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(msg);
      await refresh();
      if (selectedHistory) {
        await inspectTask(selectedHistory.task.task_id);
      }
    } catch (err) {
      setError(err instanceof ApiError ? `Could not complete action (${err.code}).` : "Action failed.");
    }
  }

  const enabledSlots = slots.filter((s) => s.enabled);
  const occupiedSlots = enabledSlots.filter((s) => s.execution_id !== null);
  const attentionCount = tasks.filter((t) => ["FAILED", "TIMED_OUT", "BLOCKED", "REJECTED"].includes(t.status)).length;

  return (
    <div>
      {error && <div className="alert">{error}</div>}
      {notice && <div className="alert info">{notice}</div>}

      <div className="kpi-grid">
        <div className="kpi">
          <div className="kpi-label">Tasks shown</div>
          <div className="kpi-val">{tasks.length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Running now</div>
          <div className="kpi-val">{openExecs.length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Busy workers</div>
          <div className="kpi-val">
            {occupiedSlots.length}
            <span className="kpi-sub">of {enabledSlots.length}</span>
          </div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Needs attention</div>
          <div className="kpi-val">{attentionCount}</div>
        </div>
      </div>

      {openExecs.length > 0 && (
        <div className="card">
          <h3 style={{ marginTop: 0, fontSize: 15 }}>Running right now ({openExecs.length})</h3>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Task</th>
                  <th>Assigned to</th>
                  <th>State</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {openExecs.map((ex) => (
                  <tr key={ex.execution_id}>
                    <td>{ex.task_title}</td>
                    <td title={ex.role_code}>{roleLabel(ex.role_code)}</td>
                    <td><span className={`badge ${statusTone(ex.state)}`}>{statusLabel(ex.state)}</span></td>
                    <td>
                      {user.is_admin && (
                        ex.task_status === "CANCELLED" ? (
                          <button
                            className="danger small"
                            onClick={() => {
                              const ref = window.prompt("Note confirming the run stopped:", "Confirmed stopped");
                              if (ref) {
                                void runAction(
                                  () => api.finalizeCancel(ex.execution_id, ex.lease_epoch, ref),
                                  "Task stopped and cleared."
                                );
                              }
                            }}
                          >
                            Finish cancel
                          </button>
                        ) : (
                          <button
                            className="secondary small"
                            onClick={() => {
                              const ref = window.prompt("Note for recovering this task:", "Recovered manually");
                              if (ref) {
                                void runAction(
                                  () => api.recoverExecution(ex.execution_id, ex.lease_epoch, ref),
                                  "Task recovered."
                                );
                              }
                            }}
                          >
                            Recover
                          </button>
                        )
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="card">
        <div className="space-between" style={{ marginBottom: 14 }}>
          <div className="row" style={{ flex: 1 }}>
            <input
              placeholder="Search tasks..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ maxWidth: 260 }}
            />
            <select value={projectId} onChange={(e) => setProjectId(e.target.value)} style={{ maxWidth: 220 }}>
              <option value="ALL">All projects</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
            <select value={status} onChange={(e) => setStatus(e.target.value)} style={{ maxWidth: 160 }}>
              <option value="ALL">All statuses</option>
              {TASK_STATUS_OPTIONS.map((s) => (
                <option key={s} value={s}>
                  {statusLabel(s)}
                </option>
              ))}
            </select>
            <select value={roleCode} onChange={(e) => setRoleCode(e.target.value)} style={{ maxWidth: 170 }}>
              <option value="ALL">All roles</option>
              {roles.map((r) => (
                <option key={r.role_code} value={r.role_code}>
                  {roleLabel(r.role_code, true)}
                </option>
              ))}
            </select>
          </div>
          <div className="row">
            <label className="row" style={{ margin: 0, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={autoRefresh}
                onChange={(e) => setAutoRefresh(e.target.checked)}
                style={{ width: "auto" }}
              />
              Live update
            </label>
            <button className="secondary small" onClick={() => void refresh()} disabled={loading}>
              Refresh
            </button>
          </div>
        </div>

        {loading ? (
          <div className="muted">Loading tasks...</div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Task</th>
                  <th>Assigned to</th>
                  <th>Status</th>
                  <th>Updated</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((t) => (
                  <tr key={t.task_id}>
                    <td>
                      <div>{t.title}</div>
                      <div className="muted">
                        <button className="link-btn" onClick={() => onOpenProject(t.project_id)}>
                          {t.project_name || "Project"}
                        </button>
                        {t.waiting_reason ? ` ? ${t.waiting_reason}` : ""}
                      </div>
                    </td>
                    <td title={t.assigned_role_code}>
                      <div>{roleLabel(t.assigned_role_code)}</div>
                      {t.priority >= 75 && <div className="muted">{priorityLabel(t.priority)}</div>}
                    </td>
                    <td>
                      <span className={`badge ${statusTone(t.status)}`}>{statusLabel(t.status)}</span>
                    </td>
                    <td className="muted">{fmtShortTime(t.updated_at || t.created_at)}</td>
                    <td>
                      <div className="row">
                        <button className="secondary small" onClick={() => void inspectTask(t.task_id)}>
                          Details
                        </button>
                        {user.is_admin && ["FAILED", "TIMED_OUT", "REJECTED", "BLOCKED"].includes(t.status) && (
                          <button
                            className="secondary small"
                            onClick={() => {
                              const r = window.prompt("Note for retrying:", "Retrying");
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
                {tasks.length === 0 && (
                  <tr>
                    <td colSpan={5} className="muted">No tasks match these filters.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        <details className="disclosure">
          <summary>System controls &amp; worker slots</summary>
          <div className="disclosure-body">
            {user.is_admin && (
              <div className="row" style={{ marginBottom: 10 }}>
                <button
                  className="secondary small"
                  onClick={() => void runAction(() => api.sweepLeases(), "Cleared stuck runs.")}
                >
                  Clear stuck runs
                </button>
                <button
                  className="secondary small"
                  onClick={() => void runAction(() => api.enqueueRetries(), "Started waiting retries.")}
                >
                  Start waiting retries
                </button>
              </div>
            )}
            <div className="slot-grid">
              {slots.map((s) => (
                <div key={s.slot_id} className={`slot-pill ${!s.enabled ? "disabled" : s.execution_id ? "busy" : "free"}`}>
                  <strong>{s.slot_id}</strong>
                  <span className="muted">{!s.enabled ? "Off" : s.execution_id ? "Busy" : "Ready"}</span>
                </div>
              ))}
            </div>
          </div>
        </details>
      </div>

      {(historyLoading || selectedHistory) && (
        <div className="card">
          <div className="space-between" style={{ marginBottom: 10 }}>
            <h3 style={{ margin: 0, fontSize: 16 }}>
              {historyLoading ? "Loading details..." : selectedHistory?.task.title}
            </h3>
            <button className="secondary small" onClick={() => setSelectedHistory(null)}>
              Close
            </button>
          </div>
          {selectedHistory && (
            <div>
              <div className="muted" style={{ marginBottom: 10 }}>
                {roleLabel(selectedHistory.task.assigned_role_code)} &middot; {statusLabel(selectedHistory.task.status)} &middot; Created {fmtShortTime(selectedHistory.task.created_at)}
              </div>
              <pre className="code-block">{selectedHistory.task.instruction}</pre>

              <details className="disclosure">
                <summary>Technical details (runs, history &amp; errors)</summary>
                <div className="disclosure-body">
                  <div className="muted" style={{ marginBottom: 8 }}>Task ID: {selectedHistory.task.task_id}</div>

                  {selectedHistory.leases.length > 0 && (
                    <>
                      <h4 style={{ margin: "10px 0 6px" }}>Runs ({selectedHistory.leases.length})</h4>
                      <table>
                        <thead>
                          <tr>
                            <th>Attempt</th>
                            <th>Epoch</th>
                            <th>State</th>
                            <th>Started</th>
                            <th>Finished</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selectedHistory.leases.map((l) => (
                            <tr key={l.execution_id}>
                              <td>#{l.attempt}</td>
                              <td>{l.lease_epoch}</td>
                              <td><span className={`badge ${statusTone(l.state)}`}>{statusLabel(l.state)}</span></td>
                              <td className="muted">{fmtShortTime(l.created_at)}</td>
                              <td className="muted">{fmtShortTime(l.released_at)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </>
                  )}

                  {selectedHistory.state_history.length > 0 && (
                    <>
                      <h4 style={{ margin: "12px 0 6px" }}>History ({selectedHistory.state_history.length})</h4>
                      <pre className="code-block">{JSON.stringify(selectedHistory.state_history, null, 2)}</pre>
                    </>
                  )}

                  {selectedHistory.errors.length > 0 && (
                    <>
                      <h4 style={{ margin: "12px 0 6px" }}>Errors ({selectedHistory.errors.length})</h4>
                      <table>
                        <thead>
                          <tr><th>Code</th><th>Message</th><th>Time</th></tr>
                        </thead>
                        <tbody>
                          {selectedHistory.errors.map((e) => (
                            <tr key={e.error_id}>
                              <td><strong>{e.error_code}</strong></td>
                              <td>{e.error_message}</td>
                              <td className="muted">{fmtShortTime(e.created_at)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </>
                  )}
                </div>
              </details>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
