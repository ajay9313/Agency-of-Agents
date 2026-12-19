CREATE VIEW tasks.queue_readiness
WITH (security_invoker = true)
AS
SELECT
    q.*,
    t.version AS task_version,
    w.n8n_workflow_id,
    (
        q.is_due
        AND q.dependencies_ready
        AND q.ownership_free
        AND q.role_enabled
        AND w.n8n_workflow_id IS NOT NULL
        AND trim(w.n8n_workflow_id) <> ''
        AND (
            q.deadline_at IS NULL
            OR q.deadline_at > NOW()
        )
        AND NOT EXISTS (
            SELECT 1
            FROM tasks.tasks child
            WHERE child.project_id = q.project_id
                AND child.parent_task_id = q.task_id
                AND child.status <> 'COMPLETED'
        )
    ) IS TRUE AS is_ready
FROM tasks.queue_preview q
JOIN tasks.tasks t
    ON t.project_id = q.project_id
    AND t.task_id = q.task_id
LEFT JOIN agents.roles r
    ON r.role_code = q.assigned_role_code
LEFT JOIN agents.workflows w
    ON w.workflow_code = r.workflow_code;


CREATE FUNCTION tasks.refresh_queue_eligibility()
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
    affected INTEGER;
    v_now TIMESTAMPTZ := statement_timestamp();
BEGIN
    UPDATE tasks.tasks t
    SET eligible_since = CASE
        WHEN q.is_ready THEN v_now
        ELSE NULL
    END
    FROM tasks.queue_readiness q
    WHERE t.task_id = q.task_id
        AND t.project_id = q.project_id
        AND t.status = 'PENDING'
        AND (
            (
                q.is_ready
                AND (
                    t.eligible_since IS NULL
                    OR t.eligible_since > v_now
                )
            )
            OR
            (
                NOT q.is_ready
                AND t.eligible_since IS NOT NULL
            )
        );

    GET DIAGNOSTICS affected = ROW_COUNT;

    RETURN affected;
END;
$$;


CREATE FUNCTION tasks.select_next_task()
RETURNS TABLE (
    project_id UUID,
    task_id UUID,
    task_version INTEGER,
    role_code TEXT,
    n8n_workflow_id TEXT,
    effective_priority INTEGER
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        q.project_id,
        q.task_id,
        q.task_version,
        q.assigned_role_code::TEXT,
        q.n8n_workflow_id,
        q.effective_priority::INTEGER
    FROM tasks.queue_readiness q
    WHERE q.is_ready
        AND q.eligible_since IS NOT NULL
        AND q.eligible_since <= statement_timestamp()
    ORDER BY
        q.operational_class DESC,
        q.effective_priority DESC,
        q.deadline_at ASC NULLS LAST,
        q.created_at ASC,
        q.task_id ASC
    LIMIT 1;
$$;


REVOKE ALL ON FUNCTION
    tasks.refresh_queue_eligibility()
FROM PUBLIC;

REVOKE ALL ON FUNCTION
    tasks.select_next_task()
FROM PUBLIC;
