ALTER TABLE tasks.tasks
ADD COLUMN operational_class SMALLINT NOT NULL DEFAULT 0
CHECK (operational_class >= 0),
ADD COLUMN deadline_at TIMESTAMPTZ,
ADD COLUMN eligible_since TIMESTAMPTZ;

CREATE VIEW tasks.queue_preview
WITH (security_invoker = true)
AS
WITH queue AS (
    SELECT
        t.task_id,
        t.project_id,
        t.assigned_role_code,
        t.operational_class,
        t.priority,
        t.deadline_at,
        t.created_at,
        t.eligible_since,
        t.next_eligible_at,
        t.waiting_reason,
        (
            t.next_eligible_at IS NULL
            OR t.next_eligible_at <= NOW()
        ) AS is_due,
        NOT EXISTS (
            SELECT 1
            FROM tasks.dependencies d
            JOIN tasks.tasks p
                ON p.project_id = d.project_id
                AND p.task_id = d.prerequisite_task_id
            WHERE d.project_id = t.project_id
                AND d.task_id = t.task_id
                AND p.status <> 'COMPLETED'
        ) AS dependencies_ready,
        NOT EXISTS (
            SELECT 1
            FROM execution.leases l
            WHERE l.task_id = t.task_id
                AND l.released_at IS NULL
        ) AS ownership_free,
        COALESCE(
            r.is_enabled AND w.is_enabled,
            FALSE
        ) AS role_enabled
    FROM tasks.tasks t
    LEFT JOIN agents.roles r
        ON r.role_code = t.assigned_role_code
    LEFT JOIN agents.workflows w
        ON w.workflow_code = r.workflow_code
    WHERE t.status = 'PENDING'
)
SELECT
    *,
    CASE
        WHEN priority = 100 THEN 100
        WHEN eligible_since IS NULL
            OR NOT is_due
            OR NOT dependencies_ready
            OR NOT ownership_free
            OR NOT role_enabled
        THEN priority
        ELSE LEAST(
            99,
            priority + 5 * FLOOR(
                GREATEST(
                    0,
                    EXTRACT(EPOCH FROM (
                        NOW() - GREATEST(
                            eligible_since,
                            COALESCE(
                                next_eligible_at,
                                eligible_since
                            )
                        )
                    ))
                ) / 300
            )
        )::INTEGER
    END AS effective_priority
FROM queue;
