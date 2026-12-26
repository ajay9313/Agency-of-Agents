import argparse, json, os, sys, time, urllib.request, uuid
from pathlib import Path
import psycopg as pg

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.workspace import create_workspace

SDIR = Path.home() / ".agency_of_agents"
PW = os.environ["PG_ADMIN_PW"]
SETTLED = {"VALIDATING", "UNDER_REVIEW", "COMPLETED", "WAITING_FOR_SUBTASKS", "BLOCKED", "FAILED", "TIMED_OUT", "REJECTED", "CANCELLED"}
SUCCESS_STATES = {"VALIDATING", "COMPLETED"}

ROLE_TASKS = [
    ("QA", "QA Lead E2E Smoke Plan", "Review repository/app.py and produce a concise QA summary with NO delegations. Include one small pytest file in code_files at relative_path 'test_e2e_qa_smoke.py' verifying add(2, 3) == 5.", "Valid QA output JSON with test_e2e_qa_smoke.py in code_files."),
    ("QA-01", "QA-01 Unit Test Design", "Design 2 concise unit test cases for repository/app.py and include one small pytest file in code_files at relative_path 'test_e2e_qa01_units.py' testing add() and divide().", "Valid QA-01 output JSON with test_e2e_qa01_units.py in code_files."),
    ("QA-02", "QA-02 Verification Audit", "Audit test readiness for repository/app.py and return a concise QA-02 verification report (docs only, no code writes).", "Valid QA-02 output JSON and docs artifact."),
    ("SE", "Security Lead Posture Review", "Perform a concise security posture review of repository/app.py with NO delegations and return a valid SE output JSON.", "Valid SE output JSON and docs artifact."),
    ("SE-01", "Security Secret Scan", "Scan repository/app.py for hardcoded secrets and return a CLEAN SE-01 scan report with zero matches.", "Valid SE-01 output JSON and docs artifact."),
    ("SE-02", "Security Code Review", "Review repository/app.py input handling and return an APPROVED SE-02 review report with result_status SUCCESS and concise hardening notes.", "Valid SE-02 output JSON and docs artifact."),
    ("RC", "RCA Lead Incident Summary", "Write a concise root cause analysis for a simulated ZeroDivisionError in repository/app.py divide() with NO delegations.", "Valid RC output JSON and docs artifact."),
    ("RC-01", "RCA Timeline Investigation", "Reconstruct a 2-step incident timeline (step_order 1 and 2) for a simulated ZeroDivisionError in repository/app.py.", "Valid RC-01 output JSON and docs artifact."),
    ("RC-02", "RCA Containment Verification", "Verify containment of the simulated ZeroDivisionError issue and return a CONTAINED RC-02 review report.", "Valid RC-02 output JSON and docs artifact."),
]

