import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { fmtShortDate, gateLabel, humanizeCode, roleLabel, statusLabel, statusTone } from "../labels";
import type { ProjectSummary, ReportSummaryData } from "../types";

interface Props {
  onOpenProject: (projectId: string) => void;
}

const DATASET_OPTIONS = [
  ["projects", "Projects"],
  ["tasks", "Tasks"],
  ["approvals", "Approvals"],
  ["audit_logs", "Activity"],
  ["errors", "Errors"],
] as const;

export function ReportsView({ onOpenProject }: Props) {
  const [report, setReport] = useState<ReportSummaryData | null>(null);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string>("ALL");
  const [days, setDays] = useState<number>(14);
  const [exportDataset, setExportDataset] = useState<(typeof DATASET_OPTIONS)[number][0]>("tasks");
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
    } catch {
      setError("Could not load report.");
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
    } catch {
      setError("Download failed.");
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
            <select value={projectId} onChange={(e) => setProjectId(e.target.value)} style={{ maxWidth: 240 }}>
              <option value="ALL">All projects</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
            <select value={days} onChange={(e) => setDays(Number(e.target.value))} style={{ maxWidth: 150 }}>
              <option value={7}>Last 7 days</option>
              <option value={14}>Last 14 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </select>
            <button className="secondary small" onClick={() => void load()} disabled={loading}>
              Refresh
            </button>
          </div>
          <div className="row">
            <select
              value={exportDataset}
              onChange={(e) => setExportDataset(e.target.value as (typeof DATASET_OPTIONS)[number][0])}
              style={{ maxWidth: 145 }}
            >
              {DATASET_OPTIONS.map(([val, label]) => (
                <option key={val} value={val}>
                  {label}
                </option>
              ))}
            </select>
            <button className="secondary small" disabled={exporting} onClick={() => void handleExport("csv")}>
              CSV
            </button>
            <button className="secondary small" disabled={exporting} onClick={() => void handleExport("json")}>
              JSON
            </button>
          </div>
        </div>
      </div>

      {loading && !report ? (
        <div className="card muted">Building report...</div>
      ) : report ? (
        <>
          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Completed</div>
              <div className="kpi-val">
                {report.totals.completed_tasks}
                <span className="kpi-sub">of {report.totals.tasks} ({completionPct}%)</span>
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">In progress</div>
              <div className="kpi-val">{report.totals.active_tasks}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Files created</div>
              <div className="kpi-val">{report.totals.artifacts}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Activity events</div>
              <div className="kpi-val">{report.totals.audit_events}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Open errors</div>
              <div className="kpi-val">{report.totals.unresolved_errors}</div>
            </div>
          </div>

          <div className="two-col">
            <div className="card">
              <h3 style={{ marginTop: 0, fontSize: 15 }}>Tasks by status</h3>
              {report.tasks_by_status.length === 0 ? (
                <div className="muted">No tasks yet.</div>
              ) : (
                report.tasks_by_status.map((item) => (
                  <div key={item.status} className="bar-row">
                    <div className="space-between" style={{ fontSize: 12 }}>
                      <span className={`badge ${statusTone(item.status)}`}>{statusLabel(item.status)}</span>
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
              <h3 style={{ marginTop: 0, fontSize: 15 }}>Approvals summary</h3>
              {report.approvals_by_gate.length === 0 ? (
                <div className="muted">No approvals recorded yet.</div>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>Gate</th>
                      <th>Waiting</th>
                      <th>Approved</th>
                      <th>Declined</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.approvals_by_gate.map((g) => (
                      <tr key={g.gate_code}>
                        <td title={g.gate_code}>{gateLabel(g.gate_code)}</td>
                        <td>{g.pending || "?"}</td>
                        <td>{g.approved || "?"}</td>
                        <td>{g.rejected || "?"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0, fontSize: 15 }}>Project progress</h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Project</th>
                    <th>Status</th>
                    <th>Done</th>
                    <th>Active</th>
                    <th>Issues</th>
                    <th>Files</th>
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
                      <td><span className={`badge ${statusTone(p.status)}`}>{statusLabel(p.status)}</span></td>
                      <td>{p.completed_tasks}/{p.total_tasks}</td>
                      <td>{p.active_tasks || "?"}</td>
                      <td>{p.open_failures || "?"}</td>
                      <td>{p.artifact_count || "?"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <details className="card disclosure" style={{ marginTop: 0, borderTop: "1px solid var(--border)" }}>
            <summary>More breakdowns (by role, error type &amp; daily activity)</summary>
            <div className="disclosure-body">
              <div className="two-col">
                <div>
                  <h4 style={{ marginTop: 0 }}>Work by role</h4>
                  <table>
                    <thead>
                      <tr><th>Role</th><th>Total</th><th>Done</th><th>Active</th></tr>
                    </thead>
                    <tbody>
                      {report.tasks_by_role.map((r) => (
                        <tr key={r.role_code}>
                          <td title={r.role_code}>{roleLabel(r.role_code)}</td>
                          <td>{r.total}</td>
                          <td>{r.completed || "?"}</td>
                          <td>{r.active || "?"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div>
                  <h4 style={{ marginTop: 0 }}>Error types</h4>
                  <table>
                    <thead>
                      <tr><th>Type</th><th>Count</th><th>Open</th></tr>
                    </thead>
                    <tbody>
                      {report.errors_by_category.map((e) => (
                        <tr key={`${e.error_category}-${e.error_code}`}>
                          <td title={e.error_code}>{humanizeCode(e.error_category)}</td>
                          <td>{e.count}</td>
                          <td>{e.unresolved || "?"}</td>
                        </tr>
                      ))}
                      {report.errors_by_category.length === 0 && (
                        <tr><td colSpan={3} className="muted">No errors recorded.</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              <h4 style={{ marginBottom: 6 }}>Daily activity</h4>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>Date</th><th>Added</th><th>Done</th><th>Errors</th><th>Events</th></tr>
                  </thead>
                  <tbody>
                    {report.daily_activity.map((d) => (
                      <tr key={d.day}>
                        <td>{fmtShortDate(d.day)}</td>
                        <td>{d.tasks_created || "?"}</td>
                        <td>{d.tasks_completed || "?"}</td>
                        <td>{d.errors_logged || "?"}</td>
                        <td>{d.audit_events || "?"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </details>
        </>
      ) : null}
    </div>
  );
}
