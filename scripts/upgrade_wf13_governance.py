"""Sync upgraded WF-13 (central-error-handler.json) into n8n_db preserving existing credentials."""
import json
import os
import sys
import uuid
from pathlib import Path
import psycopg as pg

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
PW = os.environ["PG_ADMIN_PW"]


def main() -> int:
    wf_doc = json.loads((ROOT / "workflows/central-error-handler.json").read_text(encoding="utf-8"))

    with pg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW) as aconn:
        with aconn.cursor() as cur:
            cur.execute("SELECT n8n_workflow_id FROM agents.workflows WHERE workflow_code = 'WF-13'")
            row = cur.fetchone()
            wf13_id = row[0] if row else None

    with pg.connect(host="127.0.0.1", port=5432, dbname="n8n_db", user="postgres", password=PW) as nconn:
        with nconn.cursor() as cur:
            if wf13_id:
                cur.execute('SELECT id, name, active, nodes FROM workflow_entity WHERE id = %s', (wf13_id,))
            else:
                cur.execute("SELECT id, name, active, nodes FROM workflow_entity WHERE name LIKE 'WF-13%' LIMIT 1")
            existing = cur.fetchone()
            if not existing:
                print("WARN: WF-13 not found in n8n_db.workflow_entity; skipped live n8n sync.")
                return 0

            live_id, live_name, is_active, live_nodes = existing
            if isinstance(live_nodes, str):
                live_nodes = json.loads(live_nodes)

            pg_cred = None
            ht_cred = None
            for n in live_nodes:
                creds = n.get("credentials") or {}
                if not pg_cred and "postgres" in creds:
                    pg_cred = creds["postgres"]
                if not ht_cred and "httpHeaderAuth" in creds:
                    ht_cred = creds["httpHeaderAuth"]

            if not pg_cred or not ht_cred:
                raise RuntimeError(f"Could not extract existing WF-13 credentials (pg={bool(pg_cred)}, http={bool(ht_cred)})")

            synced_nodes = json.loads(json.dumps(wf_doc["nodes"]))
            for n in synced_nodes:
                if n["type"] == "n8n-nodes-base.postgres":
                    n["credentials"] = {"postgres": pg_cred}
                elif n["type"] == "n8n-nodes-base.httpRequest":
                    n["credentials"] = {"httpHeaderAuth": ht_cred}

            new_version_id = str(uuid.uuid4())
            nodes_json = json.dumps(synced_nodes)
            conns_json = json.dumps(wf_doc["connections"])

            # 1. Insert workflow_history FIRST to satisfy workflow_entity.activeVersionId FK
            cur.execute(
                """
                SELECT column_name, is_nullable, column_default
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'workflow_history'
                """
            )
            wh_meta = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            if wh_meta and {"versionId", "workflowId", "nodes", "connections"}.issubset(wh_meta.keys()):
                cols = ['"versionId"', '"workflowId"', '"nodes"', '"connections"']
                vals = ["%s", "%s", "%s::json", "%s::json"]
                params = [new_version_id, live_id, nodes_json, conns_json]
                if "authors" in wh_meta:
                    cols.append('"authors"')
                    vals.append("%s")
                    params.append("agency-governance-upgrade")
                if "name" in wh_meta:
                    cols.append('"name"')
                    vals.append("%s")
                    params.append(live_name)
                if "description" in wh_meta and wh_meta["description"][0] == "NO" and wh_meta["description"][1] is None:
                    cols.append('"description"')
                    vals.append("%s")
                    params.append("WF-13 governance upgrade")
                cur.execute(
                    f"""
                    INSERT INTO workflow_history ({", ".join(cols)})
                    VALUES ({", ".join(vals)})
                    ON CONFLICT ("versionId") DO NOTHING
                    """,
                    tuple(params),
                )

            # 2. Now update workflow_entity safely
            cur.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'workflow_entity'
                """
            )
            we_cols = {r[0] for r in cur.fetchall()}

            if "activeVersionId" in we_cols:
                cur.execute(
                    """
                    UPDATE workflow_entity
                    SET nodes = %s::json,
                        connections = %s::json,
                        "versionId" = %s,
                        "activeVersionId" = CASE WHEN active THEN %s ELSE "activeVersionId" END,
                        "updatedAt" = NOW()
                    WHERE id = %s
                    """,
                    (nodes_json, conns_json, new_version_id, new_version_id, live_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE workflow_entity
                    SET nodes = %s::json,
                        connections = %s::json,
                        "versionId" = %s,
                        "updatedAt" = NOW()
                    WHERE id = %s
                    """,
                    (nodes_json, conns_json, new_version_id, live_id),
                )

        nconn.commit()
        print(f"SYNCED WF-13 in n8n_db: id={live_id} name={live_name!r} active={is_active} nodes={len(synced_nodes)} version={new_version_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
