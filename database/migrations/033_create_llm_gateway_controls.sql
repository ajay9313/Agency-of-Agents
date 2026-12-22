CREATE TABLE llm.gateway_control (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE
        CHECK (singleton),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    online_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    policy_version INTEGER NOT NULL DEFAULT 1
        CHECK (policy_version > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (NOT online_enabled OR enabled)
);

INSERT INTO llm.gateway_control(singleton)
VALUES (TRUE);

REVOKE ALL ON llm.gateway_control FROM PUBLIC;


UPDATE llm.providers
SET base_url = 'http://127.0.0.1:11434',
    privacy_policy = privacy_policy ||
        jsonb_build_object(
            'local_only', TRUE,
            'external_processing', FALSE
        ),
    updated_at = clock_timestamp()
WHERE provider_id = 'OLLAMA'
    AND provider_type = 'LOCAL'
    AND NOT is_enabled;


INSERT INTO llm.models (
    provider_id,
    model_name,
    model_version,
    capabilities,
    configuration,
    stable_version,
    context_limit,
    output_limit,
    status
)
VALUES (
    'OLLAMA',
    'qwen3:4b-instruct-2507-q4_K_M',
    '0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0',
    '{
        "completion": true,
        "tools": true,
        "thinking": true
    }'::JSONB,
    '{
        "adapter": "ollama",
        "architecture": "qwen3",
        "model_context_limit": 262144,
        "num_ctx": 4096,
        "num_predict": 1024,
        "local_only": true
    }'::JSONB,
    TRUE,
    4096,
    1024,
    'REGISTERED'
);


CREATE UNIQUE INDEX uq_llm_outstanding_request
ON llm.requests(execution_id)
WHERE status IN (
    'PENDING',
    'RESERVED',
    'IN_PROGRESS',
    'RECONCILING'
);
