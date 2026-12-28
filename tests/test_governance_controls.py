import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest


def _connect():
    pw = os.environ.get("PG_ADMIN_PW") or os.environ.get("AGENCY_PG_ADMIN_PW")
    if not pw:
        pytest.skip("PG_ADMIN_PW not set for live PostgreSQL governance tests")
    return psycopg.connect(
        host="127.0.0.1",
        port=5432,
        dbname="agency_db",
        user="postgres",
        password=pw,
        autocommit=False,
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture()
def db_sandbox():
    """Isolated project + two enabled users, rolled back / cleaned up after each test."""
    conn = _connect()
    project_id = uuid.uuid4()
    requester_id = uuid.uuid4()
    reviewer_id = uuid.uuid4()
    slug = f"gov-test-{project_id.hex[:10]}"

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO projects.projects (project_id, name, status)
            VALUES (%s, %s, 'CREATED')
            """,
            (project_id, f"Gov Test {project_id.hex[:10]}"),
        )
        for uid, uname, admin in (
            (requester_id, f"req_{project_id.hex[:8]}", False),
            (reviewer_id, f"rev_{project_id.hex[:8]}", True),
        ):
            cur.execute(
                """
                INSERT INTO security.users (user_id, username, password_hash, is_admin, is_enabled)
                VALUES (%s, %s, 'scrypt$test$hash', %s, TRUE)
                """,
                (uid, uname, admin),
            )
    conn.commit()

    def make_task(role="SE-02", status="CREATED", parent_task_id=None, title="Gov Test Task"):
        tid = uuid.uuid4()
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tasks.tasks (task_id, project_id, parent_task_id, assigned_role_code, title, instruction, status)
                VALUES (%s, %s, %s, %s, %s, 'Test instruction', 'CREATED')
                """,
                (tid, project_id, parent_task_id, role, title),
            )
            # Walk valid transitions to reach requested state
            paths = {
                "CREATED": [],
                "PENDING": ["PENDING"],
                "ASSIGNED": ["PENDING", "ASSIGNED"],
                "IN_PROGRESS": ["PENDING", "ASSIGNED", "IN_PROGRESS"],
                "VALIDATING": ["PENDING", "ASSIGNED", "IN_PROGRESS", "VALIDATING"],
                "UNDER_REVIEW": ["PENDING", "ASSIGNED", "IN_PROGRESS", "UNDER_REVIEW"],
                "FAILED": ["PENDING", "ASSIGNED", "IN_PROGRESS", "FAILED"],
                "TIMED_OUT": ["PENDING", "ASSIGNED", "IN_PROGRESS", "TIMED_OUT"],
                "BLOCKED": ["PENDING", "BLOCKED"],
                "REJECTED": ["PENDING", "ASSIGNED", "IN_PROGRESS", "UNDER_REVIEW", "REJECTED"],
                "COMPLETED": ["PENDING", "ASSIGNED", "IN_PROGRESS", "VALIDATING", "COMPLETED"],
            }
            for st in paths[status]:
                cur.execute("UPDATE tasks.tasks SET status = %s WHERE task_id = %s", (st, tid))
        conn.commit()
        return tid

    def make_lease(task_id, role="QA-01", attempt=1, epoch=1, state="ACTIVE", claim_slot=True):
        exec_id = uuid.uuid4()
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO execution.leases (execution_id, project_id, task_id, role_code, attempt, owner_id, lease_epoch, state)
                VALUES (%s, %s, %s, %s, %s, 'WF-00:99901', %s, %s)
                """,
                (exec_id, project_id, task_id, role, attempt, epoch, state),
            )
            if claim_slot:
                cur.execute(
                    """
                    UPDATE execution.slots
                    SET execution_id = %s, lease_epoch = %s, claimed_at = clock_timestamp()
                    WHERE slot_id = 'AGENT-01' AND execution_id IS NULL
                    RETURNING slot_id
                    """,
                    (exec_id, epoch),
                )
                assert cur.fetchone() is not None, "AGENT-01 must be free before running test"
        conn.commit()
        return exec_id

    try:
        yield {
            "conn": conn,
            "project_id": project_id,
            "requester_id": requester_id,
            "reviewer_id": reviewer_id,
            "make_task": make_task,
            "make_lease": make_lease,
        }
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("UPDATE execution.slots SET execution_id = NULL, lease_epoch = NULL, claimed_at = NULL WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM llm.cache_claims WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM llm.reservations WHERE request_id IN (SELECT request_id FROM llm.requests WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM llm.requests WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.operations WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.release_evidence WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.resource_claims WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.failed_tasks WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.task_results WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.task_assignments WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.agent_starts WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM observability.errors WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM security.audit_logs WHERE project_id = %s OR user_id IN (%s, %s)", (project_id, requester_id, reviewer_id))
            cur.execute("DELETE FROM approvals.approvals WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.leases WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM tasks.state_history WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM tasks.tasks WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM projects.projects WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM security.users WHERE user_id IN (%s, %s)", (requester_id, reviewer_id))
        conn.commit()
        conn.close()


def test_human_approval_gate_full_lifecycle_and_sod(db_sandbox):
    conn = db_sandbox["conn"]
    pid = db_sandbox["project_id"]
    req_u = db_sandbox["requester_id"]
    rev_u = db_sandbox["reviewer_id"]
    tid = db_sandbox["make_task"](status="VALIDATING")
    thash = _sha256("release-v1")

    with conn.cursor() as cur:
        cur.execute(
            "SELECT approvals.request_task_approval(%s, %s, 'AG03', 'deploy:v1', '1.0', %s, %s, NULL, %s::jsonb, 60)",
            (pid, tid, thash, req_u, json.dumps({"summary": "Review deployment"})),
        )
        res = cur.fetchone()[0]
        assert res["status"] == "APPROVAL_REQUESTED"
        assert res["task_status"] == "UNDER_REVIEW"
        aid = res["approval_id"]
    conn.commit()

    # Separation of duties: requester cannot approve own gate
    with pytest.raises(psycopg.errors.RaiseException, match="SEPARATION_OF_DUTIES_VIOLATION"):
        with conn.cursor() as cur:
            cur.execute(
                "SELECT approvals.decide_approval(%s, %s, 'APPROVED', 'Self approve')",
                (aid, req_u),
            )
    conn.rollback()

    # Reviewer approves -> task completes; approval can then be consumed once
    with conn.cursor() as cur:
        cur.execute(
            "SELECT approvals.decide_approval(%s, %s, 'APPROVED', 'Security checks green', 'COMPLETED', FALSE)",
            (aid, rev_u),
        )
        dres = cur.fetchone()[0]
        assert dres["status"] == "APPROVAL_APPROVED"
        assert dres["task_status"] == "COMPLETED"
        assert dres["approval_status"] == "APPROVED"

        cur.execute("SELECT approvals.consume_approval(%s, 'deploy:v1', %s)", (aid, thash))
        cres = cur.fetchone()[0]
        assert cres["status"] == "APPROVAL_CONSUMED"
    conn.commit()

    # Second consume must fail (single-use)
    with pytest.raises(psycopg.errors.RaiseException, match="APPROVAL_NOT_CONSUMABLE"):
        with conn.cursor() as cur:
            cur.execute("SELECT approvals.consume_approval(%s, 'deploy:v1', %s)", (aid, thash))
    conn.rollback()


def test_approval_rejection_and_expiry_sweep(db_sandbox):
    conn = db_sandbox["conn"]
    pid = db_sandbox["project_id"]
    req_u = db_sandbox["requester_id"]
    rev_u = db_sandbox["reviewer_id"]

    # 1. Rejection -> REJECTED, then operator retries -> PENDING
    t1 = db_sandbox["make_task"](status="UNDER_REVIEW", title="Rejectable Task")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT approvals.request_task_approval(%s, %s, 'AG02', 'sec-review', '1.0', %s, %s)",
            (pid, t1, _sha256("sec-1"), req_u),
        )
        a1 = cur.fetchone()[0]["approval_id"]
        cur.execute(
            "SELECT approvals.decide_approval(%s, %s, 'REJECTED', 'Missing authz check')",
            (a1, rev_u),
        )
        r1 = cur.fetchone()[0]
        assert r1["task_status"] == "REJECTED"

        cur.execute("SELECT execution.retry_task_admin(%s, 'Addressed authz gap', %s, 0)", (t1, rev_u))
        retry_res = cur.fetchone()[0]
        assert retry_res["status"] == "TASK_REQUEUED_FOR_RETRY"
        assert retry_res["task_status"] == "PENDING"
    conn.commit()

    # 2. Expiry sweep blocks UNDER_REVIEW task
    t2 = db_sandbox["make_task"](status="UNDER_REVIEW", title="Expiring Task")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT approvals.request_task_approval(%s, %s, 'AG05', 'prod-cutover', '1.0', %s, %s, NULL, '{}'::jsonb, 1)",
            (pid, t2, _sha256("cutover"), req_u),
        )
        a2 = cur.fetchone()[0]["approval_id"]
        cur.execute(
            "UPDATE approvals.approvals SET created_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' WHERE approval_id = %s",
            (a2,),
        )
        cur.execute("SELECT approvals.expire_stale_approvals()")
        exp = cur.fetchone()[0]
        assert exp["expired_approvals"] >= 1
        cur.execute("SELECT status::text, waiting_reason FROM tasks.tasks WHERE task_id = %s", (t2,))
        st, wr = cur.fetchone()
        assert st == "BLOCKED"
        assert wr == "APPROVAL_EXPIRED:AG05"
    conn.commit()


def test_stalled_execution_recovery_and_retry_limit(db_sandbox):
    conn = db_sandbox["conn"]
    pid = db_sandbox["project_id"]
    rev_u = db_sandbox["reviewer_id"]
    tid = db_sandbox["make_task"](status="IN_PROGRESS", role="QA-01")
    exec_id = db_sandbox["make_lease"](tid, role="QA-01", attempt=1, epoch=1, state="RECONCILING", claim_slot=True)

    # Simulate stuck LLM request + stuck tool operation + occupied LOCAL-01 slot
    req_id = uuid.uuid4()
    op_id = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO llm.requests (
                request_id, project_id, task_id, execution_id, lease_epoch,
                provider_id, model_id, correlation_id, idempotency_key,
                prompt_version, policy_version, max_output_tokens, status,
                request_payload, agent_execution_id, worker_id,
                reserved_at, started_at, last_heartbeat_at
            )
            VALUES (
                %s, %s, %s, %s, 1,
                %s, %s, %s, %s,
                'qa-01-v1', 1, 1024, 'RECONCILING',
                '{}'::jsonb, '99902', 'local-worker-test',
                clock_timestamp(), clock_timestamp(), clock_timestamp()
            )
            """,
            (req_id, pid, tid, exec_id, 'OLLAMA', 'c16cff82-d6da-4f2f-a966-372988cdcd5b', uuid.uuid4(), f"llm:{exec_id}:1:1:QA-01"),
        )
        cur.execute(
            "UPDATE execution.slots SET execution_id = %s, lease_epoch = 1, claimed_at = clock_timestamp() WHERE slot_id = 'LOCAL-01' AND execution_id IS NULL",
            (exec_id,),
        )
        cur.execute(
            """
            INSERT INTO execution.operations (operation_id, project_id, task_id, execution_id, lease_epoch, operation_key, operation_type, target_ref, input_hash, status)
            VALUES (%s, %s, %s, %s, 1, %s, 'write_file', %s, %s, 'IN_PROGRESS')
            """,
            (op_id, pid, tid, exec_id, 'smoke-write-brief-1', 'docs/pm-brief.md', _sha256("op-input")),
        )
    conn.commit()

    # Recover in one call -> reconciles LLM + op + releases LOCAL-01 & AGENT-01 + creates failed_tasks row
    with conn.cursor() as cur:
        cur.execute(
            "SELECT execution.recover_stalled_execution_admin(%s, 1, 'n8n exec verified stopped', NULL, 'CONFIRMED_CONSUMED', 'FAILED', %s)",
            (exec_id, rev_u),
        )
        rec = cur.fetchone()[0]
        assert rec["status"] == "EXECUTION_RECOVERED"
        assert rec["task_status"] == "FAILED"
        assert rec["llm_requests_reconciled"] == 1
        assert rec["operations_reconciled"] == 1
        assert rec["resources_released"] is True
        assert rec["failure_id"] is not None

        cur.execute("SELECT slot_id, execution_id FROM execution.slots WHERE slot_id IN ('AGENT-01', 'LOCAL-01')")
        assert all(row[1] is None for row in cur.fetchall())

        # Authorize & requeue retry (attempt 1 -> 2)
        cur.execute("SELECT execution.retry_task_admin(%s, 'Prompt fixed, retry attempt 2', %s, 0)", (tid, rev_u))
        rres = cur.fetchone()[0]
        assert rres["status"] == "TASK_REQUEUED_FOR_RETRY"
        assert rres["next_attempt"] == 2
        assert rres["task_status"] == "PENDING"
    conn.commit()

    # Verify 3-attempt hard limit
    with conn.cursor() as cur:
        cur.execute("UPDATE tasks.tasks SET status = 'ASSIGNED' WHERE task_id = %s", (tid,))
        cur.execute("UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = %s", (tid,))
        cur.execute("UPDATE tasks.tasks SET status = 'FAILED' WHERE task_id = %s", (tid,))
        exec3 = uuid.uuid4()
        cur.execute(
            """
            INSERT INTO execution.leases (execution_id, project_id, task_id, role_code, attempt, owner_id, lease_epoch, state, released_at)
            VALUES (%s, %s, %s, 'QA-01', 3, 'WF-00:99903', 3, 'RELEASED', clock_timestamp())
            """,
            (exec3, pid, tid),
        )
    conn.commit()

    with pytest.raises(psycopg.errors.RaiseException, match="RETRY_LIMIT_REACHED"):
        with conn.cursor() as cur:
            cur.execute("SELECT execution.retry_task_admin(%s, 'Should be blocked at attempt 3', %s, 0)", (tid, rev_u))
    conn.rollback()


