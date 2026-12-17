CREATE TABLE agents.tools (
    tool_code VARCHAR(100) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    input_schema JSONB NOT NULL DEFAULT '{}',
    output_schema JSONB NOT NULL DEFAULT '{}',
    timeout_seconds INTEGER NOT NULL DEFAULT 60
        CHECK (timeout_seconds > 0),
    requires_approval BOOLEAN NOT NULL DEFAULT FALSE,
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    version INTEGER NOT NULL DEFAULT 1
        CHECK (version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE agents.role_tools (
    role_code VARCHAR(50) NOT NULL
        REFERENCES agents.roles(role_code),
    tool_code VARCHAR(100) NOT NULL
        REFERENCES agents.tools(tool_code),
    is_allowed BOOLEAN NOT NULL DEFAULT FALSE,
    restrictions JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (role_code, tool_code)
);

CREATE TABLE agents.configuration_versions (
    configuration_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    role_code VARCHAR(50) NOT NULL
        REFERENCES agents.roles(role_code),
    version INTEGER NOT NULL CHECK (version > 0),
    configuration JSONB NOT NULL DEFAULT '{}',
    prompt_version TEXT,
    content_hash VARCHAR(64) NOT NULL
        CHECK (content_hash ~ '^[a-f0-9]{64}$'),
    change_reason TEXT NOT NULL,
    created_by VARCHAR(100) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (role_code, version)
);

CREATE TABLE execution.operations (
    operation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    execution_id UUID NOT NULL,
    lease_epoch BIGINT NOT NULL,
    operation_key VARCHAR(255) NOT NULL,
    operation_type VARCHAR(100) NOT NULL,
    target_ref TEXT NOT NULL,
    input_hash VARCHAR(64) NOT NULL
        CHECK (input_hash ~ '^[a-f0-9]{64}$'),
    status VARCHAR(30) NOT NULL DEFAULT 'PLANNED'
        CHECK (status IN (
            'PLANNED', 'IN_PROGRESS', 'VERIFIED',
            'FAILED', 'UNCERTAIN', 'RECONCILING',
            'COMPENSATED', 'CANCELLED'
        )),
    result_ref TEXT,
    verification_evidence JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    verified_at TIMESTAMPTZ,
    UNIQUE (project_id, operation_key),
    FOREIGN KEY (project_id, task_id, execution_id)
        REFERENCES execution.leases(
            project_id, task_id, execution_id
        ),
    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(
            execution_id, lease_epoch
        )
);

CREATE TABLE execution.circuit_breakers (
    circuit_key VARCHAR(255) PRIMARY KEY,
    service_name VARCHAR(100) NOT NULL,
    state VARCHAR(20) NOT NULL DEFAULT 'CLOSED'
        CHECK (state IN ('CLOSED', 'OPEN', 'HALF_OPEN')),
    failure_count INTEGER NOT NULL DEFAULT 0
        CHECK (failure_count >= 0),
    success_count INTEGER NOT NULL DEFAULT 0
        CHECK (success_count >= 0),
    failure_window_started_at TIMESTAMPTZ,
    last_failure_at TIMESTAMPTZ,
    opened_at TIMESTAMPTZ,
    next_probe_at TIMESTAMPTZ,
    probe_owner TEXT,
    probe_expires_at TIMESTAMPTZ,
    cooldown_seconds INTEGER NOT NULL DEFAULT 30
        CHECK (cooldown_seconds BETWEEN 1 AND 600),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE llm.cache_claims (
    claim_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    execution_id UUID NOT NULL,
    lease_epoch BIGINT NOT NULL,
    cache_key VARCHAR(128) NOT NULL,
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    released_at TIMESTAMPTZ,
    FOREIGN KEY (project_id, task_id, execution_id)
        REFERENCES execution.leases(
            project_id, task_id, execution_id
        ),
    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(
            execution_id, lease_epoch
        ),
    CHECK (expires_at > claimed_at)
);

CREATE UNIQUE INDEX uq_active_cache_claim
ON llm.cache_claims(project_id, cache_key)
WHERE released_at IS NULL;

CREATE INDEX idx_operations_execution
ON execution.operations(execution_id);

CREATE INDEX idx_operations_unresolved
ON execution.operations(updated_at)
WHERE status IN ('UNCERTAIN', 'RECONCILING');

CREATE INDEX idx_cache_claim_expiry
ON llm.cache_claims(expires_at)
WHERE released_at IS NULL;

INSERT INTO execution.circuit_breakers
    (circuit_key, service_name, cooldown_seconds)
VALUES
    ('POSTGRESQL', 'PostgreSQL', 30),
    ('GIT', 'Git', 30),
    ('API', 'FastAPI', 30),
    ('UTILITIES', 'Python Utilities', 30),
    ('OLLAMA', 'Ollama', 60),
    ('DOCKER', 'Docker', 60),
    ('GROQ', 'Groq', 120),
    ('GEMINI', 'Google Gemini', 120),
    ('OPENROUTER', 'OpenRouter', 120),
    ('CLOUDFLARE', 'Cloudflare Workers AI', 120);
