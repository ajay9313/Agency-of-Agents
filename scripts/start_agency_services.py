import hashlib, json, os, secrets, subprocess, sys, time, urllib.request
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

SERVICE_DB_ROLES = ("agency_llm_gateway", "agency_tool_executor", "agency_control_plane")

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


def stop_previous_services() -> None:
    pid_file = SDIR / "agency_service_pids.json"
    if not pid_file.exists():
        return
    try:
        pids = json.loads(pid_file.read_text(encoding="utf-8"))
    except Exception:
        return
    for name, pid in pids.items():
        if isinstance(pid, int) and pid > 0:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F", "/T"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    time.sleep(0.6)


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
        for role in SERVICE_DB_ROLES:
            if role in data and role not in pws:
                pws[role] = data[role]

    need_sync: dict[str, str] = {}
    for role in SERVICE_DB_ROLES:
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


def ensure_control_plane_operators() -> dict[str, dict]:
    sys.path.insert(0, str(ROOT))
    from backend.control_plane.auth import hash_password, verify_password

    tok_file = SDIR / "control_plane_tokens.json"
    stored = json.loads(tok_file.read_text(encoding="utf-8")) if tok_file.exists() else {}
    profiles = (
        ("agency_operator", True),
        ("agency_requester", False),
    )

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            for username, is_admin in profiles:
                existing = stored.get(username, {})
                raw_password = existing.get("password")
                if not raw_password or len(str(raw_password)) < 12:
                    raw_password = secrets.token_urlsafe(14)

                cur.execute("SELECT user_id, password_hash FROM security.users WHERE username = %s", (username,))
                row = cur.fetchone()
                if row and verify_password(str(raw_password), str(row[1] or "")):
                    user_id = str(row[0])
                    cur.execute(
                        "UPDATE security.users SET is_admin = %s, is_enabled = TRUE, failed_login_attempts = 0, locked_until = NULL, updated_at = clock_timestamp() WHERE user_id = %s",
                        (is_admin, user_id),
                    )
                else:
                    pw_hash = hash_password(str(raw_password))
                    cur.execute(
                        """
                        INSERT INTO security.users (username, password_hash, is_admin, is_enabled)
                        VALUES (%s, %s, %s, TRUE)
                        ON CONFLICT (username) DO UPDATE
                        SET password_hash = EXCLUDED.password_hash,
                            is_admin = EXCLUDED.is_admin,
                            is_enabled = TRUE,
                            failed_login_attempts = 0,
                            locked_until = NULL,
                            updated_at = clock_timestamp()
                        RETURNING user_id
                        """,
                        (username, pw_hash, is_admin),
                    )
                    user_id = str(cur.fetchone()[0])

                raw_token = existing.get("token")
                valid = False
                if raw_token:
                    thash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
                    cur.execute(
                        """
                        SELECT 1 FROM security.sessions
                        WHERE user_id = %s AND token_hash = %s
                          AND revoked_at IS NULL AND expires_at > clock_timestamp() + INTERVAL '2 hours'
                        """,
                        (user_id, thash),
                    )
                    valid = cur.fetchone() is not None

                if not valid:
                    raw_token = secrets.token_urlsafe(32)
                    thash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
                    cur.execute(
                        """
                        INSERT INTO security.sessions (user_id, token_hash, expires_at)
                        VALUES (%s, %s, clock_timestamp() + INTERVAL '30 days')
                        """,
                        (user_id, thash),
                    )
                stored[username] = {
                    "user_id": user_id,
                    "is_admin": is_admin,
                    "password": raw_password,
                    "token": raw_token,
                }
        conn.commit()

    tok_file.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
    return stored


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
    stop_previous_services()
    role_env = load_all_tokens()
    svc_pws = ensure_service_db_passwords()
    operators = ensure_control_plane_operators()
    print(f"=== 1. Loaded {len(role_env)} Role Tokens, Verified 3 Service DB Roles, & Synced {len(operators)} Operator Sessions ===")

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
    cp_env = {
        **base_env,
        "AGENCY_CONTROL_DB_HOST": "127.0.0.1",
        "AGENCY_CONTROL_DB_PORT": "5432",
        "AGENCY_CONTROL_DB_NAME": "agency_db",
        "AGENCY_CONTROL_DB_USER": "agency_control_plane",
        "AGENCY_CONTROL_DB_PASSWORD": svc_pws["agency_control_plane"],
    }

    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    gw_log = open(LOG_DIR / "llm_gateway.log", "ab")
    tool_log = open(LOG_DIR / "tool_executor.log", "ab")
    cp_log = open(LOG_DIR / "control_plane.log", "ab")

    gw_proc = subprocess.Popen(
        [str(PYTHON), "-m", "uvicorn", "backend.llm_gateway.app:create_runtime_app", "--factory", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT), env=gw_env, stdout=gw_log, stderr=gw_log, creationflags=flags,
    )
    tool_proc = subprocess.Popen(
        [str(PYTHON), "-m", "uvicorn", "backend.tool_executor.app:create_runtime_app", "--factory", "--host", "127.0.0.1", "--port", "8001"],
        cwd=str(ROOT), env=tool_env, stdout=tool_log, stderr=tool_log, creationflags=flags,
    )
    cp_proc = subprocess.Popen(
        [str(PYTHON), "-m", "uvicorn", "backend.control_plane.app:create_runtime_app", "--factory", "--host", "127.0.0.1", "--port", "8002"],
        cwd=str(ROOT), env=cp_env, stdout=cp_log, stderr=cp_log, creationflags=flags,
    )
    (SDIR / "agency_service_pids.json").write_text(
        json.dumps({"llm_gateway": gw_proc.pid, "tool_executor": tool_proc.pid, "control_plane": cp_proc.pid}, indent=2) + "\n",
        encoding="utf-8",
    )

    gw_h = wait_health("http://127.0.0.1:8000/health")
    tool_h = wait_health("http://127.0.0.1:8001/health")
    cp_h = wait_health("http://127.0.0.1:8002/health")
    print("=== 2. Services Online ===")
    print(f"  :8000 (pid={gw_proc.pid}) -> {gw_h}")
    print(f"  :8001 (pid={tool_proc.pid}) -> {tool_h}")
    print(f"  :8002 (pid={cp_proc.pid}) -> {cp_h}")

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT slot_id, kind, enabled, execution_id FROM execution.slots ORDER BY slot_id")
            print("\n=== 3. Queue Preflight ===")
            print("  slots:", cur.fetchall())
            cur.execute("SELECT state::text, COUNT(*) FROM execution.leases WHERE released_at IS NULL GROUP BY state::text")
            print("  unreleased leases:", cur.fetchall())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
