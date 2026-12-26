import base64, hashlib, json, os, secrets, subprocess, sys, uuid
from pathlib import Path
import psycopg as pg
from psycopg import sql

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SDIR = Path.home() / ".agency_of_agents"
SDIR.mkdir(parents=True, exist_ok=True)
PW = os.environ["PG_ADMIN_PW"]
ENC_KEY = ""

def _collect_candidate_keys() -> list[tuple[str, str]]:
    import re
    cands: list[tuple[str, str]] = []
    if os.environ.get("N8N_ENCRYPTION_KEY"):
        cands.append(("env:N8N_ENCRYPTION_KEY", os.environ["N8N_ENCRYPTION_KEY"].strip()))
    ps1 = ROOT / "config" / "start-n8n.ps1"
    if ps1.exists():
        txt = ps1.read_text(encoding="utf-8-sig", errors="replace")
        for m in re.finditer(r"\$env:N8N_ENCRYPTION_KEY\s*=\s*['\"]([^'\"]+)['\"]", txt):
            cands.append(("start-n8n.ps1:N8N_ENCRYPTION_KEY", m.group(1).strip()))
        for m in re.finditer(r"\$env:N8N_USER_FOLDER\s*=\s*['\"]([^'\"]+)['\"]", txt):
            uf = Path(m.group(1).strip())
            for cfg in (uf / ".n8n" / "config", uf / "config"):
                if cfg.exists():
                    k = json.loads(cfg.read_text(encoding="utf-8-sig")).get("encryptionKey")
                    if k:
                        cands.append((f"start-n8n.ps1:{cfg}", k))
    for cfg in (Path.home() / ".n8n" / "config", ROOT / ".n8n" / "config"):
        if cfg.exists():
            k = json.loads(cfg.read_text(encoding="utf-8-sig")).get("encryptionKey")
            if k:
                cands.append((str(cfg), k))
    return cands

def _resolve_key_and_dec(b64_text: str) -> dict:
    global ENC_KEY
    last_err = ""
    for label, key in _collect_candidate_keys():
        ENC_KEY = key
        try:
            obj = n8n_dec(b64_text)
            print(f"=== 4a. Matched n8n Encryption Key Source: {label} ===")
            return obj
        except Exception as exc:
            last_err = f"{label}: {exc}"
    raise RuntimeError(f"Could not decrypt reference n8n credential with any candidate key. Last error: {last_err}")

def _kdf(pw: bytes, salt: bytes) -> tuple[bytes, bytes]:
    d, prev = b"", b""
    while len(d) < 48:
        prev = hashlib.md5(prev + pw + salt).digest()
        d += prev
    return d[:32], d[32:48]

def _aes_node(mode: str, key: bytes, iv: bytes, data: bytes) -> bytes:
    js = (
        "const c=require('crypto'),r=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        "const k=Buffer.from(r.k,'base64'),iv=Buffer.from(r.iv,'base64'),d=Buffer.from(r.d,'base64');"
        "const x=r.m==='enc'?c.createCipheriv('aes-256-cbc',k,iv):c.createDecipheriv('aes-256-cbc',k,iv);"
        "process.stdout.write(Buffer.concat([x.update(d),x.final()]).toString('base64'));"
    )
    req = json.dumps({"m": mode, "k": base64.b64encode(key).decode(), "iv": base64.b64encode(iv).decode(), "d": base64.b64encode(data).decode()})
    res = subprocess.run(["node", "-e", js], input=req, text=True, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"node exit {res.returncode}")
    out = res.stdout
    return base64.b64decode(out)

def n8n_dec(b64_text: str) -> dict:
    raw = base64.b64decode(b64_text)
    assert raw[:8] == b"Salted__", "Unexpected n8n ciphertext prefix"
    k, iv = _kdf(ENC_KEY.encode(), raw[8:16])
    return json.loads(_aes_node("dec", k, iv, raw[16:]).decode("utf-8"))

def n8n_enc(obj: dict) -> str:
    salt = os.urandom(8)
    k, iv = _kdf(ENC_KEY.encode(), salt)
    ct = _aes_node("enc", k, iv, json.dumps(obj, separators=(",", ":")).encode("utf-8"))
    return base64.b64encode(b"Salted__" + salt + ct).decode("ascii")

