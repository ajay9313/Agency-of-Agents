CREATE TABLE llm.providers (
    provider_id VARCHAR(50) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    provider_type VARCHAR(20) NOT NULL
        CHECK (provider_type IN ('LOCAL', 'ONLINE')),
    base_url TEXT,
    credential_ref TEXT,
    free_policy JSONB NOT NULL DEFAULT '{}',
    privacy_policy JSONB NOT NULL DEFAULT '{}',
    policy_version INTEGER NOT NULL DEFAULT 1
        CHECK (policy_version > 0),
    free_eligibility_verified BOOLEAN NOT NULL DEFAULT FALSE,
    privacy_verified BOOLEAN NOT NULL DEFAULT FALSE,
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (
        NOT is_enabled
        OR (
            privacy_verified
            AND (
                provider_type = 'LOCAL'
                OR free_eligibility_verified
            )
        )
    )
);

CREATE TABLE llm.models (
    model_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_id VARCHAR(50) NOT NULL
        REFERENCES llm.providers(provider_id),
    model_name VARCHAR(255) NOT NULL,
    model_version VARCHAR(255) NOT NULL,
    capabilities JSONB NOT NULL DEFAULT '{}',
    configuration JSONB NOT NULL DEFAULT '{}',
    benchmark_results JSONB NOT NULL DEFAULT '{}',
    stable_version BOOLEAN NOT NULL DEFAULT FALSE,
    context_limit INTEGER CHECK (context_limit > 0),
    output_limit INTEGER CHECK (output_limit > 0),
    status VARCHAR(30) NOT NULL DEFAULT 'REGISTERED'
        CHECK (status IN (
            'REGISTERED', 'TESTING', 'VALIDATED',
            'APPROVED', 'ACTIVE', 'INACTIVE',
            'REJECTED', 'RETIRED'
        )),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (provider_id, model_name, model_version),
    UNIQUE (provider_id, model_id)
);

CREATE TABLE llm.quota_windows (
    window_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_id VARCHAR(50) NOT NULL
        REFERENCES llm.providers(provider_id),
    quota_scope TEXT NOT NULL,
    dimension VARCHAR(50) NOT NULL,
    window_start TIMESTAMPTZ NOT NULL,
    window_end TIMESTAMPTZ NOT NULL,
    quota_limit BIGINT CHECK (quota_limit >= 0),
    observed_usage BIGINT NOT NULL DEFAULT 0
        CHECK (observed_usage >= 0),
    reserved_usage BIGINT NOT NULL DEFAULT 0
        CHECK (reserved_usage >= 0),
    status VARCHAR(30) NOT NULL DEFAULT 'UNVERIFIED'
        CHECK (status IN (
            'UNVERIFIED', 'AVAILABLE',
            'EXHAUSTED', 'RESTRICTED'
        )),
    refreshed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (
        provider_id, quota_scope, dimension,
        window_start, window_end
    ),
    UNIQUE (window_id, provider_id),
    CHECK (window_end > window_start),
    CHECK (status <> 'AVAILABLE' OR quota_limit IS NOT NULL)
);

CREATE TABLE llm.requests (
    request_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL,
    task_id UUID NOT NULL,
    execution_id UUID NOT NULL,
    lease_epoch BIGINT NOT NULL,
    provider_id VARCHAR(50) NOT NULL,
    model_id UUID NOT NULL,
    correlation_id UUID NOT NULL,
    idempotency_key VARCHAR(255) NOT NULL,
    prompt_version TEXT NOT NULL,
    policy_version INTEGER NOT NULL CHECK (policy_version > 0),
    estimated_input_tokens BIGINT NOT NULL DEFAULT 0
        CHECK (estimated_input_tokens >= 0),
    max_output_tokens INTEGER NOT NULL
        CHECK (max_output_tokens > 0),
    actual_input_tokens BIGINT
        CHECK (actual_input_tokens >= 0),
    actual_output_tokens BIGINT
        CHECK (actual_output_tokens >= 0),
    duration_ms BIGINT CHECK (duration_ms >= 0),
    cache_hit BOOLEAN NOT NULL DEFAULT FALSE,
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    status VARCHAR(30) NOT NULL DEFAULT 'PENDING'
        CHECK (status IN (
            'PENDING', 'RESERVED', 'IN_PROGRESS',
            'COMPLETED', 'FAILED', 'DEFERRED',
            'CANCELLED', 'RECONCILING'
        )),
    error_code VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    UNIQUE (project_id, idempotency_key),
    UNIQUE (request_id, provider_id),
    FOREIGN KEY (provider_id, model_id)
        REFERENCES llm.models(provider_id, model_id),
    FOREIGN KEY (project_id, task_id, execution_id)
        REFERENCES execution.leases(
            project_id, task_id, execution_id
        ),
    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(
            execution_id, lease_epoch
        )
);

CREATE TABLE llm.reservations (
    reservation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id UUID NOT NULL,
    window_id UUID NOT NULL,
    provider_id VARCHAR(50) NOT NULL,
    reserved_amount BIGINT NOT NULL
        CHECK (reserved_amount > 0),
    reconciled_amount BIGINT
        CHECK (reconciled_amount >= 0),
    status VARCHAR(30) NOT NULL DEFAULT 'RESERVED'
        CHECK (status IN (
            'RESERVED', 'CONSUMED',
            'RELEASED', 'RECONCILING'
        )),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reconciled_at TIMESTAMPTZ,
    UNIQUE (request_id, window_id),
    FOREIGN KEY (request_id, provider_id)
        REFERENCES llm.requests(request_id, provider_id),
    FOREIGN KEY (window_id, provider_id)
        REFERENCES llm.quota_windows(window_id, provider_id)
);

CREATE TABLE llm.result_cache (
    cache_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    model_id UUID NOT NULL
        REFERENCES llm.models(model_id),
    cache_key VARCHAR(128) NOT NULL,
    prompt_version TEXT NOT NULL,
    policy_version INTEGER NOT NULL CHECK (policy_version > 0),
    input_refs JSONB NOT NULL DEFAULT '[]',
    validated_artifact_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    invalidated_at TIMESTAMPTZ,
    UNIQUE (project_id, cache_key),
    CHECK (expires_at > created_at)
);

CREATE INDEX idx_llm_requests_project
ON llm.requests(project_id, created_at);

CREATE INDEX idx_llm_requests_execution
ON llm.requests(execution_id);

CREATE INDEX idx_llm_quota_lookup
ON llm.quota_windows(provider_id, quota_scope, window_end);

CREATE INDEX idx_llm_active_reservations
ON llm.reservations(window_id)
WHERE status IN ('RESERVED', 'RECONCILING');

CREATE INDEX idx_llm_cache_expiry
ON llm.result_cache(expires_at)
WHERE invalidated_at IS NULL;

INSERT INTO llm.providers
    (provider_id, name, provider_type)
VALUES
    ('OLLAMA', 'Ollama', 'LOCAL'),
    ('GROQ', 'Groq', 'ONLINE'),
    ('GEMINI', 'Google Gemini', 'ONLINE'),
    ('OPENROUTER', 'OpenRouter', 'ONLINE'),
    ('CLOUDFLARE', 'Cloudflare Workers AI', 'ONLINE');
