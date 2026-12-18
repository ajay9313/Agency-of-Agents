CREATE TABLE tasks.queue_admission_guard (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE
        CHECK (singleton),
    revision BIGINT NOT NULL DEFAULT 0
);

INSERT INTO tasks.queue_admission_guard(singleton)
VALUES (TRUE);

CREATE FUNCTION tasks.enforce_queue_capacity()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    project_pending BIGINT;
    total_pending BIGINT;
BEGIN
    IF NEW.status <> 'PENDING' THEN
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'PENDING'
            AND OLD.project_id = NEW.project_id
        THEN
            RETURN NEW;
        END IF;
    END IF;

    UPDATE tasks.queue_admission_guard
    SET revision = revision + 1
    WHERE singleton = TRUE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'QUEUE_GUARD_MISSING';
    END IF;

    SELECT
        COUNT(*) FILTER (
            WHERE project_id = NEW.project_id
        ),
        COUNT(*)
    INTO project_pending, total_pending
    FROM tasks.tasks
    WHERE status = 'PENDING'
        AND task_id <> NEW.task_id;

    IF project_pending >= 100 THEN
        RAISE EXCEPTION 'PROJECT_QUEUE_LIMIT_REACHED'
            USING ERRCODE = '23514';
    END IF;

    IF total_pending >= 500 THEN
        RAISE EXCEPTION 'SYSTEM_QUEUE_LIMIT_REACHED'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_enforce_queue_capacity
BEFORE INSERT OR UPDATE OF status, project_id
ON tasks.tasks
FOR EACH ROW
EXECUTE FUNCTION tasks.enforce_queue_capacity();
