CREATE TABLE agents.workflows (
    workflow_code VARCHAR(10) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    n8n_workflow_id TEXT UNIQUE,
    description TEXT,
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE agents.roles (
    role_code VARCHAR(50) PRIMARY KEY,
    workflow_code VARCHAR(10) NOT NULL
        REFERENCES agents.workflows(workflow_code),
    parent_role_code VARCHAR(50),
    name VARCHAR(255) NOT NULL,
    role_type VARCHAR(20) NOT NULL
        CHECK (role_type IN ('MAIN', 'SPECIALIST')),
    description TEXT,
    configuration JSONB NOT NULL DEFAULT '{}',
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workflow_code, role_code),
    FOREIGN KEY (workflow_code, parent_role_code)
        REFERENCES agents.roles(workflow_code, role_code),
    CHECK (parent_role_code IS DISTINCT FROM role_code),
    CHECK (
        (role_type = 'MAIN' AND parent_role_code IS NULL)
        OR
        (role_type = 'SPECIALIST' AND parent_role_code IS NOT NULL)
    ),
    CHECK (workflow_code NOT IN ('WF-00', 'WF-13'))
);

CREATE UNIQUE INDEX uq_main_role_per_workflow
ON agents.roles(workflow_code)
WHERE role_type = 'MAIN';

CREATE TYPE tasks.task_state AS ENUM (
    'CREATED',
    'PENDING',
    'ASSIGNED',
    'IN_PROGRESS',
    'VALIDATING',
    'UNDER_REVIEW',
    'COMPLETED',
    'WAITING_FOR_SUBTASKS',
    'BLOCKED',
    'FAILED',
    'TIMED_OUT',
    'REJECTED',
    'PAUSED',
    'CANCELLED'
);

CREATE TABLE tasks.tasks (
    task_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    request_id UUID,
    parent_task_id UUID,
    assigned_role_code VARCHAR(50)
        REFERENCES agents.roles(role_code),
    correlation_id UUID NOT NULL DEFAULT gen_random_uuid(),
    title VARCHAR(255) NOT NULL,
    instruction TEXT NOT NULL,
    acceptance_criteria TEXT,
    status tasks.task_state NOT NULL DEFAULT 'CREATED',
    waiting_reason TEXT,
    next_eligible_at TIMESTAMPTZ,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    UNIQUE (project_id, task_id),
    FOREIGN KEY (project_id, request_id)
        REFERENCES projects.requests(project_id, request_id),
    FOREIGN KEY (project_id, parent_task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CHECK (parent_task_id IS DISTINCT FROM task_id)
);

CREATE TABLE tasks.dependencies (
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    prerequisite_task_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (project_id, task_id, prerequisite_task_id),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    FOREIGN KEY (project_id, prerequisite_task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CHECK (task_id <> prerequisite_task_id)
);

CREATE TABLE tasks.state_history (
    history_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    correlation_id UUID NOT NULL,
    previous_status tasks.task_state,
    new_status tasks.task_state NOT NULL,
    changed_by VARCHAR(100) NOT NULL,
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CHECK (previous_status IS DISTINCT FROM new_status)
);
