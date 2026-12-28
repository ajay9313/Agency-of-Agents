-- Migration 055: Operator Password Auth, Session Lifecycle, and Project Management CRUD

BEGIN;

-- ============================================================================
-- 1. AUTHENTICATION & SESSION LIFECYCLE
-- ============================================================================

CREATE OR REPLACE FUNCTION security.get_login_candidate(p_username TEXT)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_user security.users%ROWTYPE;
BEGIN
    IF p_username IS NULL OR length(TRIM(p_username)) NOT BETWEEN 1 AND 100 THEN
        RETURN NULL;
    END IF;

    SELECT *
    INTO v_user
    FROM security.users
    WHERE username = TRIM(p_username);

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    RETURN jsonb_build_object(
        'user_id', v_user.user_id,
        'username', v_user.username,
        'password_hash', v_user.password_hash,
        'is_admin', v_user.is_admin,
        'is_enabled', v_user.is_enabled,
        'failed_login_attempts', v_user.failed_login_attempts,
        'locked_until', v_user.locked_until
    );
END;
$function$;


CREATE OR REPLACE FUNCTION security.record_login_failure(
    p_username TEXT,
    p_max_attempts INTEGER DEFAULT 5,
    p_lockout_minutes INTEGER DEFAULT 15
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_user security.users%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_attempts INTEGER;
    v_locked_until TIMESTAMPTZ := NULL;
BEGIN
    SELECT *
    INTO v_user
    FROM security.users
    WHERE username = TRIM(COALESCE(p_username, ''))
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO security.audit_logs (
            action, resource_type, resource_id, outcome, details
        )
        VALUES (
            'LOGIN_FAILED',
            'USER',
            LEFT(TRIM(COALESCE(p_username, 'unknown')), 100),
            'DENIED',
            jsonb_build_object('reason', 'USER_NOT_FOUND')
        );
        RETURN jsonb_build_object('recorded', TRUE, 'locked', FALSE);
    END IF;

    v_attempts := v_user.failed_login_attempts + 1;
    IF v_attempts >= GREATEST(1, COALESCE(p_max_attempts, 5)) THEN
        v_locked_until := v_now + make_interval(mins => GREATEST(1, COALESCE(p_lockout_minutes, 15)));
    END IF;

    UPDATE security.users
    SET failed_login_attempts = v_attempts,
        locked_until = COALESCE(v_locked_until, locked_until),
        updated_at = v_now
    WHERE user_id = v_user.user_id;

    INSERT INTO security.audit_logs (
        user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_user.user_id,
        'LOGIN_FAILED',
        'USER',
        v_user.username,
        'DENIED',
        jsonb_build_object(
            'failed_login_attempts', v_attempts,
            'locked_until', v_locked_until
        )
    );

    RETURN jsonb_build_object(
        'recorded', TRUE,
        'failed_login_attempts', v_attempts,
        'locked', (v_locked_until IS NOT NULL),
        'locked_until', v_locked_until
    );
END;
$function$;


CREATE OR REPLACE FUNCTION security.create_operator_session(
    p_user_id UUID,
    p_token_hash TEXT,
    p_ttl_hours INTEGER DEFAULT 12
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_user security.users%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_expires TIMESTAMPTZ;
    v_session_id UUID;
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'INVALID_TOKEN_HASH';
    END IF;

    IF p_ttl_hours IS NULL OR p_ttl_hours NOT BETWEEN 1 AND 720 THEN
        RAISE EXCEPTION 'INVALID_SESSION_TTL';
    END IF;

    SELECT *
    INTO v_user
    FROM security.users
    WHERE user_id = p_user_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'USER_NOT_FOUND';
    END IF;

    IF NOT v_user.is_enabled THEN
        RAISE EXCEPTION 'OPERATOR_DISABLED';
    END IF;

    IF v_user.locked_until IS NOT NULL AND v_user.locked_until > v_now THEN
        RAISE EXCEPTION 'ACCOUNT_LOCKED';
    END IF;

    v_expires := v_now + make_interval(hours => p_ttl_hours);

    UPDATE security.users
    SET failed_login_attempts = 0,
        locked_until = NULL,
        updated_at = v_now
    WHERE user_id = v_user.user_id;

    INSERT INTO security.sessions (
        user_id, token_hash, created_at, last_activity_at, expires_at
    )
    VALUES (
        v_user.user_id, p_token_hash, v_now, v_now, v_expires
    )
    RETURNING session_id INTO v_session_id;

    INSERT INTO security.audit_logs (
        user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_user.user_id,
        'LOGIN_SUCCEEDED',
        'SESSION',
        v_session_id::TEXT,
        'ALLOWED',
        jsonb_build_object('username', v_user.username, 'expires_at', v_expires)
    );

    RETURN jsonb_build_object(
        'session_id', v_session_id,
        'user_id', v_user.user_id,
        'username', v_user.username,
        'is_admin', v_user.is_admin,
        'expires_at', v_expires
    );
END;
$function$;


CREATE OR REPLACE FUNCTION security.revoke_operator_session(p_token_hash TEXT)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_sess security.sessions%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'INVALID_SESSION';
    END IF;

    SELECT *
    INTO v_sess
    FROM security.sessions
    WHERE token_hash = p_token_hash
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_SESSION';
    END IF;

    IF v_sess.revoked_at IS NULL THEN
        UPDATE security.sessions
        SET revoked_at = v_now
        WHERE session_id = v_sess.session_id;

        INSERT INTO security.audit_logs (
            user_id, action, resource_type, resource_id, outcome, details
        )
        VALUES (
            v_sess.user_id,
            'LOGOUT',
            'SESSION',
            v_sess.session_id::TEXT,
            'ALLOWED',
            jsonb_build_object('revoked_at', v_now)
        );
    END IF;

    RETURN jsonb_build_object(
        'status', 'LOGGED_OUT',
        'session_id', v_sess.session_id,
        'revoked_at', COALESCE(v_sess.revoked_at, v_now)
    );
END;
$function$;


-- ============================================================================
-- 2. PROJECT MANAGEMENT CRUD FUNCTIONS
-- ============================================================================

CREATE OR REPLACE FUNCTION projects.create_project_admin(
    p_name TEXT,
    p_description TEXT DEFAULT NULL,
    p_workspace_path TEXT DEFAULT NULL,
    p_repository_path TEXT DEFAULT NULL,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_name TEXT := TRIM(COALESCE(p_name, ''));
    v_desc TEXT := NULLIF(TRIM(COALESCE(p_description, '')), '');
    v_ws TEXT := NULLIF(TRIM(COALESCE(p_workspace_path, '')), '');
    v_repo TEXT := NULLIF(TRIM(COALESCE(p_repository_path, '')), '');
    v_proj projects.projects%ROWTYPE;
BEGIN
    IF length(v_name) NOT BETWEEN 2 AND 200 THEN
        RAISE EXCEPTION 'INVALID_PROJECT_NAME';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    BEGIN
        INSERT INTO projects.projects (
            name, description, status, workspace_path, repository_path, created_at, updated_at
        )
        VALUES (
            v_name, v_desc, 'CREATED', v_ws, v_repo, v_now, v_now
        )
        RETURNING * INTO v_proj;
    EXCEPTION
        WHEN unique_violation THEN
            RAISE EXCEPTION 'PROJECT_PATH_ALREADY_EXISTS';
    END;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_proj.project_id,
        p_actor_id,
        'PROJECT_CREATED',
        'PROJECT',
        v_proj.project_id::TEXT,
        'ALLOWED',
        jsonb_build_object('name', v_proj.name, 'status', v_proj.status)
    );

    RETURN to_jsonb(v_proj);
END;
$function$;


CREATE OR REPLACE FUNCTION projects.update_project_admin(
    p_project_id UUID,
    p_name TEXT DEFAULT NULL,
    p_description TEXT DEFAULT NULL,
    p_status TEXT DEFAULT NULL,
    p_workspace_path TEXT DEFAULT NULL,
    p_repository_path TEXT DEFAULT NULL,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_proj projects.projects%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_name TEXT;
    v_status TEXT;
BEGIN
    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_proj
    FROM projects.projects
    WHERE project_id = p_project_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_NOT_FOUND';
    END IF;

    v_name := CASE WHEN p_name IS NULL THEN v_proj.name ELSE TRIM(p_name) END;
    IF length(v_name) NOT BETWEEN 2 AND 200 THEN
        RAISE EXCEPTION 'INVALID_PROJECT_NAME';
    END IF;

    v_status := CASE WHEN p_status IS NULL THEN v_proj.status ELSE UPPER(TRIM(p_status)) END;
    IF v_status NOT IN ('CREATED', 'ACTIVE', 'PAUSED', 'COMPLETED', 'ARCHIVED') THEN
        RAISE EXCEPTION 'INVALID_PROJECT_STATUS';
    END IF;

    BEGIN
        UPDATE projects.projects
        SET name = v_name,
            description = CASE WHEN p_description IS NULL THEN description ELSE NULLIF(TRIM(p_description), '') END,
            status = v_status,
            workspace_path = CASE WHEN p_workspace_path IS NULL THEN workspace_path ELSE NULLIF(TRIM(p_workspace_path), '') END,
            repository_path = CASE WHEN p_repository_path IS NULL THEN repository_path ELSE NULLIF(TRIM(p_repository_path), '') END,
            version = version + 1,
            updated_at = v_now
        WHERE project_id = p_project_id
        RETURNING * INTO v_proj;
    EXCEPTION
        WHEN unique_violation THEN
            RAISE EXCEPTION 'PROJECT_PATH_ALREADY_EXISTS';
    END;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_proj.project_id,
        p_actor_id,
        'PROJECT_UPDATED',
        'PROJECT',
        v_proj.project_id::TEXT,
        'ALLOWED',
        jsonb_build_object('name', v_proj.name, 'status', v_proj.status, 'version', v_proj.version)
    );

    RETURN to_jsonb(v_proj);
END;
$function$;


CREATE OR REPLACE FUNCTION projects.create_request_admin(
    p_project_id UUID,
    p_request_type TEXT,
    p_request_content TEXT,
    p_source_channel TEXT DEFAULT 'WEB_UI',
    p_idempotency_key TEXT DEFAULT NULL,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_type TEXT := UPPER(TRIM(COALESCE(p_request_type, '')));
    v_content TEXT := TRIM(COALESCE(p_request_content, ''));
    v_channel TEXT := UPPER(TRIM(COALESCE(p_source_channel, 'WEB_UI')));
    v_idem TEXT := COALESCE(NULLIF(TRIM(COALESCE(p_idempotency_key, '')), ''), 'req-' || gen_random_uuid()::TEXT);
    v_req projects.requests%ROWTYPE;
BEGIN
    IF v_type NOT IN ('FEATURE', 'BUGFIX', 'REFACTOR', 'SECURITY', 'INFRA', 'RESEARCH', 'GENERAL') THEN
        RAISE EXCEPTION 'INVALID_REQUEST_TYPE';
    END IF;

    IF length(v_content) NOT BETWEEN 3 AND 10000 THEN
        RAISE EXCEPTION 'INVALID_REQUEST_CONTENT';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    PERFORM 1 FROM projects.projects WHERE project_id = p_project_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_req
    FROM projects.requests
    WHERE project_id = p_project_id
      AND idempotency_key = v_idem;

    IF FOUND THEN
        RETURN to_jsonb(v_req) || jsonb_build_object('idempotent_replay', TRUE);
    END IF;

    INSERT INTO projects.requests (
        project_id, request_type, request_content, source_channel, idempotency_key, status, created_at, updated_at
    )
    VALUES (
        p_project_id, v_type, v_content, v_channel, v_idem, 'PENDING', v_now, v_now
    )
    RETURNING * INTO v_req;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        p_project_id,
        p_actor_id,
        v_req.correlation_id,
        'PROJECT_REQUEST_CREATED',
        'REQUEST',
        v_req.request_id::TEXT,
        'ALLOWED',
        jsonb_build_object('request_type', v_req.request_type, 'source_channel', v_req.source_channel)
    );

    RETURN to_jsonb(v_req) || jsonb_build_object('idempotent_replay', FALSE);
END;
$function$;


CREATE OR REPLACE FUNCTION projects.create_requirement_admin(
    p_project_id UUID,
    p_requirement_code TEXT,
    p_title TEXT,
    p_description TEXT,
    p_acceptance_criteria TEXT DEFAULT NULL,
    p_request_id UUID DEFAULT NULL,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_code TEXT := UPPER(TRIM(COALESCE(p_requirement_code, '')));
    v_title TEXT := TRIM(COALESCE(p_title, ''));
    v_desc TEXT := TRIM(COALESCE(p_description, ''));
    v_next_ver INTEGER;
    v_row projects.requirements%ROWTYPE;
BEGIN
    IF length(v_code) NOT BETWEEN 2 AND 50 THEN
        RAISE EXCEPTION 'INVALID_REQUIREMENT_CODE';
    END IF;

    IF length(v_title) NOT BETWEEN 2 AND 200 THEN
        RAISE EXCEPTION 'INVALID_REQUIREMENT_TITLE';
    END IF;

    IF length(v_desc) NOT BETWEEN 2 AND 10000 THEN
        RAISE EXCEPTION 'INVALID_REQUIREMENT_DESCRIPTION';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    PERFORM 1 FROM projects.projects WHERE project_id = p_project_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_NOT_FOUND';
    END IF;

    IF p_request_id IS NOT NULL THEN
        PERFORM 1 FROM projects.requests WHERE project_id = p_project_id AND request_id = p_request_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'REQUEST_NOT_FOUND';
        END IF;
    END IF;

    SELECT COALESCE(MAX(version), 0) + 1
    INTO v_next_ver
    FROM projects.requirements
    WHERE project_id = p_project_id
      AND requirement_code = v_code;

    INSERT INTO projects.requirements (
        project_id, request_id, requirement_code, title, description,
        acceptance_criteria, status, version, created_at, updated_at
    )
    VALUES (
        p_project_id, p_request_id, v_code, v_title, v_desc,
        NULLIF(TRIM(COALESCE(p_acceptance_criteria, '')), ''), 'DRAFT', v_next_ver, v_now, v_now
    )
    RETURNING * INTO v_row;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        p_project_id,
        p_actor_id,
        'REQUIREMENT_CREATED',
        'REQUIREMENT',
        v_row.requirement_id::TEXT,
        'ALLOWED',
        jsonb_build_object('code', v_row.requirement_code, 'version', v_row.version)
    );

    RETURN to_jsonb(v_row);
END;
$function$;


CREATE OR REPLACE FUNCTION projects.create_milestone_admin(
    p_project_id UUID,
    p_title TEXT,
    p_description TEXT DEFAULT NULL,
    p_target_date DATE DEFAULT NULL,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_title TEXT := TRIM(COALESCE(p_title, ''));
    v_row projects.milestones%ROWTYPE;
BEGIN
    IF length(v_title) NOT BETWEEN 2 AND 200 THEN
        RAISE EXCEPTION 'INVALID_MILESTONE_TITLE';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    PERFORM 1 FROM projects.projects WHERE project_id = p_project_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_NOT_FOUND';
    END IF;

    INSERT INTO projects.milestones (
        project_id, title, description, target_date, status, created_at, updated_at
    )
    VALUES (
        p_project_id, v_title, NULLIF(TRIM(COALESCE(p_description, '')), ''),
        p_target_date, 'PENDING', v_now, v_now
    )
    RETURNING * INTO v_row;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        p_project_id,
        p_actor_id,
        'MILESTONE_CREATED',
        'MILESTONE',
        v_row.milestone_id::TEXT,
        'ALLOWED',
        jsonb_build_object('title', v_row.title, 'target_date', v_row.target_date)
    );

    RETURN to_jsonb(v_row);
END;
$function$;


CREATE OR REPLACE FUNCTION projects.update_milestone_status_admin(
    p_milestone_id UUID,
    p_status TEXT,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_status TEXT := UPPER(TRIM(COALESCE(p_status, '')));
    v_row projects.milestones%ROWTYPE;
BEGIN
    IF v_status NOT IN ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED') THEN
        RAISE EXCEPTION 'INVALID_MILESTONE_STATUS';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    UPDATE projects.milestones
    SET status = v_status,
        completed_at = CASE WHEN v_status = 'COMPLETED' THEN COALESCE(completed_at, v_now) ELSE NULL END,
        updated_at = v_now
    WHERE milestone_id = p_milestone_id
    RETURNING * INTO v_row;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'MILESTONE_NOT_FOUND';
    END IF;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_row.project_id,
        p_actor_id,
        'MILESTONE_UPDATED',
        'MILESTONE',
        v_row.milestone_id::TEXT,
        'ALLOWED',
        jsonb_build_object('status', v_row.status)
    );

    RETURN to_jsonb(v_row);
END;
$function$;


CREATE OR REPLACE FUNCTION tasks.create_task_admin(
    p_project_id UUID,
    p_assigned_role_code TEXT,
    p_title TEXT,
    p_instruction TEXT,
    p_priority SMALLINT DEFAULT 50,
    p_request_id UUID DEFAULT NULL,
    p_parent_task_id UUID DEFAULT NULL,
    p_enqueue_immediately BOOLEAN DEFAULT FALSE,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_role TEXT := UPPER(TRIM(COALESCE(p_assigned_role_code, '')));
    v_title TEXT := TRIM(COALESCE(p_title, ''));
    v_instr TEXT := TRIM(COALESCE(p_instruction, ''));
    v_task tasks.tasks%ROWTYPE;
BEGIN
    IF length(v_title) NOT BETWEEN 2 AND 250 THEN
        RAISE EXCEPTION 'INVALID_TASK_TITLE';
    END IF;

    IF length(v_instr) NOT BETWEEN 3 AND 20000 THEN
        RAISE EXCEPTION 'INVALID_TASK_INSTRUCTION';
    END IF;

    IF p_priority NOT IN (25, 50, 75, 100) THEN
        RAISE EXCEPTION 'INVALID_TASK_PRIORITY';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    PERFORM 1 FROM projects.projects WHERE project_id = p_project_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_NOT_FOUND';
    END IF;

    PERFORM 1 FROM agents.roles WHERE role_code = v_role AND is_enabled = TRUE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_ROLE_CODE';
    END IF;

    IF p_request_id IS NOT NULL THEN
        PERFORM 1 FROM projects.requests WHERE project_id = p_project_id AND request_id = p_request_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'REQUEST_NOT_FOUND';
        END IF;
    END IF;

    IF p_parent_task_id IS NOT NULL THEN
        PERFORM 1 FROM tasks.tasks WHERE project_id = p_project_id AND task_id = p_parent_task_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'PARENT_TASK_NOT_FOUND';
        END IF;
    END IF;

    INSERT INTO tasks.tasks (
        project_id, request_id, parent_task_id, assigned_role_code,
        title, instruction, priority, status
    )
    VALUES (
        p_project_id, p_request_id, p_parent_task_id, v_role,
        v_title, v_instr, p_priority, 'CREATED'
    )
    RETURNING * INTO v_task;

    IF COALESCE(p_enqueue_immediately, FALSE) THEN
        UPDATE tasks.tasks
        SET status = 'PENDING'
        WHERE project_id = p_project_id
          AND task_id = v_task.task_id
        RETURNING * INTO v_task;
        PERFORM tasks.refresh_queue_eligibility();
    END IF;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        p_project_id,
        p_actor_id,
        v_task.correlation_id,
        'TASK_CREATED',
        'TASK',
        v_task.task_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'assigned_role_code', v_task.assigned_role_code,
            'priority', v_task.priority,
            'status', v_task.status
        )
    );

    RETURN to_jsonb(v_task);
END;
$function$;


-- ============================================================================
-- 3. LEAST-PRIVILEGE GRANTS FOR agency_control_plane
-- ============================================================================

REVOKE ALL ON FUNCTION security.get_login_candidate(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION security.record_login_failure(TEXT, INTEGER, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION security.create_operator_session(UUID, TEXT, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION security.revoke_operator_session(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION projects.create_project_admin(TEXT, TEXT, TEXT, TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION projects.update_project_admin(UUID, TEXT, TEXT, TEXT, TEXT, TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION projects.create_request_admin(UUID, TEXT, TEXT, TEXT, TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION projects.create_requirement_admin(UUID, TEXT, TEXT, TEXT, TEXT, UUID, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION projects.create_milestone_admin(UUID, TEXT, TEXT, DATE, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION projects.update_milestone_status_admin(UUID, TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION tasks.create_task_admin(UUID, TEXT, TEXT, TEXT, SMALLINT, UUID, UUID, BOOLEAN, UUID) FROM PUBLIC;

GRANT USAGE ON SCHEMA artifacts TO agency_control_plane;

GRANT SELECT ON
    projects.requests,
    projects.requirements,
    projects.milestones,
    artifacts.artifacts,
    agents.roles
TO agency_control_plane;

GRANT EXECUTE ON FUNCTION security.get_login_candidate(TEXT) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION security.record_login_failure(TEXT, INTEGER, INTEGER) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION security.create_operator_session(UUID, TEXT, INTEGER) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION security.revoke_operator_session(TEXT) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION projects.create_project_admin(TEXT, TEXT, TEXT, TEXT, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION projects.update_project_admin(UUID, TEXT, TEXT, TEXT, TEXT, TEXT, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION projects.create_request_admin(UUID, TEXT, TEXT, TEXT, TEXT, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION projects.create_requirement_admin(UUID, TEXT, TEXT, TEXT, TEXT, UUID, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION projects.create_milestone_admin(UUID, TEXT, TEXT, DATE, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION projects.update_milestone_status_admin(UUID, TEXT, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION tasks.create_task_admin(UUID, TEXT, TEXT, TEXT, SMALLINT, UUID, UUID, BOOLEAN, UUID) TO agency_control_plane;

COMMIT;
