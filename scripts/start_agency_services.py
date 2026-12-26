import json, os, secrets, subprocess, sys, time, urllib.request
from pathlib import Path
import psycopg as pg
from psycopg import sql

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SDIR = Path.home() / ".agency_of_agents"
LOG_DIR = SDIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PW = os.environ["PG_ADMIN_PW"]

WF_ROLES = {
    "WF-01": ["PM", "PM-01", "PM-02"],
    "WF-02": ["TL", "TL-01", "TL-02"],
    "WF-03": ["SA", "SA-01", "SA-02"],
    "WF-04": ["CS", "CS-01", "CS-02"],
    "WF-05": ["FE", "FE-01", "FE-02", "FE-03"],
    "WF-06": ["BE", "BE-01", "BE-02", "BE-03"],
    "WF-07": ["MA", "MA-01", "MA-02"],
    "WF-08": ["DO", "DO-01", "DO-02"],
    "WF-09": ["DB", "DB-01", "DB-02"],
    "WF-10": ["QA", "QA-01", "QA-02"],
    "WF-11": ["SE", "SE-01", "SE-02"],
    "WF-12": ["RC", "RC-01", "RC-02"],
}

def load_all_tokens() -> dict[str, str]:
    wf_tokens: dict[str, str] = {}
    for fn in sorted(SDIR.glob("*bearer_tokens.json")):
        wf_tokens.update(json.loads(fn.read_text(encoding="utf-8")))
    role_env: dict[str, str] = {}
    for wf, roles in WF_ROLES.items():
        raw = str(wf_tokens[wf]).strip()
        if raw.startswith("Bearer "):
            raw = raw[len("Bearer "):].strip()
        for r in roles:
            role_env[f"AGENCY_GW_CRED_{r.replace('-', '_')}"] = raw
    return role_env

def ensure_service_db_passwords() -> dict[str, str]:
    svc_file = SDIR / "service_db_passwords.json"
    pws = json.loads(svc_file.read_text(encoding="utf-8")) if svc_file.exists() else {}
    for fn in sorted(SDIR.glob("*password*.json")):
        data = json.loads(fn.read_text(encoding="utf-8"))
        for role in ("agency_llm_gateway", "agency_tool_executor"):
            if role in data and role not in pws:
                pws[role] = data[role]

    need_sync: dict[str, str] = {}
    for role in ("agency_llm_gateway", "agency_tool_executor"):
        candidate = pws.get(role)
        ok = False
        if candidate:
            try:
                with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user=role, password=candidate, connect_timeout=3):
                    ok = True
            except Exception:
                ok = False
        if not ok:
            candidate = secrets.token_urlsafe(24)
            pws[role] = candidate
            need_sync[role] = candidate

    if need_sync:
        with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
            with conn.cursor() as cur:
                for role, rpw in need_sync.items():
                    cur.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(role), sql.Literal(rpw)))
            conn.commit()
    svc_file.write_text(json.dumps(pws, indent=2) + "\n", encoding="utf-8")
    return pws

def wait_health(url: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last_err = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Health check failed for {url}: {last_err}")

def main() -> int:
    role_env = load_all_tokens()
    svc_pws = ensure_service_db_passwords()
    print(f"=== 1. Loaded {len(role_env)} Role Bearer Tokens & Verified Service DB Roles ===")

    base_env = os.environ.copy()
    base_env.pop("PG_ADMIN_PW", None)
    base_env["PYTHONPATH"] = str(ROOT)
    base_env.update(role_env)

    gw_env = {
        **base_env,
        "AGENCY_GATEWAY_API_ENABLED": "true",
        "AGENCY_GATEWAY_WORKER_ENABLED": "true",
        "AGENCY_GATEWAY_WORKER_ID": "GW-WORKER-1",
        "AGENCY_GATEWAY_DB_HOST": "127.0.0.1",
        "AGENCY_GATEWAY_DB_PORT": "5432",
        "AGENCY_GATEWAY_DB_NAME": "agency_db",
        "AGENCY_GATEWAY_DB_USER": "agency_llm_gateway",
        "AGENCY_GATEWAY_DB_PASSWORD": svc_pws["agency_llm_gateway"],
    }
    tool_env = {
        **base_env,
        "AGENCY_TOOL_API_ENABLED": "true",
        "AGENCY_TOOL_DB_HOST": "127.0.0.1",
        "AGENCY_TOOL_DB_PORT": "5432",
        "AGENCY_TOOL_DB_NAME": "agency_db",
        "AGENCY_TOOL_DB_USER": "agency_tool_executor",
        "AGENCY_TOOL_DB_PASSWORD": svc_pws["agency_tool_executor"],
    }

    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    gw_log = open(LOG_DIR / "llm_gateway.log", "ab")
    tool_log = open(LOG_DIR / "tool_executor.log", "ab")

    gw_proc = subprocess.Popen(
        [str(PYTHON), "-m", "uvicorn", "backend.llm_gateway.app:create_runtime_app", "--factory", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT), env=gw_env, stdout=gw_log, stderr=gw_log, creationflags=flags,
    )
    tool_proc = subprocess.Popen(
        [str(PYTHON), "-m", "uvicorn", "backend.tool_executor.app:create_runtime_app", "--factory", "--host", "127.0.0.1", "--port", "8001"],
        cwd=str(ROOT), env=tool_env, stdout=tool_log, stderr=tool_log, creationflags=flags,
    )
    (SDIR / "agency_service_pids.json").write_text(
        json.dumps({"llm_gateway": gw_proc.pid, "tool_executor": tool_proc.pid}, indent=2) + "\n", encoding="utf-8"
    )

    gw_h = wait_health("http://127.0.0.1:8000/health")
    tool_h = wait_health("http://127.0.0.1:8001/health")
    print(f"=== 2. Services Online ===")
    print(f"  :8000 (pid={gw_proc.pid}) -> {gw_h}")
    print(f"  :8001 (pid={tool_proc.pid}) -> {tool_h}")

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT enumlabel FROM pg_enum e JOIN pg_type t ON e.enumtypid=t.oid JOIN pg_namespace n ON t.typnamespace=n.oid WHERE n.nspname='tasks' AND t.typname='task_state' ORDER BY e.enumsortorder")
            print("\n=== 3. Queue Preflight ===")
            print("  task_state enum:", [r[0] for r in cur.fetchall()])
            cur.execute("SELECT status FROM projects.projects WHERE project_id=%s", ("530cb192-225e-4081-8e2f-cfcd14e5ea6a",))
            print("  ref project status:", cur.fetchone())
            cur.execute("SELECT slot_id, kind, enabled, execution_id FROM execution.slots ORDER BY slot_id")
            print("  slots:", cur.fetchall())
            cur.execute("SELECT state::text, COUNT(*) FROM execution.leases WHERE released_at IS NULL GROUP BY state::text")
            print("  unreleased leases:", cur.fetchall())
            cur.execute("SELECT status::text, COUNT(*) FROM tasks.tasks WHERE status::text IN ('CREATED','QUEUED','READY','RUNNING','ASSIGNED') GROUP BY status::text")
            print("  open/pending tasks:", cur.fetchall())
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

