CREATE TABLE tasks.allowed_transitions (
    from_state tasks.task_state NOT NULL,
    to_state tasks.task_state NOT NULL,
    PRIMARY KEY (from_state, to_state),
    CHECK (from_state <> to_state)
);

INSERT INTO tasks.allowed_transitions VALUES
    ('CREATED', 'PENDING'),
    ('CREATED', 'BLOCKED'),
    ('CREATED', 'PAUSED'),
    ('CREATED', 'CANCELLED'),

    ('PENDING', 'ASSIGNED'),
    ('PENDING', 'BLOCKED'),
    ('PENDING', 'PAUSED'),
    ('PENDING', 'CANCELLED'),

    ('ASSIGNED', 'IN_PROGRESS'),
    ('ASSIGNED', 'BLOCKED'),
    ('ASSIGNED', 'FAILED'),
    ('ASSIGNED', 'TIMED_OUT'),
    ('ASSIGNED', 'PAUSED'),
    ('ASSIGNED', 'CANCELLED'),

    ('IN_PROGRESS', 'VALIDATING'),
    ('IN_PROGRESS', 'UNDER_REVIEW'),
    ('IN_PROGRESS', 'WAITING_FOR_SUBTASKS'),
    ('IN_PROGRESS', 'BLOCKED'),
    ('IN_PROGRESS', 'FAILED'),
    ('IN_PROGRESS', 'TIMED_OUT'),
    ('IN_PROGRESS', 'PAUSED'),
    ('IN_PROGRESS', 'CANCELLED'),

    ('VALIDATING', 'UNDER_REVIEW'),
    ('VALIDATING', 'COMPLETED'),
    ('VALIDATING', 'FAILED'),
    ('VALIDATING', 'BLOCKED'),
    ('VALIDATING', 'TIMED_OUT'),
    ('VALIDATING', 'PAUSED'),
    ('VALIDATING', 'CANCELLED'),

    ('UNDER_REVIEW', 'PENDING'),
    ('UNDER_REVIEW', 'COMPLETED'),
    ('UNDER_REVIEW', 'REJECTED'),
    ('UNDER_REVIEW', 'BLOCKED'),
    ('UNDER_REVIEW', 'PAUSED'),
    ('UNDER_REVIEW', 'CANCELLED'),

    ('WAITING_FOR_SUBTASKS', 'PENDING'),
    ('WAITING_FOR_SUBTASKS', 'BLOCKED'),
    ('WAITING_FOR_SUBTASKS', 'FAILED'),
    ('WAITING_FOR_SUBTASKS', 'PAUSED'),
    ('WAITING_FOR_SUBTASKS', 'CANCELLED'),

    ('BLOCKED', 'PENDING'),
    ('BLOCKED', 'PAUSED'),
    ('BLOCKED', 'CANCELLED'),

    ('FAILED', 'PENDING'),
    ('FAILED', 'BLOCKED'),
    ('FAILED', 'CANCELLED'),

    ('TIMED_OUT', 'PENDING'),
    ('TIMED_OUT', 'BLOCKED'),
    ('TIMED_OUT', 'CANCELLED'),

    ('REJECTED', 'PENDING'),
    ('REJECTED', 'CANCELLED'),

    ('PAUSED', 'PENDING'),
    ('PAUSED', 'BLOCKED'),
    ('PAUSED', 'CANCELLED');

CREATE FUNCTION tasks.validate_state_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'CREATED' THEN
            RAISE EXCEPTION 'INVALID_INITIAL_TASK_STATE';
        END IF;

        RETURN NEW;
    END IF;

    IF OLD.status = NEW.status THEN
        RETURN NEW;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM tasks.allowed_transitions
        WHERE from_state = OLD.status
            AND to_state = NEW.status
    ) THEN
        RAISE EXCEPTION
            'INVALID_TASK_TRANSITION: % -> %',
            OLD.status, NEW.status;
    END IF;

    NEW.version := OLD.version + 1;
    NEW.updated_at := clock_timestamp();
    NEW.eligible_since := NULL;

    IF NEW.status = 'COMPLETED' THEN
        NEW.completed_at := clock_timestamp();
    ELSE
        NEW.completed_at := NULL;
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_validate_task_state
BEFORE INSERT OR UPDATE OF status
ON tasks.tasks
FOR EACH ROW
EXECUTE FUNCTION tasks.validate_state_transition();

CREATE FUNCTION tasks.record_state_history()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    previous_state tasks.task_state;
BEGIN
    IF TG_OP = 'INSERT' THEN
        previous_state := NULL;
    ELSE
        IF OLD.status = NEW.status THEN
            RETURN NEW;
        END IF;

        previous_state := OLD.status;
    END IF;

    INSERT INTO tasks.state_history (
        project_id,
        task_id,
        correlation_id,
        previous_status,
        new_status,
        changed_by
    )
    VALUES (
        NEW.project_id,
        NEW.task_id,
        NEW.correlation_id,
        previous_state,
        NEW.status,
        current_user
    );

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_record_task_state
AFTER INSERT OR UPDATE OF status
ON tasks.tasks
FOR EACH ROW
EXECUTE FUNCTION tasks.record_state_history();