def check_health(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as resp:
        assert resp.status == 200, f"{url} returned {resp.status}"
        return json.loads(resp.read().decode("utf-8"))

def verify_and_release_reconciling(project_id: str, t0: float) -> list[str]:
    released: list[str] = []
    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as aconn:
        with aconn.cursor() as acur:
            acur.execute(
                """
                SELECT l.execution_id, l.lease_epoch, l.role_code, l.owner_id, l.created_at, s.agent_execution_id
                FROM execution.leases l
                JOIN execution.agent_starts s
                  ON s.execution_id = l.execution_id AND s.lease_epoch = l.lease_epoch
                JOIN execution.task_results r
                  ON r.execution_id = l.execution_id AND r.lease_epoch = l.lease_epoch
                WHERE l.project_id = %s
                  AND l.state IN ('STOPPING', 'RECONCILING')
                  AND l.released_at IS NULL
                  AND r.processed_at IS NOT NULL
                ORDER BY l.created_at
                """,
                (project_id,),
            )
            candidates = acur.fetchall()

        if not candidates:
            return released

        with pg.connect(host="127.0.0.1", port=5432, dbname="n8n_db", user="postgres", password=PW) as nconn:
            for exec_id, epoch, role_code, owner_id, lease_created, agent_exec_id in candidates:
                parent_exec_id = owner_id[6:] if str(owner_id).startswith("WF-00:") else None
                if not parent_exec_id or not agent_exec_id:
                    continue
                with nconn.cursor() as ncur:
                    ncur.execute(
                        'SELECT id::text, status, finished, "stoppedAt" FROM execution_entity WHERE id::text = ANY(%s)',
                        ([str(parent_exec_id), str(agent_exec_id)],),
                    )
                    emap = {r[0]: r[1:] for r in ncur.fetchall()}
                p_info = emap.get(str(parent_exec_id))
                a_info = emap.get(str(agent_exec_id))
                if not (p_info and a_info):
                    continue
                if p_info[0] != "success" or not p_info[1] or a_info[0] != "success" or not a_info[1]:
                    continue
                stopped_at = max(t for t in (p_info[2], a_info[2], lease_created) if t is not None)
                evidence_ref = f"n8n_db verified: exec {parent_exec_id} (success), exec {agent_exec_id} (success)"
                with aconn.cursor() as acur:
                    acur.execute(
                        """
                        INSERT INTO execution.release_evidence (
                            execution_id, lease_epoch, stopped_at,
                            effects_reconciled, evidence_ref, verified_by, verified_at
                        )
                        VALUES (%s, %s, %s, TRUE, %s, session_user, clock_timestamp())
                        ON CONFLICT (execution_id, lease_epoch) DO NOTHING
                        """,
                        (exec_id, epoch, stopped_at, evidence_ref),
                    )
                    acur.execute("SELECT execution.release_verified_attempt(%s, %s)", (exec_id, epoch))
                    acur.execute("SELECT tasks.refresh_queue_eligibility()")
                aconn.commit()
                elapsed = int(time.time() - t0)
                print(f"  [{elapsed:4d}s] {role_code:5s}: VERIFIED & RELEASED (n8n {parent_exec_id}/{agent_exec_id})", flush=True)
                released.append(role_code)
    return released

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true", help="Resume the latest manifest project instead of creating a new one.")
    parser.add_argument("--retry-roles", default="", help="Comma-separated roles to enqueue fresh retry tasks for when using --resume.")
    parser.add_argument("--timeout", type=int, default=1500, help="Max watch duration in seconds.")
    args = parser.parse_args()

    print("=== 1. Service Health & Queue Preflight ===")
    gw = check_health("http://127.0.0.1:8000/health")
    tl = check_health("http://127.0.0.1:8001/health")
    print(f"  :8000 alive={gw.get('status')} worker={gw.get('worker_enabled')} slots={gw.get('slots')}")
    print(f"  :8001 alive={tl.get('status')} tools={tl.get('enabled_tool_count')} grants={tl.get('role_grant_count')}")

    roles = [r for r, _, _, _ in ROLE_TASKS]
    manifest_path = SDIR / "qa_security_rca_e2e_test.json"

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT enabled FROM execution.dispatch_control WHERE singleton = TRUE")
            dc = cur.fetchone()
            print(f"  dispatch_control.enabled={dc[0] if dc else None}")
            if not dc or not dc[0]:
                print("ERROR: execution.dispatch_control is disabled.")
                return 1

            cur.execute("SELECT role_code, restrictions FROM agents.role_tools WHERE role_code = ANY(%s) AND tool_code = 'workspace.write_file' AND is_allowed = TRUE ORDER BY role_code", (roles,))
            grants = dict(cur.fetchall())
            for r in roles:
                subdirs = (grants.get(r) or {}).get("allowed_subdirs", [])
                if r in ("QA", "QA-01") and "tests" not in subdirs:
                    print(f"PREFLIGHT STOP: {r} missing 'tests' in allowed_subdirs.")
                    return 2

    if args.resume:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        project_id = manifest["project_id"]
        ws_path = Path(manifest["workspace_path"])
        repo_path = ws_path / "repository"
        task_map = manifest["tasks"]
        print(f"\n=== 2. Resuming Existing E2E Project ===\n  project_id: {project_id}\n  workspace : {ws_path}")
        retry_list = [x.strip() for x in args.retry_roles.split(",") if x.strip()]
        if retry_list:
            role_spec_map = {r: (title, instr, ac) for r, title, instr, ac in ROLE_TASKS}
            with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
                with conn.cursor() as cur:
                    new_ids = []
                    for r in retry_list:
                        title, instr, ac = role_spec_map[r]
                        cur.execute(
                            "INSERT INTO tasks.tasks (project_id, assigned_role_code, title, instruction, acceptance_criteria, status) VALUES (%s, %s, %s, %s, %s, 'CREATED') RETURNING task_id, correlation_id",
                            (project_id, r, title + " (Retry)", instr, ac),
                        )
                        tid, cid = cur.fetchone()
                        new_ids.append(tid)
                        task_map[r] = {"task_id": str(tid), "correlation_id": str(cid), "status": "PENDING"}
                    cur.execute("UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = ANY(%s) AND status = 'CREATED'", (new_ids,))
                    cur.execute("SELECT tasks.refresh_queue_eligibility()")
                    elig = cur.fetchone()[0]
                conn.commit()
            manifest["tasks"] = task_map
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            print(f"  Enqueued retry tasks for {retry_list} (refresh_queue_eligibility={elig})")
    else:
        with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT execution_id, role_code, state::text FROM execution.leases WHERE released_at IS NULL")
                open_leases = cur.fetchall()
                cur.execute("SELECT task_id, assigned_role_code, status::text FROM tasks.tasks WHERE status::text IN ('PENDING','ASSIGNED','IN_PROGRESS')")
                open_tasks = cur.fetchall()
                if open_leases or open_tasks:
                    print(f"ERROR: Queue not clean. open_leases={open_leases}, open_tasks={open_tasks}")
                    return 1

        project_id = str(uuid.uuid4())
        ws = create_workspace(project_id)
        ws_path = Path(ws["workspace_path"])
        repo_path = Path(ws["repository_path"])
        (repo_path / "app.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n"
            "def divide(a: float, b: float) -> float:\n    if b == 0:\n        raise ValueError('division by zero')\n    return a / b\n",
            encoding="utf-8",
        )
        print(f"\n=== 2. Created E2E Project & Workspace ===\n  project_id: {project_id}\n  workspace : {ws_path}")

        task_map = {}
        with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO projects.projects (project_id, name, description, status, workspace_path, repository_path) VALUES (%s, %s, %s, 'CREATED', %s, %s)",
                    (project_id, "E2E QA Security RCA Verification", "Live E2E verification for WF-10, WF-11, and WF-12 roles.", str(ws_path), str(repo_path)),
                )
                for role, title, instr, ac in ROLE_TASKS:
                    cur.execute(
                        "INSERT INTO tasks.tasks (project_id, assigned_role_code, title, instruction, acceptance_criteria, status) VALUES (%s, %s, %s, %s, %s, 'CREATED') RETURNING task_id, correlation_id",
                        (project_id, role, title, instr, ac),
                    )
                    tid, cid = cur.fetchone()
                    task_map[role] = {"task_id": str(tid), "correlation_id": str(cid), "status": "PENDING"}
                cur.execute("UPDATE tasks.tasks SET status = 'PENDING' WHERE project_id = %s AND status = 'CREATED'", (project_id,))
                cur.execute("SELECT tasks.refresh_queue_eligibility()")
                eligible = cur.fetchone()[0]
            conn.commit()
        print(f"  Enqueued 9 tasks (refresh_queue_eligibility={eligible})")
        manifest = {"project_id": project_id, "workspace_path": str(ws_path), "tasks": task_map}
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print("\n=== 3. Watching Live Execution & Auto-Verifying Completed Leases (Max 25m) ===")
    t0 = time.time()
    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT assigned_role_code, status::text FROM tasks.tasks WHERE project_id = %s ORDER BY created_at ASC", (project_id,))
            last_state = dict(cur.fetchall())
    print("  Initial states:", {r: last_state.get(r) for r in roles}, flush=True)

    deadline = t0 + args.timeout
    while time.time() < deadline:
        verify_and_release_reconciling(project_id, t0)
        with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT assigned_role_code, status::text FROM tasks.tasks WHERE project_id = %s ORDER BY created_at ASC", (project_id,))
                rows = dict(cur.fetchall())
                cur.execute("SELECT COUNT(*) FROM execution.leases WHERE project_id = %s AND released_at IS NULL", (project_id,))
                open_lease_cnt = cur.fetchone()[0]
                cur.execute("SELECT request_id, prompt_version, error_code FROM llm.requests WHERE project_id = %s AND status = 'RECONCILING' LIMIT 1", (project_id,))
                rec_llm = cur.fetchone()
        for r in roles:
            st = rows.get(r, "UNKNOWN")
            if st != last_state.get(r):
                elapsed = int(time.time() - t0)
                print(f"  [{elapsed:4d}s] {r:5s}: {last_state.get(r)} -> {st}", flush=True)
                last_state[r] = st
                if r in task_map:
                    task_map[r]["status"] = st
        if rec_llm:
            print(f'  [FAIL-FAST] LLM request entered RECONCILING: {rec_llm}', flush=True)
            break
        if all(last_state.get(r) in SETTLED for r in roles) and open_lease_cnt == 0:
            break
        time.sleep(5)

    print("\n=== 4. Results & Disk Artifact Audit ===")
    results: dict[str, tuple] = {}
    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (t.assigned_role_code) t.assigned_role_code, t.status::text, tr.result_status, tr.processed_task_state,
                       COALESCE(jsonb_array_length(tr.payload->'result'->'written_artifacts'), 0) AS art_cnt, tr.payload->'errors'
                FROM tasks.tasks t
                LEFT JOIN execution.leases l ON l.task_id = t.task_id
                LEFT JOIN execution.task_results tr ON tr.execution_id = l.execution_id AND tr.lease_epoch = l.lease_epoch
                WHERE t.project_id = %s
                ORDER BY t.assigned_role_code, t.created_at DESC, tr.received_at DESC NULLS LAST
                """,
                (project_id,),
            )
            for r_code, t_st, r_st, p_st, a_cnt, errs in cur.fetchall():
                results[r_code] = (t_st, r_st, p_st, a_cnt, errs)

    all_ok = True
    for r in roles:
        t_st, r_st, p_st, a_cnt, errs = results.get(r, (last_state.get(r), None, None, 0, None))
        ok = (t_st in SUCCESS_STATES) and (r_st == "SUCCESS") and (a_cnt >= (2 if r in ("QA", "QA-01") else 1))
        all_ok = all_ok and ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {r:5s} | task={str(t_st):12s} | result={str(r_st):8s} | written_artifacts={a_cnt} | errors={errs}")

    docs_files = sorted(str(p.relative_to(ws_path)).replace("\\", "/") for p in (ws_path / "docs").rglob("*") if p.is_file()) if (ws_path / "docs").exists() else []
    tests_files = sorted(str(p.relative_to(ws_path)).replace("\\", "/") for p in (ws_path / "tests").rglob("*") if p.is_file()) if (ws_path / "tests").exists() else []
    repo_files = sorted(str(p.relative_to(ws_path)).replace("\\", "/") for p in repo_path.rglob("*") if p.is_file() and ".git" not in p.parts)
    print(f"\n  docs/  files ({len(docs_files)}): {docs_files}")
    print(f"  tests/ files ({len(tests_files)}): {tests_files}")
    print(f"  repo/  files ({len(repo_files)}): {repo_files}")

    boundary_ok = (repo_files == ["repository/app.py"]) and len(docs_files) >= 9 and len(tests_files) >= 2
    manifest["summary"] = {"all_roles_ok": all_ok, "boundary_ok": boundary_ok, "docs_count": len(docs_files), "tests_count": len(tests_files)}
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"\n  OVERALL E2E PASS: {all_ok and boundary_ok} (elapsed={int(time.time() - t0)}s)")
    return 0 if (all_ok and boundary_ok) else 1

if __name__ == "__main__":
    raise SystemExit(main())
