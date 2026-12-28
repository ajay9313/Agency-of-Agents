import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { PROJECT_STATUS_OPTIONS, statusLabel, statusTone } from "../labels";
import type { ProjectSummary, SystemStatus, User } from "../types";

interface Props {
  user: User;
  onSelectProject: (projectId: string) => void;
}

export function ProjectsDashboard({ user, onSelectProject }: Props) {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [sysStatus, setSysStatus] = useState<SystemStatus | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [workspacePath, setWorkspacePath] = useState("");
  const [repositoryPath, setRepositoryPath] = useState("");
  const [creating, setCreating] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [projRes, stRes] = await Promise.all([
        api.listProjects({ status: statusFilter, search }),
        api.status(),
      ]);
      setProjects(projRes.projects);
      setSysStatus(stRes);
    } catch (err) {
      setError(err instanceof ApiError ? "Could not load projects right now." : "Server is unreachable.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, search]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function handleCreate(e: FormEvent) {
    e.preventDefault();
    setCreating(true);
    setError(null);
    try {
      const created = await api.createProject({
        name: name.trim(),
        description: description.trim() || undefined,
        workspace_path: workspacePath.trim() || undefined,
        repository_path: repositoryPath.trim() || undefined,
      });
      setName("");
      setDescription("");
      setWorkspacePath("");
      setRepositoryPath("");
      setShowCreate(false);
      onSelectProject(created.project_id);
    } catch (err) {
      setError(err instanceof ApiError ? `Could not create project (${err.code}).` : "Could not create project.");
    } finally {
      setCreating(false);
    }
  }

  async function toggleSystem() {
    if (!sysStatus) return;
    const next = !sysStatus.dispatch_enabled;
    const reason = window.prompt(next ? "Note for resuming:" : "Note for pausing:", "Updated from dashboard");
    if (!reason) return;
    try {
      await api.setDispatch(next, reason);
      await refresh();
    } catch {
      setError("Could not update system state.");
    }
  }

  return (
    <div>
      {error && <div className="alert">{error}</div>}

      {sysStatus && (
        <div className="kpi-grid">
          <div className="kpi">
            <div className="kpi-label">System</div>
            <div className="kpi-val">
              <span className={`badge ${sysStatus.dispatch_enabled ? "ok" : "warn"}`}>
                {sysStatus.dispatch_enabled ? "Running" : "Paused"}
              </span>
              {user.is_admin && (
                <button className="secondary small" onClick={() => void toggleSystem()}>
                  {sysStatus.dispatch_enabled ? "Pause" : "Resume"}
                </button>
              )}
            </div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Projects</div>
            <div className="kpi-val">{sysStatus.project_count}</div>
          </div>
          <div className="kpi" title="Currently active worker runs">
            <div className="kpi-label">Running now</div>
            <div className="kpi-val">{sysStatus.open_leases}</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Approvals</div>
            <div className="kpi-val">{sysStatus.pending_approvals}</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Issues</div>
            <div className="kpi-val">{sysStatus.open_failures}</div>
          </div>
        </div>
      )}

      <div className="card">
        <div className="space-between" style={{ marginBottom: showCreate ? 16 : 0 }}>
          <div className="row" style={{ flex: 1 }}>
            <input
              placeholder="Search projects..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ maxWidth: 300 }}
            />
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              style={{ maxWidth: 165 }}
            >
              <option value="ALL">All statuses</option>
              {PROJECT_STATUS_OPTIONS.map((s) => (
                <option key={s} value={s}>
                  {statusLabel(s)}
                </option>
              ))}
            </select>
            <button className="secondary" onClick={() => void refresh()} disabled={loading}>
              Refresh
            </button>
          </div>
          {user.is_admin && (
            <button onClick={() => setShowCreate((v) => !v)}>
              {showCreate ? "Close" : "+ New project"}
            </button>
          )}
        </div>

        {showCreate && (
          <form onSubmit={handleCreate} style={{ borderTop: "1px solid var(--border)", paddingTop: 16 }}>
            <div className="field">
              <label>Name *</label>
              <input value={name} onChange={(e) => setName(e.target.value)} required minLength={2} placeholder="e.g. Website redesign" />
            </div>
            <div className="field">
              <label>Summary</label>
              <textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What is this project for?" />
            </div>

            <details className="disclosure" style={{ borderTop: "none", paddingTop: 0, marginTop: 0, marginBottom: 12 }}>
              <summary>Advanced options (folders &amp; repo)</summary>
              <div className="disclosure-body row">
                <div className="field">
                  <label>Local folder path</label>
                  <input value={workspacePath} onChange={(e) => setWorkspacePath(e.target.value)} placeholder="Optional" />
                </div>
                <div className="field">
                  <label>Repository URL</label>
                  <input value={repositoryPath} onChange={(e) => setRepositoryPath(e.target.value)} placeholder="Optional" />
                </div>
              </div>
            </details>

            <button type="submit" disabled={creating}>
              {creating ? "Creating..." : "Create project"}
            </button>
          </form>
        )}
      </div>

      {loading ? (
        <div className="card muted">Loading projects...</div>
      ) : projects.length === 0 ? (
        <div className="card muted">No projects found.</div>
      ) : (
        <div className="project-grid">
          {projects.map((p) => {
            const pct = p.total_tasks > 0 ? Math.round((p.completed_tasks / p.total_tasks) * 100) : 0;
            const allDone = p.total_tasks > 0 && p.completed_tasks === p.total_tasks;
            return (
              <div key={p.project_id} className="project-card" onClick={() => onSelectProject(p.project_id)}>
                <div className="card-head">
                  <h3>{p.name}</h3>
                  <span className={`badge ${statusTone(allDone && p.status === "CREATED" ? "COMPLETED" : p.status)}`}>
                    {allDone && p.status === "CREATED" ? "Done" : statusLabel(p.status)}
                  </span>
                </div>

                {p.description && <p className="desc">{p.description}</p>}

                <div className="project-progress">
                  <div className="progress-label">
                    <span>{p.total_tasks === 0 ? "No tasks yet" : allDone ? "All tasks done" : `${p.completed_tasks} of ${p.total_tasks} done`}</span>
                    {p.total_tasks > 0 && <span>{pct}%</span>}
                  </div>
                  <div className="bar-track">
                    <div className={`bar-fill ${allDone ? "ok" : ""}`} style={{ width: `${pct}%` }} />
                  </div>
                </div>

                {(p.active_tasks > 0 || p.pending_approvals > 0 || p.open_failures > 0 || p.artifact_count > 0) && (
                  <div className="project-signals">
                    {p.active_tasks > 0 && <span className="badge info">{p.active_tasks} active</span>}
                    {p.pending_approvals > 0 && <span className="badge warn">{p.pending_approvals} to review</span>}
                    {p.open_failures > 0 && <span className="badge danger">{p.open_failures} issue{p.open_failures > 1 ? "s" : ""}</span>}
                    {p.artifact_count > 0 && <span className="badge neutral">{p.artifact_count} file{p.artifact_count > 1 ? "s" : ""}</span>}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
