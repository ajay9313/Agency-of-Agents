import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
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

const TASK_STATUSES = [
  "ALL",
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
];

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "?";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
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
    } catch (err) {
      setError(err instanceof ApiError ? `Failed to load tasks (${err.code})` : "Failed to load task monitor.");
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
    } catch (err) {
      setError(err instanceof ApiError ? `History load failed (${err.code})` : "Could not load task history.");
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
      setError(err instanceof ApiError ? `Action failed (${err.code})` : "Action failed.");
    }
  }

  const enabledSlots = slots.filter((s) => s.enabled);
  const occupiedSlots = enabledSlots.filter((s) => s.execution_id !== null);

  return (
    <div>
      {error && <div className="alert">{error}</div>}
      {notice && <div className="alert info">{notice}</div>}

      <div className="kpi-grid">
        <div className="kpi">
          <div className="kpi-label">Visible Tasks</div>
          <div className="kpi-val">{tasks.length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Open Leases</div>
          <div className="kpi-val">{openExecs.length}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Occupied Slots</div>
          <div className="kpi-val">
            {occupiedSlots.length}/{enabledSlots.length}
          </div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Attention Needed</div>
          <div className="kpi-val">
            {tasks.filter((t) => ["FAILED", "TIMED_OUT", "BLOCKED", "REJECTED"].includes(t.status)).length}
          </div>
        </div>
      </div>

      {slots.length > 0 && (
        <div className="card">
          <div className="space-between" style={{ marginBottom: 10 }}>
            <strong>Execution Slots &amp; Recovery Controls</strong>
            <div className="row">
              <label className="row" style={{ margin: 0, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={autoRefresh}
                  onChange={(e) => setAutoRefresh(e.target.checked)}
                  style={{ width: "auto" }}
                />
                Auto-refresh (5s)
              </label>
              {user.is_admin && (
                <>
                  <button
                    className="secondary"
                    onClick={() => void runAction(() => api.sweepLeases(), "Expired lease sweep completed.")}
                  >
                    Sweep Expired Leases
                  </button>
                  <button
                    className="secondary"
                    onClick={() => void runAction(() => api.enqueueRetries(), "Authorized retries enqueued.")}
                  >
                    Enqueue Retries
                  </button>
                </>
              )}
              <button className="secondary" onClick={() => void refresh()} disabled={loading}>
                Refresh
              </button>
            </div>
          </div>
          <div className="slot-grid">
            {slots.map((s) => (
              <div key={s.slot_id} className={`slot-pill ${!s.enabled ? "disabled" : s.execution_id ? "busy" : "free"}`}>
                <strong>{s.slot_id}</strong>
                <span className="muted">{!s.enabled ? "DISABLED" : s.execution_id ? `BUSY (ep ${s.lease_epoch})` : "IDLE"}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {openExecs.length > 0 && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Active / Unreleased Execution Leases ({openExecs.length})</h3>
          <table>
            <thead>
              <tr>
                <th>Role</th>
                <th>Task</th>
                <th>Lease State</th>
                <th>Attempt / Epoch</th>
                <th>Open Work</th>
                <th>Expires</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {openExecs.map((ex) => (
                <tr key={ex.execution_id}>
                  <td><strong>{ex.role_code}</strong></td>
                  <td>
                    <div>{ex.task_title}</div>
                    <div className="muted">{ex.workflow_code || "?"} &middot; {ex.execution_id.slice(0, 8)}</div>
                  </td>
                  <td><span className={`badge ${ex.state}`}>{ex.state}</span></td>
                  <td>#{ex.attempt} / ep {ex.lease_epoch}</td>
                  <td className="muted">LLM: {ex.open_llm_requests} &middot; Ops: {ex.open_operations}</td>
                  <td className="muted">{fmtTime(ex.expires_at)}</td>
                  <td>
                    {user.is_admin && (
                      <div className="row">
                        {ex.task_status === "CANCELLED" ? (
                          <button
                            className="danger"
                            onClick={() => {
                              const ref = window.prompt("Stop verification evidence ref:", "ui:manual-stop-verified");
                              if (ref) {
                                void runAction(
                                  () => api.finalizeCancel(ex.execution_id, ex.lease_epoch, ref),
                                  "Cancellation finalized and slot released."
                                );
                              }
                            }}
                          >
                            Finalize Cancel
                          </button>
                        ) : (
                          <button
                            className="secondary"
                            onClick={() => {
                              const ref = window.prompt("Recovery verification evidence ref:", "ui:manual-recovery");
                              if (ref) {
                                void runAction(
                                  () => api.recoverExecution(ex.execution_id, ex.lease_epoch, ref),
                                  "Execution recovered and slot released."
                                );
                              }
                            }}
                          >
                            Recover
                          </button>
                        )}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="card">
        <div className="row" style={{ marginBottom: 14 }}>
          <input
            placeholder="Search tasks by title, instruction, or project..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ maxWidth: 300 }}
          />
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)} style={{ maxWidth: 230 }}>
            <option value="ALL">All Projects</option>
            {projects.map((p) => (
              <option key={p.project_id} value={p.project_id}>
                {p.name}
              </option>
            ))}
          </select>
          <select value={status} onChange={(e) => setStatus(e.target.value)} style={{ maxWidth: 165 }}>
            {TASK_STATUSES.map((s) => (
              <option key={s} value={s}>
                Status: {s}
              </option>
            ))}
          </select>
          <select value={roleCode} onChange={(e) => setRoleCode(e.target.value)} style={{ maxWidth: 155 }}>
            <option value="ALL">All Roles</option>
            {roles.map((r) => (
              <option key={r.role_code} value={r.role_code}>
                {r.role_code}
              </option>
            ))}
          </select>
        </div>

        {loading ? (
          <div className="muted">Loading tasks...</div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Role</th>
                  <th>Task &amp; Project</th>
                  <th>Status</th>
                  <th>Lease</th>
                  <th>Updated</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((t) => (
                  <tr key={t.task_id}>
                    <td>
                      <strong>{t.assigned_role_code}</strong>
                      <div className="muted">P{t.priority}</div>
                    </td>
                    <td>
                      <div>{t.title}</div>
                      <div className="muted">
                        <button className="link-btn" onClick={() => onOpenProject(t.project_id)}>
                          {t.project_name || t.project_id.slice(0, 8)}
                        </button>
                        {t.waiting_reason ? ` ? ${t.waiting_reason}` : ""}
                      </div>
                    </td>
                    <td>
                      <span className={`badge ${t.status}`}>{t.status}</span>
                    </td>
                    <td className="muted">
                      {t.latest_lease_state ? (
                        <>
                          {t.latest_lease_state} (#{t.latest_attempt})
                        </>
                      ) : (
                        "?"
                      )}
                    </td>
                    <td className="muted">{fmtTime(t.updated_at || t.created_at)}</td>
                    <td>
                      <div className="row">
                        <button className="secondary" onClick={() => void inspectTask(t.task_id)}>
                          Inspect
                        </button>
                        {user.is_admin && ["FAILED", "TIMED_OUT", "REJECTED", "BLOCKED"].includes(t.status) && (
                          <button
                            className="secondary"
                            onClick={() => {
                              const r = window.prompt("Retry reason:", "Operator retry from Task Monitor");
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
                              const r = window.prompt("Cancellation reason:", "Cancelled from Task Monitor");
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
                {tasks.length === 0 && (
                  <tr>
                    <td colSpan={6} className="muted">
                      No tasks match the current filter.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {(historyLoading || selectedHistory) && (
        <div className="card">
          <div className="space-between" style={{ marginBottom: 12 }}>
            <h3 style={{ margin: 0 }}>
              {historyLoading ? "Loading task history..." : `Task Inspector: ${selectedHistory?.task.title}`}
            </h3>
            <button className="secondary" onClick={() => setSelectedHistory(null)}>
              Close Inspector
            </button>
          </div>
          {selectedHistory && (
            <div>
              <div className="muted" style={{ marginBottom: 10 }}>
                Task ID: {selectedHistory.task.task_id} &middot; Role: {selectedHistory.task.assigned_role_code} &middot;
                Status: {selectedHistory.task.status} &middot; Created: {fmtTime(selectedHistory.task.created_at)}
              </div>
              <pre className="code-block">{selectedHistory.task.instruction}</pre>

              <h4>Execution Leases ({selectedHistory.leases.length})</h4>
              {selectedHistory.leases.length === 0 ? (
                <div className="muted">No execution leases recorded.</div>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>Attempt</th>
                      <th>Epoch</th>
                      <th>State</th>
                      <th>Owner</th>
                      <th>Created</th>
                      <th>Released</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selectedHistory.leases.map((l) => (
                      <tr key={l.execution_id}>
                        <td>#{l.attempt}</td>
                        <td>{l.lease_epoch}</td>
                        <td><span className={`badge ${l.state}`}>{l.state}</span></td>
                        <td className="muted">{l.owner_id}</td>
                        <td className="muted">{fmtTime(l.created_at)}</td>
                        <td className="muted">{fmtTime(l.released_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}

              <h4>State Transitions ({selectedHistory.state_history.length})</h4>
              {selectedHistory.state_history.length === 0 ? (
                <div className="muted">No state history entries.</div>
              ) : (
                <pre className="code-block">{JSON.stringify(selectedHistory.state_history, null, 2)}</pre>
              )}

              <h4>Errors ({selectedHistory.errors.length})</h4>
              {selectedHistory.errors.length === 0 ? (
                <div className="muted">No observability errors recorded for this task.</div>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>Code</th>
                      <th>Category</th>
                      <th>Message</th>
                      <th>Logged</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selectedHistory.errors.map((e) => (
                      <tr key={e.error_id}>
                        <td><strong>{e.error_code}</strong></td>
                        <td>{e.error_category}</td>
                        <td>{e.error_message}</td>
                        <td className="muted">{fmtTime(e.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
