import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { ProjectSummary, SystemStatus, User } from "../types";

interface Props {
  user: User;
  onSelectProject: (projectId: string) => void;
}

const STATUSES = ["ALL", "CREATED", "ACTIVE", "PAUSED", "COMPLETED", "ARCHIVED"] as const;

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
      setError(err instanceof ApiError ? `Failed to load dashboard (${err.code})` : "Failed to load dashboard.");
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
      setError(err instanceof ApiError ? `Create failed (${err.code})` : "Create project failed.");
    } finally {
      setCreating(false);
    }
  }

  async function toggleDispatch() {
    if (!sysStatus) return;
    const next = !sysStatus.dispatch_enabled;
    const reason = window.prompt(next ? "Reason to enable dispatch:" : "Reason to pause dispatch:", "Operator UI toggle");
    if (!reason) return;
    try {
      await api.setDispatch(next, reason);
      await refresh();
    } catch (err) {
      setError(err instanceof ApiError ? `Dispatch update failed (${err.code})` : "Dispatch update failed.");
    }
  }

  return (
    <div>
      {error && <div className="alert">{error}</div>}

      {sysStatus && (
        <div className="kpi-grid">
          <div className="kpi">
            <div className="kpi-label">Dispatch</div>
            <div className="kpi-val" style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <span className={`badge ${sysStatus.dispatch_enabled ? "ACTIVE" : "PAUSED"}`}>
                {sysStatus.dispatch_enabled ? "ENABLED" : "PAUSED"}
              </span>
              {user.is_admin && (
                <button className="secondary" onClick={toggleDispatch} style={{ padding: "4px 8px", fontSize: 11 }}>
                  {sysStatus.dispatch_enabled ? "Pause" : "Resume"}
                </button>
              )}
            </div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Projects</div>
            <div className="kpi-val">{sysStatus.project_count}</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Open Leases</div>
            <div className="kpi-val">{sysStatus.open_leases}</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Pending Approvals</div>
            <div className="kpi-val">{sysStatus.pending_approvals}</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Open Failures</div>
            <div className="kpi-val">{sysStatus.open_failures}</div>
          </div>
        </div>
      )}

      <div className="card">
        <div className="space-between" style={{ marginBottom: showCreate ? 16 : 0 }}>
          <div className="row" style={{ flex: 1 }}>
            <input
              placeholder="Search projects by name or description..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ maxWidth: 320 }}
            />
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              style={{ maxWidth: 170 }}
            >
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  Status: {s}
                </option>
              ))}
            </select>
            <button className="secondary" onClick={() => void refresh()} disabled={loading}>
              Refresh
            </button>
          </div>
          {user.is_admin && (
            <button onClick={() => setShowCreate((v) => !v)}>
              {showCreate ? "Close Form" : "+ New Project"}
            </button>
          )}
        </div>

        {showCreate && (
          <form onSubmit={handleCreate} style={{ borderTop: "1px solid var(--border)", paddingTop: 16 }}>
            <div className="row">
              <div className="field">
                <label>Project Name *</label>
                <input value={name} onChange={(e) => setName(e.target.value)} required minLength={2} />
              </div>
              <div className="field">
                <label>Workspace Path (optional)</label>
                <input value={workspacePath} onChange={(e) => setWorkspacePath(e.target.value)} placeholder="E:/Agency-of-Agents/projects/..." />
              </div>
              <div className="field">
                <label>Repository Path (optional)</label>
                <input value={repositoryPath} onChange={(e) => setRepositoryPath(e.target.value)} placeholder="https://github.com/..." />
              </div>
            </div>
            <div className="field">
              <label>Description</label>
              <textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Project scope and objectives..." />
            </div>
            <button type="submit" disabled={creating}>
              {creating ? "Creating..." : "Create Project"}
            </button>
          </form>
        )}
      </div>

      {loading ? (
        <div className="card muted">Loading projects...</div>
      ) : projects.length === 0 ? (
        <div className="card muted">No projects match the current filter.</div>
      ) : (
        <div className="project-grid">
          {projects.map((p) => (
            <div key={p.project_id} className="project-card" onClick={() => onSelectProject(p.project_id)}>
              <div className="space-between">
                <h3>{p.name}</h3>
                <span className={`badge ${p.status}`}>{p.status}</span>
              </div>
              <div className="muted" style={{ marginTop: 4 }}>
                {p.description || "No description provided."}
              </div>
              <div className="project-meta">
                <span>Tasks: {p.completed_tasks}/{p.total_tasks}</span>
                <span>Active: {p.active_tasks}</span>
                <span>Approvals: {p.pending_approvals}</span>
                <span>Failures: {p.open_failures}</span>
                <span>Artifacts: {p.artifact_count}</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
