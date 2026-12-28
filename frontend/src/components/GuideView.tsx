import { PageHeader, StatusBadge } from "./ui";

export function GuideView() {
  return (
    <div>
      <PageHeader
        title="Operator Guide & Naming Reference"
        description="Plain-English explanation of what each section does, what the numbers mean, and how the project and workflow names work."
      />

      <div className="card">
        <h3 style={{ marginTop: 0, fontSize: 15 }}>How work flows through the system</h3>
        <div className="guide-steps">
          <div className="guide-step">
            <span className="guide-step-num">STEP 1</span>
            <strong>Create a Project</strong>
            <p>Group goals, requests, requirements, milestones, and output files under one workspace.</p>
          </div>
          <div className="guide-step">
            <span className="guide-step-num">STEP 2</span>
            <strong>Assign Tasks to Roles</strong>
            <p>Break work into tasks assigned to specialist roles (PM, Architect, Frontend, Backend, QA, Security, etc.).</p>
          </div>
          <div className="guide-step">
            <span className="guide-step-num">STEP 3</span>
            <strong>Monitor Runs &amp; Approvals</strong>
            <p>Watch live runs in Tasks. High-risk actions pause at an approval gate until an Admin approves or declines.</p>
          </div>
          <div className="guide-step">
            <span className="guide-step-num">STEP 4</span>
            <strong>Review Files &amp; Reports</strong>
            <p>Inspect produced files inside the project, track progress in Reports, and verify audit history in Activity.</p>
          </div>
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0, fontSize: 15 }}>What each section is for</h3>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th style={{ width: 140 }}>Section</th>
                <th>What it is for</th>
                <th>When to use it</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>Projects</strong></td>
                <td>Your home screen showing system status, overall counts, and every project card.</td>
                <td>Start here to create a project, check overall completion, or click into a project&apos;s details.</td>
              </tr>
              <tr>
                <td><strong>Tasks</strong></td>
                <td>A cross-project list of every task, live worker runs, and recovery/retry controls.</td>
                <td>Open when you want to see what is running right now, filter work by role, retry a failed task, or cancel work.</td>
              </tr>
              <tr>
                <td><strong>Approvals</strong></td>
                <td>Human review queue for sensitive or gated operations (Gates 1 through 7).</td>
                <td>Open when a task is waiting on human sign-off before continuing or releasing.</td>
              </tr>
              <tr>
                <td><strong>Reports</strong></td>
                <td>Summary charts, completion percentages, role workloads, and CSV/JSON exports.</td>
                <td>Open when you want an overview of progress over the last 7?90 days or need to download data.</td>
              </tr>
              <tr>
                <td><strong>Activity</strong></td>
                <td>Permanent security audit trail and system error log.</td>
                <td>Open when you need to see who changed what, when a sign-in occurred, or why an error happened.</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div className="two-col">
        <div className="card">
          <h3 style={{ marginTop: 0, fontSize: 15 }}>Dashboard metrics explained</h3>
          <table>
            <thead>
              <tr>
                <th>Metric</th>
                <th>Meaning</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>System (Running / Paused)</strong></td>
                <td>Master switch controlling whether workers are allowed to pick up new tasks. Pausing stops new work from starting without deleting anything.</td>
              </tr>
              <tr>
                <td><strong>Projects</strong></td>
                <td>Total number of projects stored in the database (including verification and test projects).</td>
              </tr>
              <tr>
                <td><strong>Running now</strong></td>
                <td>How many worker slots are actively executing a task <em>at this exact second</em> (open leases).</td>
              </tr>
              <tr>
                <td><strong>Active (on project cards)</strong></td>
                <td>Tasks that are still open in a project&apos;s pipeline (queued, assigned, in progress, or under review). A project can have 10 active tasks even when <strong>Running now</strong> is 0 if no worker is actively running one right this moment.</td>
              </tr>
              <tr>
                <td><strong>Approvals</strong></td>
                <td>Pending human review items waiting for an Admin to approve or decline.</td>
              </tr>
              <tr>
                <td><strong>Issues</strong></td>
                <td>Unresolved failed tasks that need review, retry, or manual closure.</td>
              </tr>
              <tr>
                <td><strong>Files</strong></td>
                <td>Saved outputs (artifacts such as code, docs, or reports) generated by agents for that project.</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0, fontSize: 15 }}>Statuses explained</h3>
          <table>
            <thead>
              <tr>
                <th>Badge</th>
                <th>What it means</th>
              </tr>
            </thead>
            <tbody>
              <tr><td><StatusBadge status="CREATED" /></td><td>Project or task was created and has not been marked active or finished yet.</td></tr>
              <tr><td><StatusBadge status="PENDING" /></td><td>Waiting in queue for an available worker to pick it up.</td></tr>
              <tr><td><StatusBadge status="IN_PROGRESS" /></td><td>Currently being worked on by an assigned agent role.</td></tr>
              <tr><td><StatusBadge status="VALIDATING" /></td><td>Work is finished and currently going through automated checks.</td></tr>
              <tr><td><StatusBadge status="COMPLETED" /></td><td>Finished successfully (all work completed).</td></tr>
              <tr><td><StatusBadge status="PAUSED" /></td><td>Temporarily held; can be resumed later.</td></tr>
              <tr><td><StatusBadge status="BLOCKED" /></td><td>Stopped because it depends on another task, approval, or missing input.</td></tr>
              <tr><td><StatusBadge status="FAILED" /></td><td>Hit an error and stopped; can be retried or closed after review.</td></tr>
              <tr><td><StatusBadge status="CANCELLED" /></td><td>Intentionally stopped by an operator and will not run again.</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0, fontSize: 15 }}>Project &amp; system naming conventions (what the codes mean)</h3>
        <p className="muted" style={{ marginTop: 0, marginBottom: 12 }}>
          Existing verification projects keep their original technical names so test records stay traceable. Use this reference to read them quickly:
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th style={{ width: 220 }}>Term / Pattern</th>
                <th>Plain-English meaning</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><code className="inline">E2E</code> / <code className="inline">Smoke Test</code></td>
                <td><strong>End-to-End / Smoke Test:</strong> Automated test projects run to verify that the full pipeline works from start to finish before using it on real work.</td>
              </tr>
              <tr>
                <td><code className="inline">WF-00</code> to <code className="inline">WF-13</code></td>
                <td><strong>Workflow numbers:</strong> Each workflow runs a specialist agent group ? <code className="inline">WF-00</code> is the main orchestrator, <code className="inline">WF-01..04</code> handle early planning/architecture/dev, <code className="inline">WF-07..09</code> handle Mobile, DevOps, and Database (DBA), <code className="inline">WF-10..12</code> handle QA, Security, and Root Cause Analysis (RCA), and <code className="inline">WF-13</code> handles verification and release.</td>
              </tr>
              <tr>
                <td><code className="inline">MDDBA</code></td>
                <td>Shorthand for the combined <strong>Mobile, DevOps, and Database (DBA)</strong> agent test group (<code className="inline">WF-07</code>?<code className="inline">WF-09</code>).</td>
              </tr>
              <tr>
                <td><code className="inline">QA / Security / RCA</code></td>
                <td><strong>Quality Assurance</strong> (testing), <strong>Security</strong> (vulnerability &amp; policy checks), and <strong>Root Cause Analysis</strong> (diagnosing why something failed).</td>
              </tr>
              <tr>
                <td><code className="inline">Wave-1</code> / <code className="inline">Phase 4</code> / <code className="inline">Phase 5</code></td>
                <td>Development milestones tested during setup: Phase 4 verified the LLM Gateway, Phase 5 verified the Tool Executor, and Wave-1 verified the first multi-agent chain.</td>
              </tr>
              <tr>
                <td><code className="inline">Gateway</code> / <code className="inline">Ollama</code> / <code className="inline">Tool Executor</code></td>
                <td>The three local background services powering agents: <strong>Gateway (:8000)</strong> routes AI prompts to <strong>Ollama</strong> (local AI models), and <strong>Tool Executor (:8001)</strong> safely runs file and command tools inside project workspaces.</td>
              </tr>
              <tr>
                <td><code className="inline">AG01</code> ? <code className="inline">AG07</code> (Gate 1?7)</td>
                <td><strong>Approval Gates:</strong> Built-in checkpoints that require an Admin to approve sensitive steps (such as architecture sign-off, database changes, or releases) before agents proceed.</td>
              </tr>
              <tr>
                <td>Hex suffix (e.g. <code className="inline">970dda7a</code>, <code className="inline">530cb192</code>)</td>
                <td>A short random ID automatically attached to test runs so repeated verification runs do not collide with each other.</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0, fontSize: 15 }}>Inside a project: what the 7 tabs mean</h3>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th style={{ width: 150 }}>Project tab</th>
                <th>Purpose</th>
              </tr>
            </thead>
            <tbody>
              <tr><td><strong>Tasks</strong></td><td>Individual units of work assigned to agent roles, with status, priority, retry, and cancel actions.</td></tr>
              <tr><td><strong>Requests</strong></td><td>High-level user asks (new feature, bug fix, setup, research) logged against the project.</td></tr>
              <tr><td><strong>Requirements</strong></td><td>Formal specifications (<code className="inline">REQ-01</code>, etc.) defining what must be built and verified.</td></tr>
              <tr><td><strong>Milestones</strong></td><td>Target checkpoints and due dates tracking major phases of the project.</td></tr>
              <tr><td><strong>Approvals</strong></td><td>Approval gate decisions specifically tied to this project.</td></tr>
              <tr><td><strong>Issues</strong></td><td>Failed task records for this project, where you can retry the task or close the issue.</td></tr>
              <tr><td><strong>Files</strong></td><td>Versioned artifacts produced by agents inside the project workspace.</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
