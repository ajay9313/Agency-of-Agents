-- Migration 048: Seed Trusted Tool Registry, Role Grants, and Lease-Scoped Audit/Auth Functions

BEGIN;

-- 1. Seed core workspace, git, and pytest tools in agents.tools
INSERT INTO agents.tools (
    tool_code,
    name,
    description,
    input_schema,
    output_schema,
    timeout_seconds,
    requires_approval,
    is_enabled,
    version
)
VALUES
(
    'workspace.list_files',
    'Workspace List Files',
    'List non-linked files inside permitted project workspace subdirectories.',
    '{"type":"object","additionalProperties":false,"properties":{"subdir":{"type":"string","enum":["repository","docs","tests","worktrees","uploads","artifacts"]},"relative_path":{"type":"string","maxLength":512},"max_depth":{"type":"integer","minimum":1,"maximum":6},"max_entries":{"type":"integer","minimum":1,"maximum":500}}}'::jsonb,
    '{"type":"object","required":["subdir","entries","count"]}'::jsonb,
    15,
    FALSE,
    TRUE,
    1
),
(
    'workspace.read_file',
    'Workspace Read File',
    'Read a bounded UTF-8 file from permitted project workspace subdirectories.',
    '{"type":"object","additionalProperties":false,"required":["relative_path"],"properties":{"subdir":{"type":"string","enum":["repository","docs","tests","worktrees","uploads"]},"relative_path":{"type":"string","minLength":1,"maxLength":512},"max_bytes":{"type":"integer","minimum":1,"maximum":262144}}}'::jsonb,
    '{"type":"object","required":["subdir","relative_path","content","sha256","size_bytes"]}'::jsonb,
    15,
    FALSE,
    TRUE,
    1
),
(
    'workspace.write_file',
    'Workspace Write File',
    'Atomically write a bounded UTF-8 file inside permitted writable subdirectories.',
    '{"type":"object","additionalProperties":false,"required":["relative_path","content"],"properties":{"subdir":{"type":"string","enum":["repository","docs","tests","worktrees"]},"relative_path":{"type":"string","minLength":1,"maxLength":512},"content":{"type":"string","maxLength":262144},"overwrite":{"type":"boolean"}}}'::jsonb,
    '{"type":"object","required":["subdir","relative_path","sha256","size_bytes"]}'::jsonb,
    15,
    FALSE,
    TRUE,
    1
),
(
    'git.status',
    'Git Status',
    'Inspect porcelain status in the project repository or an isolated worktree.',
    '{"type":"object","additionalProperties":false,"properties":{"worktree_name":{"type":["string","null"],"maxLength":64}}}'::jsonb,
    '{"type":"object","required":["clean","porcelain","entries"]}'::jsonb,
    20,
    FALSE,
    TRUE,
    1
),
(
    'git.diff',
    'Git Diff',
    'Inspect unified diffs in the project repository or an isolated worktree.',
    '{"type":"object","additionalProperties":false,"properties":{"worktree_name":{"type":["string","null"],"maxLength":64},"staged":{"type":"boolean"},"paths":{"type":"array","items":{"type":"string"},"maxItems":50}}}'::jsonb,
    '{"type":"object","required":["staged","diff"]}'::jsonb,
    20,
    FALSE,
    TRUE,
    1
),
(
    'git.commit',
    'Git Commit',
    'Stage explicit paths, secret-scan staged additions, and commit to the project repo.',
    '{"type":"object","additionalProperties":false,"required":["paths","message"],"properties":{"worktree_name":{"type":["string","null"],"maxLength":64},"paths":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":50},"message":{"type":"string","minLength":3,"maxLength":200}}}'::jsonb,
    '{"type":"object","required":["commit_sha","paths","message"]}'::jsonb,
    30,
    FALSE,
    TRUE,
    1
),
(
    'pytest.run',
    'Pytest Runner',
    'Execute pytest inside the project repository or worktree with a scrubbed environment.',
    '{"type":"object","additionalProperties":false,"properties":{"worktree_name":{"type":["string","null"],"maxLength":64},"target_paths":{"type":"array","items":{"type":"string"},"maxItems":20},"max_fail":{"type":"integer","minimum":1,"maximum":50},"timeout_seconds":{"type":"integer","minimum":5,"maximum":120}}}'::jsonb,
    '{"type":"object","required":["exit_code","passed","stdout","stderr","targets"]}'::jsonb,
    120,
    FALSE,
    TRUE,
    1
)
ON CONFLICT (tool_code) DO UPDATE
SET name = EXCLUDED.name,
    description = EXCLUDED.description,
    input_schema = EXCLUDED.input_schema,
    output_schema = EXCLUDED.output_schema,
    timeout_seconds = EXCLUDED.timeout_seconds,
    requires_approval = EXCLUDED.requires_approval,
    is_enabled = EXCLUDED.is_enabled,
    version = EXCLUDED.version,
    updated_at = now();

