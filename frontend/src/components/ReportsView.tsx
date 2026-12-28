import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { ProjectSummary, ReportSummaryData } from "../types";

interface Props {
  onOpenProject: (projectId: string) => void;
}

const DATASETS = ["projects", "tasks", "approvals", "audit_logs", "errors"] as const;

export function ReportsView({ onOpenProject }: Props) {
  const [report, setReport] = useState<ReportSummaryData | null>(null);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string>("ALL");
  const [days, setDays] = useState<number>(14);
  const [exportDataset, setExportDataset] = useState<(typeof DATASETS)[number]>("tasks");
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [rep, proj] = await Promise.all([
        api.reportSummary({ project_id: projectId === "ALL" ? undefined : projectId, days }),
        api.listProjects(),
      ]);
      setReport(rep);
      setProjects(proj.projects);
    } catch (err) {
      setError(err instanceof ApiError ? `Failed to load report (${err.code})` : "Failed to load operational report.");
    } finally {
      setLoading(false);
    }
  }, [projectId, days]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleExport(fmt: "csv" | "json") {
    setExporting(true);
    setError(null);
    try {
      await api.downloadExport(exportDataset, fmt, projectId === "ALL" ? undefined : projectId);
    } catch (err) {
      setError(err instanceof ApiError ? `Export failed (${err.code})` : "Export failed.");
    } finally {
      setExporting(false);
    }
  }

  const maxStatusCount = Math.max(1, ...(report?.tasks_by_status.map((s) => s.count) || [1]));
  const completionPct =
    report && report.totals.tasks > 0 ? Math.round((report.totals.completed_tasks / report.totals.tasks) * 100) : 0;

  return (
    <div>
      {error && <div className="alert">{error}</div>}

      <div className="card">
        <div className="space-between">
          <div className="row">
            <select value={projectId} onChange={(e) => setProjectId(e.target.value)} style={{ maxWidth: 250 }}>
              <option value="ALL">Scope: All Projects</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
            <select value={days} onChange={(e) => setDays(Number(e.target.value))} style={{ maxWidth: 160 }}>
              <option value={7}>Window: 7 days</option>
              <option value={14}>Window: 14 days</option>
              <option value={30}>Window: 30 days</option>
              <option value={90}>Window: 90 days</option>
            </select>
            <button className="secondary" onClick={() => void load()} disabled={loading}>
              Refresh
            </button>
          </div>
          <div className="row">
            <select
              value={exportDataset}
              onChange={(e) => setExportDataset(e.target.value as (typeof DATASETS)[number])}
              style={{ maxWidth: 160 }}
            >
              {DATASETS.map((d) => (
                <option key={d} value={d}>
                  Export: {d}
                </option>
              ))}
            </select>
            <button className="secondary" disabled={exporting} onClick={() => void handleExport("csv")}>
              Download CSV
            </button>
            <button className="secondary" disabled={exporting} onClick={() => void handleExport("json")}>
              Download JSON
            </button>
          </div>
        </div>
      </div>

      {loading && !report ? (
        <div className="card muted">Generating report...</div>
      ) : report ? (
        <>
          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Tasks Completed</div>
              <div className="kpi-val">
                {report.totals.completed_tasks}/{report.totals.tasks}{" "}
                <span className="muted">({completionPct}%)</span>
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Active Tasks</div>
              <div className="kpi-val">{report.totals.active_tasks}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Artifacts Produced</div>
              <div className="kpi-val">{report.totals.artifacts}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Audit Events</div>
              <div className="kpi-val">{report.totals.audit_events}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Errors (Unresolved)</div>
              <div className="kpi-val">
                {report.totals.total_errors} <span className="muted">({report.totals.unresolved_errors})</span>
              </div>
            </div>
          </div>

          <div className="two-col">
            <div className="card">
              <h3 style={{ marginTop: 0 }}>Tasks by Status</h3>
              {report.tasks_by_status.length === 0 ? (
                <div className="muted">No tasks recorded.</div>
              ) : (
                report.tasks_by_status.map((item) => (
                  <div key={item.status} className="bar-row">
                    <div className="space-between" style={{ fontSize: 12 }}>
                      <span className={`badge ${item.status}`}>{item.status}</span>
                      <strong>{item.count}</strong>
                    </div>
                    <div className="bar-track">
                      <div className="bar-fill" style={{ width: `${Math.round((item.count / maxStatusCount) * 100)}%` }} />
                    </div>
                  </div>
                ))
              )}
            </div>

            <div className="card">
              <h3 style={{ marginTop: 0 }}>Approvals by Gate</h3>
              {report.approvals_by_gate.length === 0 ? (
                <div className="muted">No approval gates recorded in scope.</div>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>Gate</th>
                      <th>Total</th>
                      <th>Pending</th>
                      <th>Approved</th>
                      <th>Rejected</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.approvals_by_gate.map((g) => (
                      <tr key={g.gate_code}>
                        <td><strong>{g.gate_code}</strong></td>
                        <td>{g.total}</td>
                        <td>{g.pending}</td>
                        <td>{g.approved}</td>
                        <td>{g.rejected}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          <div className="two-col">
            <div className="card">
              <h3 style={{ marginTop: 0 }}>Tasks by Agent Role</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Role</th>
                      <th>Total</th>
                      <th>Completed</th>
                      <th>Active</th>
                      <th>Attention</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.tasks_by_role.map((r) => (
                      <tr key={r.role_code}>
                        <td><strong>{r.role_code}</strong></td>
                        <td>{r.total}</td>
                        <td>{r.completed}</td>
                        <td>{r.active}</td>
                        <td>{r.attention}</td>
                      </tr>
                    ))}
                    {report.tasks_by_role.length === 0 && (
                      <tr><td colSpan={5} className="muted">No tasks in scope.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="card">
              <h3 style={{ marginTop: 0 }}>Errors by Category &amp; Code</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Category</th>
                      <th>Code</th>
                      <th>Count</th>
                      <th>Unresolved</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.errors_by_category.map((e) => (
                      <tr key={`${e.error_category}-${e.error_code}`}>
                        <td>{e.error_category}</td>
                        <td><strong>{e.error_code}</strong></td>
                        <td>{e.count}</td>
                        <td>{e.unresolved}</td>
                      </tr>
                    ))}
                    {report.errors_by_category.length === 0 && (
                      <tr><td colSpan={4} className="muted">No errors recorded.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Project Health Breakdown</h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Project</th>
                    <th>Status</th>
                    <th>Completed / Total</th>
                    <th>Active</th>
                    <th>Attention</th>
                    <th>Open Failures</th>
                    <th>Artifacts</th>
                  </tr>
                </thead>
                <tbody>
                  {report.project_health.map((p) => (
                    <tr key={p.project_id}>
                      <td>
                        <button className="link-btn" onClick={() => onOpenProject(p.project_id)}>
                          {p.name}
                        </button>
                      </td>
                      <td><span className={`badge ${p.status}`}>{p.status}</span></td>
                      <td>{p.completed_tasks}/{p.total_tasks}</td>
                      <td>{p.active_tasks}</td>
                      <td>{p.attention_tasks}</td>
                      <td>{p.open_failures}</td>
                      <td>{p.artifact_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Daily Activity ({report.window_days} days)</h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Tasks Created</th>
                    <th>Tasks Completed</th>
                    <th>Errors Logged</th>
                    <th>Audit Events</th>
                  </tr>
                </thead>
                <tbody>
                  {report.daily_activity.map((d) => (
                    <tr key={d.day}>
                      <td>{d.day}</td>
                      <td>{d.tasks_created}</td>
                      <td>{d.tasks_completed}</td>
                      <td>{d.errors_logged}</td>
                      <td>{d.audit_events}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}
