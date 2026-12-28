import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { AuditLogItem, ErrorLogItem, ProjectSummary } from "../types";

interface Props {
  onOpenProject: (projectId: string) => void;
}

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "?";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function LogsView({ onOpenProject }: Props) {
  const [subTab, setSubTab] = useState<"audit" | "errors">("audit");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [errorLogs, setErrorLogs] = useState<ErrorLogItem[]>([]);

  const [projectId, setProjectId] = useState("ALL");
  const [outcome, setOutcome] = useState("ALL");
  const [resourceType, setResourceType] = useState("ALL");
  const [unresolvedOnly, setUnresolvedOnly] = useState(false);
  const [search, setSearch] = useState("");
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listProjects()
      .then((res) => setProjects(res.projects))
      .catch(() => {});
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (subTab === "audit") {
        const res = await api.listAuditLogs({
          project_id: projectId === "ALL" ? undefined : projectId,
          outcome: outcome === "ALL" ? undefined : outcome,
          resource_type: resourceType === "ALL" ? undefined : resourceType,
          search: search.trim() || undefined,
          limit: 150,
        });
        setAuditLogs(res.logs);
      } else {
        const res = await api.listErrorLogs({
          project_id: projectId === "ALL" ? undefined : projectId,
          unresolved_only: unresolvedOnly,
          search: search.trim() || undefined,
          limit: 150,
        });
        setErrorLogs(res.errors);
      }
    } catch (err) {
      setError(err instanceof ApiError ? `Failed to load logs (${err.code})` : "Failed to load logs.");
    } finally {
      setLoading(false);
    }
  }, [subTab, projectId, outcome, resourceType, unresolvedOnly, search]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <div>
      {error && <div className="alert">{error}</div>}

      <div className="tabs">
        <button className={`tab ${subTab === "audit" ? "active" : ""}`} onClick={() => setSubTab("audit")}>
          Security &amp; Governance Audit Logs
        </button>
        <button className={`tab ${subTab === "errors" ? "active" : ""}`} onClick={() => setSubTab("errors")}>
          Observability Error Logs
        </button>
      </div>

      <div className="card">
        <div className="row" style={{ marginBottom: 14 }}>
          <input
            placeholder={subTab === "audit" ? "Search action, actor, resource, or details..." : "Search error code, message, task, or root cause..."}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ maxWidth: 320 }}
          />
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)} style={{ maxWidth: 230 }}>
            <option value="ALL">All Projects</option>
            {projects.map((p) => (
              <option key={p.project_id} value={p.project_id}>
                {p.name}
              </option>
            ))}
          </select>

          {subTab === "audit" ? (
            <>
              <select value={resourceType} onChange={(e) => setResourceType(e.target.value)} style={{ maxWidth: 165 }}>
                {["ALL", "PROJECT", "REQUEST", "REQUIREMENT", "MILESTONE", "TASK", "APPROVAL", "EXECUTION", "FAILURE", "SESSION", "USER"].map((r) => (
                  <option key={r} value={r}>Resource: {r}</option>
                ))}
              </select>
              <select value={outcome} onChange={(e) => setOutcome(e.target.value)} style={{ maxWidth: 150 }}>
                {["ALL", "ALLOWED", "DENIED"].map((o) => (
                  <option key={o} value={o}>Outcome: {o}</option>
                ))}
              </select>
            </>
          ) : (
            <label className="row" style={{ margin: 0, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={unresolvedOnly}
                onChange={(e) => setUnresolvedOnly(e.target.checked)}
                style={{ width: "auto" }}
              />
              Unresolved only
            </label>
          )}

          <button className="secondary" onClick={() => void refresh()} disabled={loading}>
            Refresh
          </button>
        </div>

        {loading ? (
          <div className="muted">Loading logs...</div>
        ) : subTab === "audit" ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Resource</th>
                  <th>Outcome</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {auditLogs.map((l) => {
                  const open = expandedId === l.audit_id;
                  return (
                    <tr key={l.audit_id}>
                      <td className="muted">{fmtTime(l.created_at)}</td>
                      <td>{l.username || l.role_code || "system"}</td>
                      <td><strong>{l.action}</strong></td>
                      <td>
                        <div>{l.resource_type}</div>
                        <div className="muted">
                          {l.project_id ? (
                            <button className="link-btn" onClick={() => onOpenProject(l.project_id!)}>
                              {l.project_name || l.project_id.slice(0, 8)}
                            </button>
                          ) : (
                            l.resource_id?.slice(0, 24) || "?"
                          )}
                        </div>
                      </td>
                      <td>
                        <span className={`badge ${l.outcome === "ALLOWED" ? "ACTIVE" : "FAILED"}`}>{l.outcome}</span>
                      </td>
                      <td>
                        {l.details ? (
                          <>
                            <button
                              className="secondary"
                              style={{ padding: "3px 8px", fontSize: 11 }}
                              onClick={() => setExpandedId(open ? null : l.audit_id)}
                            >
                              {open ? "Hide" : "JSON"}
                            </button>
                            {open && <pre className="code-block" style={{ marginTop: 6 }}>{JSON.stringify(l.details, null, 2)}</pre>}
                          </>
                        ) : (
                          <span className="muted">?</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {auditLogs.length === 0 && (
                  <tr><td colSpan={6} className="muted">No audit logs match the current filter.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Category / Code</th>
                  <th>Project &amp; Task</th>
                  <th>Message</th>
                  <th>Status</th>
                  <th>Evidence</th>
                </tr>
              </thead>
              <tbody>
                {errorLogs.map((e) => {
                  const open = expandedId === e.error_id;
                  return (
                    <tr key={e.error_id}>
                      <td className="muted">{fmtTime(e.created_at)}</td>
                      <td>
                        <div><strong>{e.error_code}</strong></div>
                        <div className="muted">{e.error_category}{e.retryable ? " ? retryable" : ""}</div>
                      </td>
                      <td>
                        <div>{e.task_title || "?"}</div>
                        <div className="muted">
                          {e.project_id ? (
                            <button className="link-btn" onClick={() => onOpenProject(e.project_id!)}>
                              {e.project_name || e.project_id.slice(0, 8)}
                            </button>
                          ) : (
                            e.source_workflow_id || "?"
                          )}
                        </div>
                      </td>
                      <td>
                        <div>{e.error_message}</div>
                        {e.root_cause && <div className="muted">Root cause: {e.root_cause}</div>}
                        {e.corrective_action && <div className="muted">Action: {e.corrective_action}</div>}
                      </td>
                      <td>
                        <span className={`badge ${e.resolved_at ? "COMPLETED" : "FAILED"}`}>
                          {e.resolved_at ? "RESOLVED" : "OPEN"}
                        </span>
                      </td>
                      <td>
                        {e.evidence ? (
                          <>
                            <button
                              className="secondary"
                              style={{ padding: "3px 8px", fontSize: 11 }}
                              onClick={() => setExpandedId(open ? null : e.error_id)}
                            >
                              {open ? "Hide" : "JSON"}
                            </button>
                            {open && <pre className="code-block" style={{ marginTop: 6 }}>{JSON.stringify(e.evidence, null, 2)}</pre>}
                          </>
                        ) : (
                          <span className="muted">?</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {errorLogs.length === 0 && (
                  <tr><td colSpan={6} className="muted">No observability error logs match the current filter.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
