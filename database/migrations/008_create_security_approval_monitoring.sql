CREATE TABLE security.users (
    user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username VARCHAR(100) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0
        CHECK (failed_login_attempts >= 0),
    locked_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE security.sessions (
    session_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES security.users(user_id),
    token_hash VARCHAR(64) NOT NULL UNIQUE
        CHECK (token_hash ~ '^[a-f0-9]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
        DEFAULT (NOW() + INTERVAL '12 hours'),
    revoked_at TIMESTAMPTZ,
    CHECK (expires_at > created_at)
);

CREATE TABLE security.project_permissions (
    permission_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES security.users(user_id),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    permission_level SMALLINT NOT NULL
        CHECK (permission_level BETWEEN 0 AND 5),
    operation VARCHAR(100) NOT NULL,
    is_allowed BOOLEAN NOT NULL DEFAULT FALSE,
    granted_by UUID NOT NULL REFERENCES security.users(user_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    UNIQUE (user_id, project_id, operation, permission_level)
);

CREATE TABLE security.audit_logs (
    audit_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID REFERENCES projects.projects(project_id),
    user_id UUID REFERENCES security.users(user_id),
    role_code VARCHAR(50) REFERENCES agents.roles(role_code),
    correlation_id UUID,
    action VARCHAR(100) NOT NULL,
    resource_type VARCHAR(50),
    resource_id TEXT,
    outcome VARCHAR(20) NOT NULL
        CHECK (outcome IN ('ALLOWED', 'DENIED', 'FAILED')),
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE approvals.approvals (
    approval_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    task_id UUID,
    artifact_id UUID,
    gate_code VARCHAR(10) NOT NULL
        CHECK (gate_code IN (
            'AG01', 'AG02', 'AG03', 'AG04',
            'AG05', 'AG06', 'AG07'
        )),
    operation_key VARCHAR(255) NOT NULL,
    target_version TEXT NOT NULL,
    target_hash VARCHAR(64) NOT NULL
        CHECK (target_hash ~ '^[a-f0-9]{64}$'),
    requested_by UUID REFERENCES security.users(user_id),
    reviewer_id UUID REFERENCES security.users(user_id),
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING'
        CHECK (status IN (
            'PENDING', 'APPROVED', 'REJECTED',
            'EXPIRED', 'REVOKED', 'CONSUMED'
        )),
    evidence JSONB NOT NULL DEFAULT '{}',
    decision_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    FOREIGN KEY (project_id, artifact_id)
        REFERENCES artifacts.artifacts(project_id, artifact_id),
    CHECK (expires_at > created_at),
    CHECK (reviewer_id IS NULL OR
        reviewer_id IS DISTINCT FROM requested_by),
    CHECK (
        status NOT IN ('APPROVED', 'REJECTED', 'CONSUMED')
        OR (reviewer_id IS NOT NULL AND decided_at IS NOT NULL)
    ),
    CHECK ((status = 'CONSUMED') = (consumed_at IS NOT NULL))
);

CREATE UNIQUE INDEX uq_active_approval_operation
ON approvals.approvals(project_id, operation_key)
WHERE status IN ('PENDING', 'APPROVED', 'CONSUMED');

CREATE TABLE observability.logs (
    log_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID REFERENCES projects.projects(project_id),
    task_id UUID,
    correlation_id UUID,
    workflow_code VARCHAR(10)
        REFERENCES agents.workflows(workflow_code),
    role_code VARCHAR(50) REFERENCES agents.roles(role_code),
    log_level VARCHAR(20) NOT NULL
        CHECK (log_level IN (
            'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'
        )),
    event_type VARCHAR(100) NOT NULL,
    message TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CHECK (task_id IS NULL OR project_id IS NOT NULL)
);

CREATE TABLE observability.errors (
    error_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID REFERENCES projects.projects(project_id),
    task_id UUID,
    execution_id UUID,
    correlation_id UUID,
    error_code VARCHAR(100) NOT NULL,
    error_category VARCHAR(100) NOT NULL,
    error_message TEXT NOT NULL,
    retryable BOOLEAN NOT NULL DEFAULT FALSE,
    evidence JSONB NOT NULL DEFAULT '{}',
    root_cause TEXT,
    corrective_action TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    FOREIGN KEY (project_id, task_id, execution_id)
        REFERENCES execution.leases(
            project_id, task_id, execution_id
        ),
    CHECK (task_id IS NULL OR project_id IS NOT NULL),
    CHECK (execution_id IS NULL OR task_id IS NOT NULL)
);

CREATE TABLE observability.validations (
    validation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    task_id UUID,
    artifact_id UUID NOT NULL,
    validator_role_code VARCHAR(50)
        REFERENCES agents.roles(role_code),
    quality_gate VARCHAR(10) NOT NULL
        CHECK (quality_gate ~ '^QG-(0[1-9]|10)$'),
    result VARCHAR(20) NOT NULL
        CHECK (result IN ('PASSED', 'FAILED', 'BLOCKED')),
    evidence JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    FOREIGN KEY (project_id, artifact_id)
        REFERENCES artifacts.artifacts(project_id, artifact_id)
);

CREATE TABLE observability.inference_metrics (
    metric_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id UUID NOT NULL REFERENCES llm.requests(request_id),
    input_tokens BIGINT CHECK (input_tokens >= 0),
    output_tokens BIGINT CHECK (output_tokens >= 0),
    is_estimated BOOLEAN NOT NULL DEFAULT FALSE,
    duration_ms BIGINT CHECK (duration_ms >= 0),
    ttft_ms BIGINT CHECK (ttft_ms >= 0),
    tokens_per_second NUMERIC(12,3)
        CHECK (tokens_per_second >= 0),
    cache_hit BOOLEAN NOT NULL DEFAULT FALSE,
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    sanitized_error TEXT,
    resource_metrics JSONB NOT NULL DEFAULT '{}',
    quality_metrics JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_security_audit_project
ON security.audit_logs(project_id, created_at);

CREATE INDEX idx_security_sessions_user
ON security.sessions(user_id);

CREATE INDEX idx_approval_pending
ON approvals.approvals(project_id, expires_at)
WHERE status = 'PENDING';

CREATE INDEX idx_logs_project
ON observability.logs(project_id, created_at);

CREATE INDEX idx_logs_correlation
ON observability.logs(correlation_id);

CREATE INDEX idx_errors_unresolved
ON observability.errors(created_at)
WHERE resolved_at IS NULL;

CREATE INDEX idx_validations_artifact
ON observability.validations(project_id, artifact_id);

CREATE INDEX idx_inference_metrics_request
ON observability.inference_metrics(request_id);
