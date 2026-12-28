import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import {
  actionLabel,
  fmtShortTime,
  humanizeCode,
  outcomeLabel,
  RESOURCE_TYPE_OPTIONS,
  resourceLabel,
} from "../labels";
import type { AuditLogItem, ErrorLogItem, ProjectSummary } from "../types";
import { PageHeader, StatusBadge } from "./ui";

interface Props {
  onOpenGuide: () => void;
  onOpenProject: (projectId: string) => void;
}

export function LogsView({ onOpenProject , onOpenGuide }: Props) {
  const [subTab, setSubTab] = useState<"activity" | "errors">("activity");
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
      if (subTab === "activity") {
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
    } catch {
      setError("Could not load activity.");
    } finally {
      setLoading(false);
    }
  }, [subTab, projectId, outcome, resourceType, unresolvedOnly, search]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  function switchSubTab(next: "activity" | "errors") {
    setExpandedId(null);
    setSubTab(next);
  }

  return (
    <div>
      <PageHeader title="Activity" description="Permanent audit trail of user and system actions alongside recorded execution errors." onOpenGuide={onOpenGuide} />
      {error && <div className="alert">{error}</div>}

      <div className="tabs">
        <button className={`tab ${subTab === "activity" ? "active" : ""}`} onClick={() => switchSubTab("activity")}>
          Activity
        </button>
        <button className={`tab ${subTab === "errors" ? "active" : ""}`} onClick={() => switchSubTab("errors")}>
          Errors
        </button>
      </div>

      <div className="card">
        <div className="row" style={{ marginBottom: 14 }}>
          <input
            placeholder="Search..."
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

          {subTab === "activity" ? (
            <>
              <select value={resourceType} onChange={(e) => setResourceType(e.target.value)} style={{ maxWidth: 145 }}>
                {RESOURCE_TYPE_OPTIONS.map((r) => (
                  <option key={r} value={r}>{resourceLabel(r)}</option>
                ))}
              </select>
              <select value={outcome} onChange={(e) => setOutcome(e.target.value)} style={{ maxWidth: 130 }}>
                <option value="ALL">All results</option>
                <option value="ALLOWED">OK</option>
                <option value="DENIED">Blocked</option>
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
              Open only
            </label>
          )}

          <button className="secondary small" onClick={() => void refresh()} disabled={loading}>
            Refresh
          </button>
        </div>

        {loading ? (
          <div className="muted">Loading...</div>
        ) : subTab === "activity" ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Who</th>
                  <th>What happened</th>
                  <th>Result</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {auditLogs.map((l) => {
                  const open = expandedId === l.audit_id;
                  return (
                    <tr key={l.audit_id}>
                      <td className="muted">{fmtShortTime(l.created_at)}</td>
                      <td>{l.username || l.role_code || "System"}</td>
                      <td>
                        <div><strong>{actionLabel(l.action)}</strong></div>
                        <div className="muted">
                          {resourceLabel(l.resource_type)}
                          {l.project_id ? (
                            <>
                              {" ? "}
                              <button className="link-btn" onClick={() => onOpenProject(l.project_id!)}>
                                {l.project_name || "Project"}
                              </button>
                            </>
                          ) : null}
                        </div>
                      </td>
                      <td>
                        <StatusBadge status={l.outcome} label={outcomeLabel(l.outcome)} />
                      </td>
                      <td>
                        {l.details ? (
                          <>
                            <button
                              className="secondary small"
                              onClick={() => setExpandedId(open ? null : l.audit_id)}
                            >
                              {open ? "Hide" : "View"}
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
                  <tr><td colSpan={5} className="muted">No activity yet.</td></tr>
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
                  <th>Error</th>
                  <th>Project / Task</th>
                  <th>Status</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {errorLogs.map((e) => {
                  const open = expandedId === e.error_id;
                  return (
                    <tr key={e.error_id}>
                      <td className="muted">{fmtShortTime(e.created_at)}</td>
                      <td>
                        <div>{e.error_message || humanizeCode(e.error_code)}</div>
                        <div className="muted">{humanizeCode(e.error_category)}</div>
                      </td>
                      <td>
                        <div>{e.task_title || "?"}</div>
                        {e.project_id && (
                          <div className="muted">
                            <button className="link-btn" onClick={() => onOpenProject(e.project_id!)}>
                              {e.project_name || "Project"}
                            </button>
                          </div>
                        )}
                      </td>
                      <td>
                        <StatusBadge tone={e.resolved_at ? "ok" : "danger"} label={e.resolved_at ? "Resolved" : "Open"} />
                      </td>
                      <td>
                        {(e.evidence || e.root_cause || e.corrective_action) ? (
                          <>
                            <button
                              className="secondary small"
                              onClick={() => setExpandedId(open ? null : e.error_id)}
                            >
                              {open ? "Hide" : "View"}
                            </button>
                            {open && (
                              <pre className="code-block" style={{ marginTop: 6 }}>
                                {JSON.stringify(
                                  {
                                    code: e.error_code,
                                    root_cause: e.root_cause,
                                    fix: e.corrective_action,
                                    evidence: e.evidence,
                                  },
                                  null,
                                  2
                                )}
                              </pre>
                            )}
                          </>
                        ) : (
                          <span className="muted">?</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {errorLogs.length === 0 && (
                  <tr><td colSpan={5} className="muted">No errors recorded.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