def test_safe_cancellation_idle_cascade_and_active_lease(db_sandbox):
    conn = db_sandbox["conn"]
    pid = db_sandbox["project_id"]
    rev_u = db_sandbox["reviewer_id"]

    # 1. Completed task cannot be cancelled
    done_t = db_sandbox["make_task"](status="COMPLETED", title="Completed Task")
    with pytest.raises(psycopg.errors.RaiseException, match="CANNOT_CANCEL_COMPLETED_TASK"):
        with conn.cursor() as cur:
            cur.execute("SELECT execution.request_task_cancellation(%s, 'Too late', %s, FALSE)", (done_t, rev_u))
    conn.rollback()

    # 2. Active parent task + pending child task with cascade
    parent_t = db_sandbox["make_task"](status="IN_PROGRESS", role="BE-01", title="Active Parent")
    child_t = db_sandbox["make_task"](status="PENDING", role="BE-02", parent_task_id=parent_t, title="Pending Child")
    exec_id = db_sandbox["make_lease"](parent_t, role="BE-01", attempt=1, epoch=1, state="ACTIVE", claim_slot=True)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT execution.request_task_cancellation(%s, 'User aborted feature', %s, TRUE)",
            (parent_t, rev_u),
        )
        cres = cur.fetchone()[0]
        assert cres["status"] == "CANCELLATION_PENDING_RELEASE"
        assert cres["release_required"] is True
        assert cres["cascaded_children"] == 1

        # Child is already CANCELLED_SAFELY; parent lease is STOPPING
        cur.execute("SELECT status::text, waiting_reason FROM tasks.tasks WHERE task_id = %s", (child_t,))
        assert cur.fetchone() == ("CANCELLED", "CANCELLED_SAFELY")

        cur.execute("SELECT state FROM execution.leases WHERE execution_id = %s", (exec_id,))
        assert cur.fetchone()[0] == "STOPPING"

        # Finalize cancellation after confirming execution stopped -> releases AGENT-01
        cur.execute(
            "SELECT execution.finalize_task_cancellation(%s, 1, 'n8n exec 99901 canceled', NULL, %s)",
            (exec_id, rev_u),
        )
        fres = cur.fetchone()[0]
        assert fres["status"] == "CANCELLATION_FINALIZED"
        assert fres["resources_released"] is True

        cur.execute("SELECT state, released_at IS NOT NULL FROM execution.leases WHERE execution_id = %s", (exec_id,))
        assert cur.fetchone() == ("RELEASED", True)
        cur.execute("SELECT execution_id FROM execution.slots WHERE slot_id = 'AGENT-01'")
        assert cur.fetchone()[0] is None
    conn.commit()


