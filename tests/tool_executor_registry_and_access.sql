-- Rollback verification test for Migration 048 (tool registry, role grants, and operation lifecycle)

BEGIN;

DO $$
DECLARE
    v_tool_count INTEGER;
    v_grant_count INTEGER;
    v_pm_policies JSONB;
    v_be_policies JSONB;
    v_se_policies JSONB;
    v_qa_policies JSONB;
    v_wf01_id TEXT;
    v_project_id UUID;
    v_task_id UUID;
    v_version INTEGER;
    v_res JSONB;
    v_exec_id UUID;
    v_epoch BIGINT;
    v_op_res JSONB;
    v_op_id UUID;
    v_op_id2 UUID;
    v_dup_res JSONB;
    v_comp_res JSONB;
    v_rec_res JSONB;
    v_log_count INTEGER;
    v_hash_a TEXT := repeat('a', 64);
    v_hash_b TEXT := repeat('b', 64);
    v_owner TEXT := 'TEST-TOOL-OWN-048';
    v_agent_exec TEXT := 'TEST-TOOL-AGT-048';
BEGIN
    -- 1. Verify seeded counts and policy views
    SELECT count(*) INTO v_tool_count FROM agents.tools WHERE is_enabled;
    SELECT count(*) INTO v_grant_count FROM agents.role_tools WHERE is_allowed;
    IF v_tool_count <> 7 THEN
        RAISE EXCEPTION 'Expected 7 enabled tools, got %', v_tool_count;
    END IF;
    IF v_grant_count <> 44 THEN
        RAISE EXCEPTION 'Expected 44 allowed role_tools, got %', v_grant_count;
    END IF;

    v_pm_policies := agents.list_role_tool_policies('PM');
    v_be_policies := agents.list_role_tool_policies('BE');
    v_se_policies := agents.list_role_tool_policies('SE');
    v_qa_policies := agents.list_role_tool_policies('QA');
    IF jsonb_array_length(v_pm_policies) <> 3
       OR jsonb_array_length(v_be_policies) <> 7
       OR jsonb_array_length(v_se_policies) <> 4
       OR jsonb_array_length(v_qa_policies) <> 6
    THEN
        RAISE EXCEPTION 'Unexpected role policy counts: PM=% BE=% SE=% QA=%',
            jsonb_array_length(v_pm_policies),
            jsonb_array_length(v_be_policies),
            jsonb_array_length(v_se_policies),
            jsonb_array_length(v_qa_policies);
    END IF;

    -- 2. Create isolated in-transaction active PM execution lease
    UPDATE execution.dispatch_control SET enabled = TRUE WHERE singleton;
    SELECT n8n_workflow_id INTO v_wf01_id FROM agents.workflows WHERE workflow_code = 'WF-01';

    INSERT INTO projects.projects (name, description)
    VALUES ('Migration 048 Rollback Test', 'Verify tool operation auth and lifecycle')
    RETURNING project_id INTO v_project_id;

    INSERT INTO tasks.tasks (project_id, title, instruction, assigned_role_code)
    VALUES (v_project_id, 'Tool Auth Test Task', 'Verify tool registry DB functions', 'PM')
    RETURNING task_id INTO v_task_id;

    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_task_id;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_task_id RETURNING version INTO v_version;

    v_res := execution.reserve_agent_attempt(
        v_project_id, v_task_id, v_version, 'WF-00:' || v_owner, ARRAY['PROJECT:' || v_project_id::text]
    );
    v_exec_id := (v_res->>'execution_id')::uuid;
    v_epoch := (v_res->>'lease_epoch')::bigint;

    PERFORM execution.prepare_task_assignment(v_exec_id, v_epoch, v_owner);
    INSERT INTO execution.agent_starts
        (execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES
        (v_exec_id, v_epoch, 'WF-01', v_wf01_id, v_agent_exec, 'agency_agent_wf01');

    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_task_id;

    -- 3. Valid PM tool start + idempotent duplicate replay
    v_op_res := execution.begin_tool_operation(
        v_project_id, v_task_id, v_exec_id, v_epoch,
        'PM', v_agent_exec, 'workspace.write_file',
        'op-write-plan-1', 'docs/plan.md', v_hash_a
    );
    IF v_op_res->>'status' <> 'OPERATION_STARTED' THEN
        RAISE EXCEPTION 'Expected OPERATION_STARTED, got %', v_op_res;
    END IF;
    v_op_id := (v_op_res->>'operation_id')::uuid;

    v_dup_res := execution.begin_tool_operation(
        v_project_id, v_task_id, v_exec_id, v_epoch,
        'PM', v_agent_exec, 'workspace.write_file',
        'op-write-plan-1', 'docs/plan.md', v_hash_a
    );
    IF v_dup_res->>'status' <> 'OPERATION_ALREADY_EXISTS'
       OR (v_dup_res->>'operation_id')::uuid <> v_op_id
    THEN
        RAISE EXCEPTION 'Expected OPERATION_ALREADY_EXISTS, got %', v_dup_res;
    END IF;

    -- 4. Conflicting input_hash on same operation_key must fail
    BEGIN
        PERFORM execution.begin_tool_operation(
            v_project_id, v_task_id, v_exec_id, v_epoch,
            'PM', v_agent_exec, 'workspace.write_file',
            'op-write-plan-1', 'docs/plan.md', v_hash_b
        );
        RAISE EXCEPTION 'Expected TOOL_OPERATION_CONFLICT';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'TOOL_OPERATION_CONFLICT' THEN RAISE; END IF;
    END;

    -- 5. Unauthorized tool for PM (git.commit) must fail
    BEGIN
        PERFORM execution.begin_tool_operation(
            v_project_id, v_task_id, v_exec_id, v_epoch,
            'PM', v_agent_exec, 'git.commit',
            'op-bad-git', 'repository', v_hash_a
        );
        RAISE EXCEPTION 'Expected TOOL_NOT_AUTHORIZED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'TOOL_NOT_AUTHORIZED' THEN RAISE; END IF;
    END;

    -- 6. Wrong agent_execution_id must fail
    BEGIN
        PERFORM execution.begin_tool_operation(
            v_project_id, v_task_id, v_exec_id, v_epoch,
            'PM', 'WRONG-AGENT-EXEC', 'workspace.read_file',
            'op-bad-agent', 'docs/plan.md', v_hash_a
        );
        RAISE EXCEPTION 'Expected AGENT_EXECUTION_NOT_AUTHORIZED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'AGENT_EXECUTION_NOT_AUTHORIZED' THEN RAISE; END IF;
    END;

    -- 7. Approval enforcement check
    UPDATE agents.tools SET requires_approval = TRUE WHERE tool_code = 'workspace.write_file';
    BEGIN
        PERFORM execution.begin_tool_operation(
            v_project_id, v_task_id, v_exec_id, v_epoch,
            'PM', v_agent_exec, 'workspace.write_file',
            'op-needs-approval', 'docs/approved.md', v_hash_a, NULL
        );
        RAISE EXCEPTION 'Expected TOOL_APPROVAL_REQUIRED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'TOOL_APPROVAL_REQUIRED' THEN RAISE; END IF;
    END;

    v_op_res := execution.begin_tool_operation(
        v_project_id, v_task_id, v_exec_id, v_epoch,
        'PM', v_agent_exec, 'workspace.write_file',
        'op-needs-approval', 'docs/approved.md', v_hash_a, 'APPROVAL-TEST-01'
    );
    v_op_id2 := (v_op_res->>'operation_id')::uuid;

    -- 8. Complete first operation as VERIFIED, reject double completion
    v_comp_res := execution.complete_tool_operation(
        v_op_id, v_exec_id, v_epoch, 'VERIFIED',
        'docs/plan.md', '{"sha256":"abc"}'::jsonb, NULL
    );
    IF v_comp_res->>'operation_status' <> 'VERIFIED' OR v_comp_res->>'verified_at' IS NULL THEN
        RAISE EXCEPTION 'Expected VERIFIED with verified_at, got %', v_comp_res;
    END IF;

    BEGIN
        PERFORM execution.complete_tool_operation(
            v_op_id, v_exec_id, v_epoch, 'VERIFIED', 'docs/plan.md', '{}'::jsonb, NULL
        );
        RAISE EXCEPTION 'Expected TOOL_OPERATION_NOT_IN_PROGRESS';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'TOOL_OPERATION_NOT_IN_PROGRESS' THEN RAISE; END IF;
    END;

    -- 9. Mark second operation UNCERTAIN then admin-reconcile to COMPENSATED
    PERFORM execution.complete_tool_operation(
        v_op_id2, v_exec_id, v_epoch, 'UNCERTAIN',
        NULL, '{"reason":"simulated_crash"}'::jsonb, 'TOOL_TIMEOUT'
    );
    v_rec_res := execution.reconcile_tool_operation_admin(
        v_op_id2, 'COMPENSATED', 'manual-check-048', NULL
    );
    IF v_rec_res->>'operation_status' <> 'COMPENSATED' THEN
        RAISE EXCEPTION 'Expected COMPENSATED, got %', v_rec_res;
    END IF;

    -- 10. Confirm observability audit logs recorded
    SELECT count(*)
    INTO v_log_count
    FROM observability.logs
    WHERE execution_id = v_exec_id
      AND event_type IN ('TOOL_OPERATION_STARTED', 'TOOL_OPERATION_VERIFIED', 'TOOL_OPERATION_UNCERTAIN');
    IF v_log_count <> 4 THEN
        RAISE EXCEPTION 'Expected 4 tool audit log rows, got %', v_log_count;
    END IF;

    RAISE NOTICE 'ALL_MIGRATION_048_TESTS_PASSED';
END;
$$;

ROLLBACK;