CREATE TABLE execution.leases (
    execution_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    role_code VARCHAR(50) NOT NULL
        REFERENCES agents.roles(role_code),
    attempt INTEGER NOT NULL CHECK (attempt > 0),
    owner_id TEXT NOT NULL,
    lease_epoch BIGINT NOT NULL CHECK (lease_epoch > 0),
    state VARCHAR(30) NOT NULL DEFAULT 'ACTIVE'
        CHECK (state IN (
            'ACTIVE', 'STOPPING', 'RECONCILING', 'RELEASED'
        )),
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
        DEFAULT (NOW() + INTERVAL '45 seconds'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    released_at TIMESTAMPTZ,
    UNIQUE (task_id, attempt),
    UNIQUE (task_id, lease_epoch),
    UNIQUE (execution_id, lease_epoch),
    UNIQUE (project_id, task_id, execution_id),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CHECK (expires_at > heartbeat_at),
    CHECK ((state = 'RELEASED') = (released_at IS NOT NULL))
);

CREATE UNIQUE INDEX uq_active_execution_per_task
ON execution.leases(task_id)
WHERE released_at IS NULL;

CREATE TABLE execution.slots (
    slot_id VARCHAR(30) PRIMARY KEY,
    kind VARCHAR(20) NOT NULL
        CHECK (kind IN ('AGENT', 'LOCAL', 'ONLINE')),
    slot_number INTEGER NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    execution_id UUID,
    lease_epoch BIGINT,
    claimed_at TIMESTAMPTZ,
    UNIQUE (kind, slot_number),
    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(execution_id, lease_epoch),
    CHECK (
        (kind = 'AGENT' AND slot_number BETWEEN 1 AND 4)
        OR (kind = 'LOCAL' AND slot_number = 1)
        OR (kind = 'ONLINE' AND slot_number BETWEEN 1 AND 3)
    ),
    CHECK (
        (execution_id IS NULL AND lease_epoch IS NULL
            AND claimed_at IS NULL)
        OR
        (execution_id IS NOT NULL AND lease_epoch IS NOT NULL
            AND claimed_at IS NOT NULL AND enabled)
    )
);

CREATE UNIQUE INDEX uq_agent_slot_per_execution
ON execution.slots(execution_id)
WHERE kind = 'AGENT' AND execution_id IS NOT NULL;

CREATE UNIQUE INDEX uq_inference_slot_per_execution
ON execution.slots(execution_id)
WHERE kind IN ('LOCAL', 'ONLINE')
    AND execution_id IS NOT NULL;

CREATE TABLE execution.resource_claims (
    claim_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    resource_key TEXT NOT NULL,
    execution_id UUID NOT NULL,
    lease_epoch BIGINT NOT NULL,
    mode VARCHAR(20) NOT NULL DEFAULT 'EXCLUSIVE'
        CHECK (mode = 'EXCLUSIVE'),
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    released_at TIMESTAMPTZ,
    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(execution_id, lease_epoch)
);

CREATE UNIQUE INDEX uq_active_resource_claim
ON execution.resource_claims(resource_key)
WHERE released_at IS NULL;

CREATE TABLE execution.checkpoints (
    checkpoint_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    execution_id UUID NOT NULL,
    sequence_number INTEGER NOT NULL CHECK (sequence_number > 0),
    checkpoint_data JSONB NOT NULL DEFAULT '{}',
    task_version INTEGER NOT NULL CHECK (task_version > 0),
    artifact_version TEXT,
    is_verified BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (execution_id, sequence_number),
    FOREIGN KEY (project_id, task_id, execution_id)
        REFERENCES execution.leases(project_id, task_id, execution_id)
);

CREATE TABLE execution.failed_tasks (
    failure_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    execution_id UUID NOT NULL UNIQUE,
    error_code VARCHAR(100) NOT NULL,
    error_message TEXT NOT NULL,
    failure_details JSONB NOT NULL DEFAULT '{}',
    status VARCHAR(30) NOT NULL DEFAULT 'PENDING_REVIEW'
        CHECK (status IN (
            'PENDING_REVIEW', 'UNDER_INVESTIGATION',
            'AUTHORIZED', 'REDRIVEN', 'CLOSED'
        )),
    redrive_count INTEGER NOT NULL DEFAULT 0
        CHECK (redrive_count BETWEEN 0 AND 2),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    FOREIGN KEY (project_id, task_id, execution_id)
        REFERENCES execution.leases(project_id, task_id, execution_id)
);

CREATE INDEX idx_task_queue
ON tasks.tasks(next_eligible_at, created_at)
WHERE status = 'PENDING';

INSERT INTO execution.slots
    (slot_id, kind, slot_number, enabled)
VALUES
    ('AGENT-01', 'AGENT', 1, TRUE),
    ('AGENT-02', 'AGENT', 2, FALSE),
    ('AGENT-03', 'AGENT', 3, FALSE),
    ('AGENT-04', 'AGENT', 4, FALSE),
    ('LOCAL-01', 'LOCAL', 1, TRUE),
    ('ONLINE-01', 'ONLINE', 1, FALSE),
    ('ONLINE-02', 'ONLINE', 2, FALSE),
    ('ONLINE-03', 'ONLINE', 3, FALSE);