def attach_creds(wf_doc: dict, pg_id: str, pg_name: str, ht_id: str, ht_name: str) -> dict:
    doc = json.loads(json.dumps(wf_doc))
    pg_nodes = {"Authorize Agent Execution", "Renew Lease During Wait", "Renew Execution Lease"}
    ht_nodes = {"Submit LLM Request", "Poll LLM Request Status", "Write Artifact via Tool Executor"}
    for n in doc["nodes"]:
        if n["name"] in pg_nodes:
            n["credentials"] = {"postgres": {"id": pg_id, "name": pg_name}}
        elif n["name"] in ht_nodes:
            n["credentials"] = {"httpHeaderAuth": {"id": ht_id, "name": ht_name}}
    return doc

def jval(v):
    return json.dumps(v) if isinstance(v, (dict, list)) else v

def main() -> int:
    db_pw_file, tok_file, ids_file = SDIR / "security_rca_db_passwords.json", SDIR / "security_rca_bearer_tokens.json", SDIR / "security_rca_n8n_ids.json"
    db_pws = json.loads(db_pw_file.read_text(encoding="utf-8")) if db_pw_file.exists() else {}
    for r in ("agency_agent_wf11", "agency_agent_wf12"):
        db_pws.setdefault(r, secrets.token_urlsafe(24))
    db_pw_file.write_text(json.dumps(db_pws, indent=2) + "\n", encoding="utf-8")

    tokens = json.loads(tok_file.read_text(encoding="utf-8")) if tok_file.exists() else {}
    for w in ("WF-11", "WF-12"):
        tokens.setdefault(w, secrets.token_urlsafe(32))
    tok_file.write_text(json.dumps(tokens, indent=2) + "\n", encoding="utf-8")

    sr_ids = {
        "WF-11": {"postgres_cred_id": "SrPgCredWF110001", "http_cred_id": "SrHtCredWF110001", "n8n_workflow_id": "SrWf11Security01"},
        "WF-12": {"postgres_cred_id": "SrPgCredWF120001", "http_cred_id": "SrHtCredWF120001", "n8n_workflow_id": "SrWf12Rca0000001"},
    }
    ids_file.write_text(json.dumps(sr_ids, indent=2) + "\n", encoding="utf-8")
    print("=== 1. Local Secrets & IDs Saved Under ~/.agency_of_agents/ ===")

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            for r, rpw in db_pws.items():
                cur.execute("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s", (r,))
                verb = "ALTER ROLE" if cur.fetchone() else "CREATE ROLE"
                cur.execute(sql.SQL(f"{verb} {{}} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT PASSWORD {{}}").format(sql.Identifier(r), sql.Literal(rpw)))
                cur.execute(sql.SQL("GRANT CONNECT ON DATABASE agency_db TO {}").format(sql.Identifier(r)))
        conn.commit()
        print("=== 2. Provisioned PG Roles: agency_agent_wf11, agency_agent_wf12 ===")
        with conn.cursor() as cur:
            cur.execute((ROOT / "database/migrations/052_seed_security_rca_tools_and_principals.sql").read_text(encoding="utf-8"))
        conn.commit()
        print("=== 3. Applied Migration 052 ===")

    with pg.connect(host="127.0.0.1", port=5432, dbname="n8n_db", user="postgres", password=PW) as nconn:
        with nconn.cursor() as cur:
            cur.execute('SELECT data,"isManaged","isGlobal","isResolvable","resolvableAllowFallback","usageScope" FROM credentials_entity WHERE id=%s', ("MdPgCredWF070001",))
            ref_pg = cur.fetchone()
            ref_pg_json = _resolve_key_and_dec(ref_pg[0])
            cur.execute("SELECT data FROM credentials_entity WHERE id=%s", ("MdHtCredWF070001",))
            ref_ht_json = n8n_dec(cur.fetchone()[0])
            bearer_prefix = "Bearer " if str(ref_ht_json.get("value", "")).startswith("Bearer ") else ""
            print(f"=== 4. Verified n8n Cipher (PG keys={sorted(ref_pg_json.keys())}, BearerPrefix={bool(bearer_prefix)}) ===")

            cur.execute('SELECT "projectId",role FROM shared_credentials WHERE "credentialsId"=%s LIMIT 1', ("MdPgCredWF070001",))
            sc_proj, sc_role = cur.fetchone()
            cur.execute('SELECT "projectId",role FROM shared_workflow WHERE "workflowId"=%s LIMIT 1', ("MdWf07Mobile0001",))
            sw_proj, sw_role = cur.fetchone()
            cur.execute('SELECT settings,"staticData","pinData","triggerCount",meta,"isArchived","nodeGroups" FROM workflow_entity WHERE id=%s', ("MdWf07Mobile0001",))
            ref_meta = cur.fetchone()

            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='workflow_history' ORDER BY ordinal_position")
            wh_cols = [r[0] for r in cur.fetchall()]
            ref_authors = "system"
            if "authors" in wh_cols:
                cur.execute('SELECT authors FROM workflow_history WHERE "workflowId"=%s LIMIT 1', ("MdWf07Mobile0001",))
                ra = cur.fetchone()
                if ra and ra[0]:
                    ref_authors = ra[0]

            for wf_code, pg_role in (("WF-11", "agency_agent_wf11"), ("WF-12", "agency_agent_wf12")):
                info = sr_ids[wf_code]
                pg_p = {**ref_pg_json, "user": pg_role, "password": db_pws[pg_role]}
                ht_p = {**ref_ht_json, "value": f"{bearer_prefix}{tokens[wf_code]}"}
                for cid, cname, ctype, cdata in (
                    (info["postgres_cred_id"], f"Agency {wf_code} PostgreSQL", "postgres", n8n_enc(pg_p)),
                    (info["http_cred_id"], f"Agency Bearer - {wf_code}", "httpHeaderAuth", n8n_enc(ht_p)),
                ):
                    cur.execute(
                        'INSERT INTO credentials_entity (id,name,data,type,"createdAt","updatedAt","isManaged","isGlobal","isResolvable","resolvableAllowFallback","usageScope") '
                        'VALUES (%s,%s,%s,%s,NOW(),NOW(),%s,%s,%s,%s,%s) '
                        'ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name,data=EXCLUDED.data,type=EXCLUDED.type,"updatedAt"=NOW()',
                        (cid, cname, cdata, ctype, *ref_pg[1:]),
                    )
                    cur.execute('INSERT INTO shared_credentials ("credentialsId","projectId",role,"createdAt","updatedAt") VALUES (%s,%s,%s,NOW(),NOW()) ON CONFLICT DO NOTHING', (cid, sc_proj, sc_role))

            def insert_hist(wf_id: str, ver_id: str, wf_name: str, n_json: str, c_json: str):
                if not wh_cols:
                    return
                mapping = {"versionId": ver_id, "workflowId": wf_id, "authors": ref_authors, "nodes": n_json, "connections": c_json, "name": wf_name, "autosaved": False}
                cv = {c: mapping[c] for c in wh_cols if c in mapping}
                cols = [sql.Identifier(c) for c in cv] + [sql.Identifier(t) for t in ("createdAt", "updatedAt") if t in wh_cols]
                phs = [sql.Placeholder()] * len(cv) + [sql.SQL("NOW()")] * sum(t in wh_cols for t in ("createdAt", "updatedAt"))
                cur.execute(sql.SQL("INSERT INTO workflow_history ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(sql.SQL(",").join(cols), sql.SQL(",").join(phs)), list(cv.values()))

            w2_ids = json.loads((SDIR / "wave2_n8n_ids.json").read_text(encoding="utf-8"))
            targets = [
                ("WF-10", "qa-testing.json", w2_ids["WF-10"]["n8n_workflow_id"], w2_ids["WF-10"]["postgres_cred_id"], "Agency WF-10 PostgreSQL", w2_ids["WF-10"]["http_cred_id"], "Agency Bearer - WF-10"),
                ("WF-11", "security.json", sr_ids["WF-11"]["n8n_workflow_id"], sr_ids["WF-11"]["postgres_cred_id"], "Agency WF-11 PostgreSQL", sr_ids["WF-11"]["http_cred_id"], "Agency Bearer - WF-11"),
                ("WF-12", "rca.json", sr_ids["WF-12"]["n8n_workflow_id"], sr_ids["WF-12"]["postgres_cred_id"], "Agency WF-12 PostgreSQL", sr_ids["WF-12"]["http_cred_id"], "Agency Bearer - WF-12"),
            ]
            for wf_code, fn, wf_id, pg_c, pg_n, ht_c, ht_n in targets:
                wired = attach_creds(json.loads((ROOT / "workflows" / fn).read_text(encoding="utf-8")), pg_c, pg_n, ht_c, ht_n)
                n_json, c_json, wf_name, vid = json.dumps(wired["nodes"]), json.dumps(wired["connections"]), wired["name"], str(uuid.uuid4())
                cur.execute("SELECT 1 FROM workflow_entity WHERE id=%s", (wf_id,))
                if cur.fetchone() is None:
                    cur.execute(
                        'INSERT INTO workflow_entity (id,name,active,nodes,connections,"createdAt","updatedAt",settings,"staticData","pinData","versionId","triggerCount",meta,"isArchived","versionCounter","activeVersionId","nodeGroups") '
                        'VALUES (%s,%s,FALSE,%s,%s,NOW(),NOW(),%s,%s,%s,%s,%s,%s,%s,1,NULL,%s)',
                        (wf_id, wf_name, n_json, c_json, jval(ref_meta[0]), jval(ref_meta[1]), jval(ref_meta[2]), vid, ref_meta[3], jval(ref_meta[4]), ref_meta[5], jval(ref_meta[6])),
                    )
                    insert_hist(wf_id, vid, wf_name, n_json, c_json)
                    cur.execute('UPDATE workflow_entity SET active=TRUE,"activeVersionId"=%s,"updatedAt"=NOW() WHERE id=%s', (vid, wf_id))
                    cur.execute('INSERT INTO shared_workflow ("workflowId","projectId",role,"createdAt","updatedAt") VALUES (%s,%s,%s,NOW(),NOW()) ON CONFLICT DO NOTHING', (wf_id, sw_proj, sw_role))
                    print(f"  [INSERTED] {wf_code} -> {wf_id} ({len(wired['nodes'])} nodes)")
                else:
                    insert_hist(wf_id, vid, wf_name, n_json, c_json)
                    cur.execute('UPDATE workflow_entity SET name=%s,nodes=%s,connections=%s,"versionId"=%s,"activeVersionId"=%s,"versionCounter"="versionCounter"+1,active=TRUE,"updatedAt"=NOW() WHERE id=%s', (wf_name, n_json, c_json, vid, vid, wf_id))
                    print(f"  [UPDATED ] {wf_code} -> {wf_id} ({len(wired['nodes'])} nodes)")
        nconn.commit()

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as conn:
        with conn.cursor() as cur:
            for w in ("WF-11", "WF-12"):
                cur.execute("UPDATE agents.workflows SET n8n_workflow_id=%s,is_enabled=TRUE,updated_at=now() WHERE workflow_code=%s", (sr_ids[w]["n8n_workflow_id"], w))
            cur.execute("SELECT tasks.refresh_queue_eligibility()")
        conn.commit()
        with conn.cursor() as cur:
            cur.execute("SELECT workflow_code,n8n_workflow_id,is_enabled FROM agents.workflows ORDER BY workflow_code")
            wf_rows = cur.fetchall()
            cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE is_enabled) FROM agents.roles")
            role_total, role_enabled = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM agents.role_tools WHERE is_allowed=TRUE")
            grants = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM agents.workflow_principals")
            principals = cur.fetchone()[0]

    with pg.connect(host="127.0.0.1", port=5432, dbname="n8n_db", user="postgres", password=PW) as nconn:
        with nconn.cursor() as cur:
            cur.execute("SELECT id,name,active,jsonb_array_length(nodes::jsonb) FROM workflow_entity")
            nmap = {r[0]: r[1:] for r in cur.fetchall()}

    print("\n=== 5. All 14 Workflows Live Registry Alignment ===")
    all_ok = True
    for w, wid, en in wf_rows:
        ni = nmap.get(wid)
        ok = bool(en and wid and ni and ni[1] is True)
        all_ok = all_ok and ok
        print(f"  [{'OK' if ok else 'MISMATCH'}] {w} | agency_enabled={en} | n8n_id={wid} | n8n_active={ni[1] if ni else None} | nodes={ni[2] if ni else None}")

    print(f"\n  Roles enabled: {role_enabled}/{role_total} | Active role_tools grants: {grants} | Workflow principals: {principals}")
    print(f"  All 14 workflows aligned & active: {all_ok}")
    return 0 if (all_ok and role_enabled == 38 and role_total == 38) else 1

if __name__ == "__main__":
    raise SystemExit(main())