def test_generalized_wf13_verification_and_release(db_sandbox):
    """Generalized WF-13 verification releases non-PM live agent leases automatically."""
    conn = db_sandbox["conn"]
    pid = db_sandbox["project_id"]
    tid = db_sandbox["make_task"](status="VALIDATING", role="QA-01", title="WF-13 Verifiable QA Task")
    exec_id = db_sandbox["make_lease"](tid, role="QA-01", attempt=1, epoch=1, state="STOPPING", claim_slot=True)

    with conn.cursor() as cur:
        cur.execute("SELECT n8n_workflow_id FROM agents.workflows WHERE workflow_code = 'WF-00'")
        parent_wf_id = cur.fetchone()[0]
        cur.execute("SELECT n8n_workflow_id FROM agents.workflows WHERE workflow_code = 'WF-10'")
        agent_wf_id = cur.fetchone()[0]

        cur.execute(
            """
            INSERT INTO execution.agent_starts (execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
            VALUES (%s, 1, 'WF-10', %s, '99902', 'agency_agent_wf10')
            """,
            (exec_id, agent_wf_id),
        )
        cur.execute(
            """
            INSERT INTO execution.task_assignments (execution_id, lease_epoch, workflow_id, message_id, payload)
            VALUES (%s, 1, 'test-workflow_id', %s, '{}'::jsonb)
            """,
            (exec_id, uuid.uuid4()),
        )
        cur.execute(
            """
            INSERT INTO execution.task_results (execution_id, lease_epoch, message_id, result_status, payload, processed_at, processed_task_state)
            VALUES (%s, 1, %s, 'SUCCESS', '{"result":{"summary":"ok"}}'::jsonb, clock_timestamp(), 'VALIDATING')
            """,
            (exec_id, str(uuid.uuid4())),
        )
    conn.commit()

    with conn.cursor() as cur:
        cur.execute("SELECT execution.find_verifiable_execution_attempt()")
        cand = cur.fetchone()[0]
        assert cand is not None
        assert cand["execution_id"] == str(exec_id)
        assert cand["role_code"] == "QA-01"
        assert cand["has_processed_result"] is True

        now_iso = datetime.now(timezone.utc).isoformat()
        agent_conf = {
            "id": "99902",
            "workflowId": agent_wf_id,
            "status": "success",
            "finished": True,
            "stoppedAt": now_iso,
        }
        parent_conf = {
            "id": "99901",
            "workflowId": parent_wf_id,
            "status": "success",
            "finished": True,
            "stoppedAt": now_iso,
        }
        cur.execute(
            "SELECT execution.finalize_verified_attempt(%s, 1, %s::jsonb, %s::jsonb)",
            (exec_id, json.dumps(agent_conf), json.dumps(parent_conf)),
        )
        res = cur.fetchone()[0]
        assert res["status"] == "EXECUTION_VERIFIED_AND_RELEASED"
        assert res["resources_released"] is True
        assert res["task_status"] == "VALIDATING"

        cur.execute("SELECT state, released_at IS NOT NULL FROM execution.leases WHERE execution_id = %s", (exec_id,))
        assert cur.fetchone() == ("RELEASED", True)
        cur.execute("SELECT execution_id FROM execution.slots WHERE slot_id = 'AGENT-01'")
        assert cur.fetchone()[0] is None
    conn.commit()