-- 2. Seed MVP least-privilege role-tool grants in agents.role_tools
INSERT INTO agents.role_tools (role_code, tool_code, is_allowed, restrictions)
VALUES
-- PM
('PM', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","uploads","artifacts"]}'::jsonb),
('PM', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","uploads"]}'::jsonb),
('PM', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
-- TL
('TL', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('TL', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('TL', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs","tests"]}'::jsonb),
('TL', 'git.status',           TRUE, '{}'::jsonb),
('TL', 'git.diff',             TRUE, '{}'::jsonb),
-- SA
('SA', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests"]}'::jsonb),
('SA', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests"]}'::jsonb),
('SA', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('SA', 'git.status',           TRUE, '{}'::jsonb),
('SA', 'git.diff',             TRUE, '{}'::jsonb),
-- FE
('FE', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE', 'git.status',           TRUE, '{}'::jsonb),
('FE', 'git.diff',             TRUE, '{}'::jsonb),
('FE', 'git.commit',           TRUE, '{}'::jsonb),
('FE', 'pytest.run',           TRUE, '{}'::jsonb),
-- BE
('BE', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE', 'git.status',           TRUE, '{}'::jsonb),
('BE', 'git.diff',             TRUE, '{}'::jsonb),
('BE', 'git.commit',           TRUE, '{}'::jsonb),
('BE', 'pytest.run',           TRUE, '{}'::jsonb),
-- QA
('QA', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees","uploads"]}'::jsonb),
('QA', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees","uploads"]}'::jsonb),
('QA', 'workspace.write_file', TRUE, '{"allowed_subdirs":["tests","docs"]}'::jsonb),
('QA', 'git.status',           TRUE, '{}'::jsonb),
('QA', 'git.diff',             TRUE, '{}'::jsonb),
('QA', 'pytest.run',           TRUE, '{}'::jsonb),
-- SE
('SE', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE', 'git.status',           TRUE, '{}'::jsonb),
('SE', 'git.diff',             TRUE, '{}'::jsonb),
-- DO
('DO', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DO', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DO', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","worktrees"]}'::jsonb),
('DO', 'git.status',           TRUE, '{}'::jsonb),
('DO', 'git.diff',             TRUE, '{}'::jsonb),
('DO', 'git.commit',           TRUE, '{}'::jsonb),
('DO', 'pytest.run',           TRUE, '{}'::jsonb)
ON CONFLICT (role_code, tool_code) DO UPDATE
SET is_allowed = EXCLUDED.is_allowed,
    restrictions = EXCLUDED.restrictions,
    updated_at = now();

-- 3. Read enabled tool policies from PostgreSQL
CREATE OR REPLACE FUNCTION agents.list_role_tool_policies(
    p_role_code TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'role_code', rt.role_code,
                'tool_code', t.tool_code,
                'is_allowed', rt.is_allowed,
                'restrictions', rt.restrictions,
                'timeout_seconds', t.timeout_seconds,
                'requires_approval', t.requires_approval,
                'version', t.version
            )
            ORDER BY rt.role_code, t.tool_code
        ),
        '[]'::jsonb
    )
    FROM agents.role_tools rt
    JOIN agents.tools t
        ON t.tool_code = rt.tool_code
    JOIN agents.roles r
        ON r.role_code = rt.role_code
    WHERE t.is_enabled = TRUE
      AND rt.is_allowed = TRUE
      AND (p_role_code IS NULL OR rt.role_code = p_role_code);
$$;

-- 4. Lease-scoped tool authorization, idempotent operation registration, and start audit
CREATE OR REPLACE FUNCTION execution.begin_tool_operation(
    p_project_id UUID,
    p_task_id UUID,
    p_execution_id UUID,
    p_lease_epoch BIGINT,
    p_role_code TEXT,
    p_agent_execution_id TEXT,
    p_tool_code TEXT,
    p_operation_key TEXT,
    p_target_ref TEXT,
    p_input_hash TEXT,
    p_approval_ref TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_start execution.agent_starts%ROWTYPE;
    v_task RECORD;
    v_role RECORD;
    v_tool RECORD;
    v_grant RECORD;
    v_existing execution.operations%ROWTYPE;
    v_op_id UUID;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_approval TEXT := NULLIF(TRIM(COALESCE(p_approval_ref, '')), '');
BEGIN
    IF p_project_id IS NULL OR p_task_id IS NULL OR p_execution_id IS NULL
       OR p_lease_epoch IS NULL OR p_lease_epoch < 1
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_CONTEXT';
    END IF;

    IF p_role_code IS NULL OR p_role_code !~ '^[A-Z][A-Z0-9-]{0,49}$' THEN
        RAISE EXCEPTION 'INVALID_ROLE_CODE';
    END IF;

    IF p_agent_execution_id IS NULL
       OR length(TRIM(p_agent_execution_id)) = 0
       OR length(p_agent_execution_id) > 128
    THEN
        RAISE EXCEPTION 'INVALID_AGENT_EXECUTION_ID';
    END IF;

    IF p_tool_code IS NULL OR length(TRIM(p_tool_code)) < 3 OR length(p_tool_code) > 100 THEN
        RAISE EXCEPTION 'INVALID_TOOL_CODE';
    END IF;

    IF p_operation_key IS NULL
       OR length(TRIM(p_operation_key)) = 0
       OR length(p_operation_key) > 255
    THEN
        RAISE EXCEPTION 'INVALID_OPERATION_KEY';
    END IF;

    IF p_target_ref IS NULL
       OR length(TRIM(p_target_ref)) = 0
       OR length(p_target_ref) > 1024
    THEN
        RAISE EXCEPTION 'INVALID_TARGET_REF';
    END IF;

    IF p_input_hash IS NULL OR p_input_hash !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'INVALID_INPUT_HASH';
    END IF;

    -- Lock and verify active execution lease
    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = p_execution_id
      AND lease_epoch = p_lease_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    IF v_lease.project_id <> p_project_id
       OR v_lease.task_id <> p_task_id
       OR v_lease.role_code <> p_role_code
    THEN
        RAISE EXCEPTION 'LEASE_SCOPE_MISMATCH';
    END IF;

    IF v_lease.state <> 'ACTIVE'
       OR v_lease.released_at IS NOT NULL
       OR v_lease.expires_at <= v_now
    THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_ACTIVE';
    END IF;

    -- Verify registered agent execution
    SELECT *
    INTO v_start
    FROM execution.agent_starts
    WHERE execution_id = p_execution_id
      AND lease_epoch = p_lease_epoch
      AND agent_execution_id = p_agent_execution_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_EXECUTION_NOT_AUTHORIZED';
    END IF;

    -- Verify task is currently IN_PROGRESS for this role
    SELECT task_id, correlation_id, status, assigned_role_code
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = p_project_id
      AND task_id = p_task_id;

    IF NOT FOUND
       OR v_task.status <> 'IN_PROGRESS'
       OR v_task.assigned_role_code IS DISTINCT FROM p_role_code
    THEN
        RAISE EXCEPTION 'TASK_NOT_IN_PROGRESS';
    END IF;

    -- Verify role, tool, and explicit role-tool grant
    SELECT role_code, is_enabled
    INTO v_role
    FROM agents.roles
    WHERE role_code = p_role_code;

    IF NOT FOUND OR NOT v_role.is_enabled THEN
        RAISE EXCEPTION 'ROLE_NOT_ENABLED';
    END IF;

    SELECT tool_code, timeout_seconds, requires_approval, is_enabled, version
    INTO v_tool
    FROM agents.tools
    WHERE tool_code = p_tool_code;

    IF NOT FOUND OR NOT v_tool.is_enabled THEN
        RAISE EXCEPTION 'TOOL_NOT_ENABLED';
    END IF;

    SELECT is_allowed, restrictions
    INTO v_grant
    FROM agents.role_tools
    WHERE role_code = p_role_code
      AND tool_code = p_tool_code;

    IF NOT FOUND OR NOT v_grant.is_allowed THEN
        RAISE EXCEPTION 'TOOL_NOT_AUTHORIZED';
    END IF;

    IF v_tool.requires_approval AND v_approval IS NULL THEN
        RAISE EXCEPTION 'TOOL_APPROVAL_REQUIRED';
    END IF;

    -- Check idempotent replay vs conflicting reuse of operation_key
    SELECT *
    INTO v_existing
    FROM execution.operations
    WHERE project_id = p_project_id
      AND operation_key = p_operation_key
    FOR UPDATE;

    IF FOUND THEN
        IF v_existing.task_id <> p_task_id
           OR v_existing.execution_id <> p_execution_id
           OR v_existing.lease_epoch <> p_lease_epoch
           OR v_existing.operation_type <> p_tool_code
           OR v_existing.target_ref <> p_target_ref
           OR v_existing.input_hash <> p_input_hash
        THEN
            RAISE EXCEPTION 'TOOL_OPERATION_CONFLICT';
        END IF;

        RETURN jsonb_build_object(
            'status', 'OPERATION_ALREADY_EXISTS',
            'operation_id', v_existing.operation_id,
            'operation_status', v_existing.status,
            'result_ref', v_existing.result_ref,
            'tool_code', v_tool.tool_code,
            'role_code', p_role_code,
            'timeout_seconds', v_tool.timeout_seconds,
            'requires_approval', v_tool.requires_approval,
            'restrictions', v_grant.restrictions
        );
    END IF;

    INSERT INTO execution.operations (
        project_id,
        task_id,
        execution_id,
        lease_epoch,
        operation_key,
        operation_type,
        target_ref,
        input_hash,
        status,
        verification_evidence,
        created_at,
        updated_at
    )
    VALUES (
        p_project_id,
        p_task_id,
        p_execution_id,
        p_lease_epoch,
        p_operation_key,
        p_tool_code,
        p_target_ref,
        p_input_hash,
        'IN_PROGRESS',
        jsonb_build_object(
            'tool_code', p_tool_code,
            'tool_version', v_tool.version,
            'role_code', p_role_code,
            'agent_execution_id', p_agent_execution_id,
            'approval_ref', v_approval
        ),
        v_now,
        v_now
    )
    RETURNING operation_id INTO v_op_id;

    INSERT INTO observability.logs (
        project_id,
        task_id,
        execution_id,
        correlation_id,
        workflow_code,
        role_code,
        log_level,
        event_type,
        message,
        details
    )
    VALUES (
        p_project_id,
        p_task_id,
        p_execution_id,
        v_task.correlation_id,
        v_start.workflow_code,
        p_role_code,
        'INFO',
        'TOOL_OPERATION_STARTED',
        'Started tool operation ' || p_tool_code,
        jsonb_build_object(
            'operation_id', v_op_id,
            'operation_key', p_operation_key,
            'tool_code', p_tool_code,
            'target_ref', p_target_ref,
            'input_hash', p_input_hash
        )
    );

    RETURN jsonb_build_object(
        'status', 'OPERATION_STARTED',
        'operation_id', v_op_id,
        'operation_status', 'IN_PROGRESS',
        'result_ref', NULL,
        'tool_code', v_tool.tool_code,
        'role_code', p_role_code,
        'timeout_seconds', v_tool.timeout_seconds,
        'requires_approval', v_tool.requires_approval,
        'restrictions', v_grant.restrictions
    );
END;
$$;

-- 5. Finalize a running tool operation and write completion audit log
CREATE OR REPLACE FUNCTION execution.complete_tool_operation(
    p_operation_id UUID,
    p_execution_id UUID,
    p_lease_epoch BIGINT,
    p_outcome TEXT,
    p_result_ref TEXT DEFAULT NULL,
    p_evidence JSONB DEFAULT '{}'::jsonb,
    p_error_code TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_op execution.operations%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_start execution.agent_starts%ROWTYPE;
    v_corr UUID;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_merged_evidence JSONB;
    v_level VARCHAR(20);
    v_verified_at TIMESTAMPTZ;
BEGIN
    IF p_operation_id IS NULL OR p_execution_id IS NULL
       OR p_lease_epoch IS NULL OR p_lease_epoch < 1
    THEN
        RAISE EXCEPTION 'INVALID_OPERATION_CONTEXT';
    END IF;

    IF p_outcome NOT IN ('VERIFIED', 'FAILED', 'UNCERTAIN', 'CANCELLED') THEN
        RAISE EXCEPTION 'INVALID_TOOL_OUTCOME';
    END IF;

    IF p_evidence IS NOT NULL AND jsonb_typeof(p_evidence) <> 'object' THEN
        RAISE EXCEPTION 'INVALID_VERIFICATION_EVIDENCE';
    END IF;

    SELECT *
    INTO v_op
    FROM execution.operations
    WHERE operation_id = p_operation_id
      AND execution_id = p_execution_id
      AND lease_epoch = p_lease_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TOOL_OPERATION_NOT_FOUND';
    END IF;

    IF v_op.status NOT IN ('PLANNED', 'IN_PROGRESS') THEN
        RAISE EXCEPTION 'TOOL_OPERATION_NOT_IN_PROGRESS';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = p_execution_id
      AND lease_epoch = p_lease_epoch;

    SELECT *
    INTO v_start
    FROM execution.agent_starts
    WHERE execution_id = p_execution_id
      AND lease_epoch = p_lease_epoch;

    SELECT correlation_id
    INTO v_corr
    FROM tasks.tasks
    WHERE project_id = v_op.project_id
      AND task_id = v_op.task_id;

    v_merged_evidence := v_op.verification_evidence || COALESCE(p_evidence, '{}'::jsonb);
    IF p_error_code IS NOT NULL AND length(TRIM(p_error_code)) > 0 THEN
        v_merged_evidence := v_merged_evidence || jsonb_build_object('error_code', TRIM(p_error_code));
    END IF;

    v_verified_at := CASE WHEN p_outcome = 'VERIFIED' THEN v_now ELSE v_op.verified_at END;

    UPDATE execution.operations
    SET status = p_outcome,
        result_ref = COALESCE(NULLIF(TRIM(COALESCE(p_result_ref, '')), ''), result_ref),
        verification_evidence = v_merged_evidence,
        updated_at = v_now,
        verified_at = v_verified_at
    WHERE operation_id = p_operation_id;

    v_level := CASE p_outcome
        WHEN 'VERIFIED' THEN 'INFO'
        WHEN 'UNCERTAIN' THEN 'ERROR'
        ELSE 'WARNING'
    END;

    INSERT INTO observability.logs (
        project_id,
        task_id,
        execution_id,
        correlation_id,
        workflow_code,
        role_code,
        log_level,
        event_type,
        message,
        details
    )
    VALUES (
        v_op.project_id,
        v_op.task_id,
        v_op.execution_id,
        v_corr,
        v_start.workflow_code,
        v_lease.role_code,
        v_level,
        'TOOL_OPERATION_' || p_outcome,
        'Tool operation ' || v_op.operation_type || ' finished with ' || p_outcome,
        jsonb_build_object(
            'operation_id', v_op.operation_id,
            'operation_key', v_op.operation_key,
            'tool_code', v_op.operation_type,
            'result_ref', p_result_ref,
            'error_code', p_error_code
        )
    );

    RETURN jsonb_build_object(
        'status', 'OPERATION_COMPLETED',
        'operation_id', v_op.operation_id,
        'operation_status', p_outcome,
        'verified_at', v_verified_at
    );
END;
$$;

-- 6. Admin reconciliation for UNCERTAIN or RECONCILING tool operations
CREATE OR REPLACE FUNCTION execution.reconcile_tool_operation_admin(
    p_operation_id UUID,
    p_resolution TEXT,
    p_evidence_ref TEXT,
    p_result_ref TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_op execution.operations%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_verified_at TIMESTAMPTZ;
BEGIN
    IF p_operation_id IS NULL THEN
        RAISE EXCEPTION 'INVALID_OPERATION_ID';
    END IF;

    IF p_resolution NOT IN ('VERIFIED', 'FAILED', 'COMPENSATED') THEN
        RAISE EXCEPTION 'INVALID_RECONCILIATION_RESOLUTION';
    END IF;

    IF p_evidence_ref IS NULL OR length(TRIM(p_evidence_ref)) = 0 THEN
        RAISE EXCEPTION 'RECONCILIATION_EVIDENCE_REQUIRED';
    END IF;

    SELECT *
    INTO v_op
    FROM execution.operations
    WHERE operation_id = p_operation_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TOOL_OPERATION_NOT_FOUND';
    END IF;

    IF v_op.status NOT IN ('UNCERTAIN', 'RECONCILING') THEN
        RAISE EXCEPTION 'TOOL_OPERATION_NOT_RECONCILABLE';
    END IF;

    v_verified_at := CASE WHEN p_resolution = 'VERIFIED' THEN v_now ELSE v_op.verified_at END;

    UPDATE execution.operations
    SET status = p_resolution,
        result_ref = COALESCE(NULLIF(TRIM(COALESCE(p_result_ref, '')), ''), result_ref),
        verification_evidence = verification_evidence || jsonb_build_object(
            'reconciled_by', current_user,
            'reconciled_at', v_now,
            'reconciliation_evidence_ref', TRIM(p_evidence_ref),
            'resolution', p_resolution
        ),
        updated_at = v_now,
        verified_at = v_verified_at
    WHERE operation_id = p_operation_id;

    RETURN jsonb_build_object(
        'status', 'OPERATION_RECONCILED',
        'operation_id', v_op.operation_id,
        'operation_status', p_resolution,
        'verified_at', v_verified_at
    );
END;
$$;

-- 7. Lock down PUBLIC execute permissions; grant to agency_tool_executor if role exists
REVOKE ALL ON FUNCTION agents.list_role_tool_policies(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.begin_tool_operation(UUID, UUID, UUID, BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.complete_tool_operation(UUID, UUID, BIGINT, TEXT, TEXT, JSONB, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.reconcile_tool_operation_admin(UUID, TEXT, TEXT, TEXT) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agency_tool_executor') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA agents, execution TO agency_tool_executor';
        EXECUTE 'GRANT EXECUTE ON FUNCTION agents.list_role_tool_policies(TEXT) TO agency_tool_executor';
        EXECUTE 'GRANT EXECUTE ON FUNCTION execution.begin_tool_operation(UUID, UUID, UUID, BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) TO agency_tool_executor';
        EXECUTE 'GRANT EXECUTE ON FUNCTION execution.complete_tool_operation(UUID, UUID, BIGINT, TEXT, TEXT, JSONB, TEXT) TO agency_tool_executor';
    END IF;
END;
$$;

COMMIT;