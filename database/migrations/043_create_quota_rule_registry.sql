-- Migration 043: API quota rule registry and fail-closed readiness verification

CREATE TABLE llm.quota_rules (
    rule_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_id VARCHAR(50) NOT NULL
        REFERENCES llm.providers(provider_id),
    scope_type VARCHAR(20) NOT NULL
        CHECK (scope_type IN ('PROVIDER_ACCOUNT', 'PROJECT', 'MODEL')),
    model_id UUID NULL,
    quota_scope TEXT NOT NULL,
    dimension VARCHAR(50) NOT NULL
        CHECK (dimension ~ '^[A-Z0-9_]{2,50}$'),
    unit VARCHAR(30) NOT NULL
        CHECK (unit IN (
            'REQUESTS',
            'INPUT_TOKENS',
            'OUTPUT_TOKENS',
            'TOTAL_TOKENS',
            'COMPUTE_UNITS',
            'UNKNOWN'
        )),
    metering_supported BOOLEAN NOT NULL DEFAULT FALSE,
    window_seconds INTEGER NOT NULL
        CHECK (window_seconds > 0 AND window_seconds <= 2678400),
    reset_strategy VARCHAR(30) NOT NULL DEFAULT 'UNKNOWN'
        CHECK (reset_strategy IN (
            'FIXED_UTC',
            'ROLLING',
            'PROVIDER_HEADER',
            'UNKNOWN'
        )),
    quota_limit BIGINT NULL
        CHECK (quota_limit IS NULL OR quota_limit >= 0),
    max_stale_seconds INTEGER NOT NULL DEFAULT 300
        CHECK (max_stale_seconds > 0 AND max_stale_seconds <= 86400),
    policy_version INTEGER NOT NULL
        CHECK (policy_version > 0),
    source_evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    verified_at TIMESTAMPTZ NULL,
    verification_expires_at TIMESTAMPTZ NULL,
    is_required BOOLEAN NOT NULL DEFAULT TRUE,
    is_verified BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT quota_rules_provider_scope_dimension_key
        UNIQUE (provider_id, quota_scope, dimension),
    CONSTRAINT quota_rules_rule_identity_key
        UNIQUE (rule_id, provider_id, quota_scope, dimension),
    CONSTRAINT quota_rules_provider_model_fkey
        FOREIGN KEY (provider_id, model_id)
        REFERENCES llm.models(provider_id, model_id),
    CONSTRAINT quota_rules_scope_consistency_check
        CHECK (
            (
                scope_type = 'PROVIDER_ACCOUNT'
                AND model_id IS NULL
                AND quota_scope = 'ACCOUNT:' || provider_id::TEXT
            )
            OR (
                scope_type = 'MODEL'
                AND model_id IS NOT NULL
                AND quota_scope = 'MODEL:' || model_id::TEXT
            )
            OR (
                scope_type = 'PROJECT'
                AND model_id IS NULL
                AND quota_scope ~ '^PROJECT:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            )
        ),
    CONSTRAINT quota_rules_unknown_unit_unsupported_check
        CHECK (unit <> 'UNKNOWN' OR NOT metering_supported),
    CONSTRAINT quota_rules_verification_consistency_check
        CHECK (
            NOT is_verified
            OR (
                quota_limit IS NOT NULL
                AND quota_limit > 0
                AND unit <> 'UNKNOWN'
                AND reset_strategy <> 'UNKNOWN'
                AND verified_at IS NOT NULL
                AND verification_expires_at IS NOT NULL
                AND verification_expires_at > verified_at
                AND jsonb_typeof(source_evidence) = 'object'
                AND NULLIF(btrim(source_evidence->>'source_type'), '') IS NOT NULL
                AND NULLIF(btrim(source_evidence->>'evidence_ref'), '') IS NOT NULL
            )
        )
);

CREATE INDEX idx_llm_quota_rules_provider_active
    ON llm.quota_rules (provider_id, scope_type, model_id)
    WHERE is_active;

ALTER TABLE llm.quota_windows
    ADD COLUMN IF NOT EXISTS rule_id UUID NULL,
    ADD COLUMN IF NOT EXISTS rule_policy_version INTEGER NULL;

ALTER TABLE llm.quota_windows
    ADD CONSTRAINT quota_windows_rule_policy_version_check
        CHECK (rule_policy_version IS NULL OR rule_policy_version > 0),
    ADD CONSTRAINT quota_windows_rule_identity_fkey
        FOREIGN KEY (rule_id, provider_id, quota_scope, dimension)
        REFERENCES llm.quota_rules(rule_id, provider_id, quota_scope, dimension);

CREATE INDEX idx_llm_quota_windows_rule_span
    ON llm.quota_windows (rule_id, window_start, window_end)
    WHERE rule_id IS NOT NULL;

CREATE OR REPLACE FUNCTION llm.register_quota_rule(
    p_provider_id VARCHAR(50),
    p_scope_type VARCHAR(20),
    p_dimension VARCHAR(50),
    p_unit VARCHAR(30),
    p_window_seconds INTEGER,
    p_reset_strategy VARCHAR(30),
    p_quota_limit BIGINT,
    p_max_stale_seconds INTEGER,
    p_source_evidence JSONB,
    p_model_id UUID DEFAULT NULL,
    p_project_id UUID DEFAULT NULL,
    p_is_required BOOLEAN DEFAULT TRUE,
    p_is_verified BOOLEAN DEFAULT FALSE,
    p_verified_at TIMESTAMPTZ DEFAULT NULL,
    p_verification_expires_at TIMESTAMPTZ DEFAULT NULL,
    p_metering_supported BOOLEAN DEFAULT NULL,
    p_is_active BOOLEAN DEFAULT TRUE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_provider llm.providers%ROWTYPE;
    v_quota_scope TEXT;
    v_metering_supported BOOLEAN;
    v_rule llm.quota_rules%ROWTYPE;
BEGIN
    SELECT *
    INTO v_provider
    FROM llm.providers
    WHERE provider_id = p_provider_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'UNKNOWN_LLM_PROVIDER: %', p_provider_id;
    END IF;

    IF p_scope_type = 'PROVIDER_ACCOUNT' THEN
        IF p_model_id IS NOT NULL OR p_project_id IS NOT NULL THEN
            RAISE EXCEPTION 'INVALID_SCOPE_PARAMETERS: PROVIDER_ACCOUNT forbids model_id and project_id';
        END IF;
        v_quota_scope := 'ACCOUNT:' || p_provider_id::TEXT;
    ELSIF p_scope_type = 'MODEL' THEN
        IF p_model_id IS NULL OR p_project_id IS NOT NULL THEN
            RAISE EXCEPTION 'INVALID_SCOPE_PARAMETERS: MODEL requires model_id only';
        END IF;
        IF NOT EXISTS (
            SELECT 1
            FROM llm.models m
            WHERE m.provider_id = p_provider_id
              AND m.model_id = p_model_id
        ) THEN
            RAISE EXCEPTION 'UNKNOWN_PROVIDER_MODEL: % / %', p_provider_id, p_model_id;
        END IF;
        v_quota_scope := 'MODEL:' || p_model_id::TEXT;
    ELSIF p_scope_type = 'PROJECT' THEN
        IF p_project_id IS NULL OR p_model_id IS NOT NULL THEN
            RAISE EXCEPTION 'INVALID_SCOPE_PARAMETERS: PROJECT requires project_id only';
        END IF;
        v_quota_scope := 'PROJECT:' || p_project_id::TEXT;
    ELSE
        RAISE EXCEPTION 'INVALID_QUOTA_SCOPE_TYPE: %', p_scope_type;
    END IF;

    IF p_metering_supported IS NULL THEN
        v_metering_supported := p_unit IN (
            'REQUESTS',
            'INPUT_TOKENS',
            'OUTPUT_TOKENS',
            'TOTAL_TOKENS'
        );
    ELSE
        v_metering_supported := p_metering_supported;
    END IF;

    INSERT INTO llm.quota_rules (
        provider_id,
        scope_type,
        model_id,
        quota_scope,
        dimension,
        unit,
        metering_supported,
        window_seconds,
        reset_strategy,
        quota_limit,
        max_stale_seconds,
        policy_version,
        source_evidence,
        verified_at,
        verification_expires_at,
        is_required,
        is_verified,
        is_active,
        updated_at
    )
    VALUES (
        p_provider_id,
        p_scope_type,
        p_model_id,
        v_quota_scope,
        p_dimension,
        p_unit,
        v_metering_supported,
        p_window_seconds,
        p_reset_strategy,
        p_quota_limit,
        p_max_stale_seconds,
        v_provider.policy_version,
        COALESCE(p_source_evidence, '{}'::jsonb),
        p_verified_at,
        p_verification_expires_at,
        COALESCE(p_is_required, TRUE),
        COALESCE(p_is_verified, FALSE),
        COALESCE(p_is_active, TRUE),
        now()
    )
    ON CONFLICT (provider_id, quota_scope, dimension)
    DO UPDATE SET
        scope_type = EXCLUDED.scope_type,
        model_id = EXCLUDED.model_id,
        unit = EXCLUDED.unit,
        metering_supported = EXCLUDED.metering_supported,
        window_seconds = EXCLUDED.window_seconds,
        reset_strategy = EXCLUDED.reset_strategy,
        quota_limit = EXCLUDED.quota_limit,
        max_stale_seconds = EXCLUDED.max_stale_seconds,
        policy_version = EXCLUDED.policy_version,
        source_evidence = EXCLUDED.source_evidence,
        verified_at = EXCLUDED.verified_at,
        verification_expires_at = EXCLUDED.verification_expires_at,
        is_required = EXCLUDED.is_required,
        is_verified = EXCLUDED.is_verified,
        is_active = EXCLUDED.is_active,
        updated_at = now()
    RETURNING *
    INTO v_rule;

    RETURN jsonb_build_object(
        'status', 'QUOTA_RULE_REGISTERED',
        'rule_id', v_rule.rule_id,
        'provider_id', v_rule.provider_id,
        'scope_type', v_rule.scope_type,
        'model_id', v_rule.model_id,
        'quota_scope', v_rule.quota_scope,
        'dimension', v_rule.dimension,
        'unit', v_rule.unit,
        'metering_supported', v_rule.metering_supported,
        'window_seconds', v_rule.window_seconds,
        'reset_strategy', v_rule.reset_strategy,
        'quota_limit', v_rule.quota_limit,
        'policy_version', v_rule.policy_version,
        'is_required', v_rule.is_required,
        'is_verified', v_rule.is_verified,
        'is_active', v_rule.is_active
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.record_quota_window_snapshot(
    p_rule_id UUID,
    p_window_start TIMESTAMPTZ,
    p_window_end TIMESTAMPTZ,
    p_quota_limit BIGINT,
    p_observed_usage BIGINT,
    p_status VARCHAR(30),
    p_refreshed_at TIMESTAMPTZ DEFAULT now()
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_rule llm.quota_rules%ROWTYPE;
    v_window llm.quota_windows%ROWTYPE;
BEGIN
    SELECT *
    INTO v_rule
    FROM llm.quota_rules
    WHERE rule_id = p_rule_id
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'UNKNOWN_QUOTA_RULE: %', p_rule_id;
    END IF;

    IF p_window_start IS NULL OR p_window_end IS NULL OR p_window_end <= p_window_start THEN
        RAISE EXCEPTION 'INVALID_QUOTA_WINDOW_RANGE';
    END IF;

    IF EXTRACT(EPOCH FROM (p_window_end - p_window_start)) <> v_rule.window_seconds::NUMERIC THEN
        RAISE EXCEPTION 'QUOTA_WINDOW_DURATION_MISMATCH: expected % seconds', v_rule.window_seconds;
    END IF;

    IF p_observed_usage IS NULL OR p_observed_usage < 0 THEN
        RAISE EXCEPTION 'INVALID_OBSERVED_USAGE';
    END IF;

    IF p_status NOT IN ('UNVERIFIED', 'AVAILABLE', 'EXHAUSTED', 'RESTRICTED') THEN
        RAISE EXCEPTION 'INVALID_QUOTA_WINDOW_STATUS: %', p_status;
    END IF;

    IF p_status = 'AVAILABLE' AND (p_quota_limit IS NULL OR v_rule.quota_limit IS NULL OR p_quota_limit <> v_rule.quota_limit) THEN
        RAISE EXCEPTION 'QUOTA_WINDOW_LIMIT_MISMATCH';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM llm.quota_windows w
        WHERE w.rule_id = v_rule.rule_id
          AND w.window_start < p_window_end
          AND w.window_end > p_window_start
          AND (w.window_start <> p_window_start OR w.window_end <> p_window_end)
    ) THEN
        RAISE EXCEPTION 'OVERLAPPING_QUOTA_WINDOW';
    END IF;

    INSERT INTO llm.quota_windows (
        provider_id,
        quota_scope,
        dimension,
        window_start,
        window_end,
        quota_limit,
        observed_usage,
        reserved_usage,
        status,
        refreshed_at,
        rule_id,
        rule_policy_version
    )
    VALUES (
        v_rule.provider_id,
        v_rule.quota_scope,
        v_rule.dimension,
        p_window_start,
        p_window_end,
        p_quota_limit,
        p_observed_usage,
        0,
        p_status,
        COALESCE(p_refreshed_at, now()),
        v_rule.rule_id,
        v_rule.policy_version
    )
    ON CONFLICT (provider_id, quota_scope, dimension, window_start, window_end)
    DO UPDATE SET
        quota_limit = EXCLUDED.quota_limit,
        observed_usage = GREATEST(llm.quota_windows.observed_usage, EXCLUDED.observed_usage),
        status = EXCLUDED.status,
        refreshed_at = EXCLUDED.refreshed_at,
        rule_id = EXCLUDED.rule_id,
        rule_policy_version = EXCLUDED.rule_policy_version
    RETURNING *
    INTO v_window;

    RETURN jsonb_build_object(
        'status', 'QUOTA_WINDOW_RECORDED',
        'window_id', v_window.window_id,
        'rule_id', v_window.rule_id,
        'provider_id', v_window.provider_id,
        'quota_scope', v_window.quota_scope,
        'dimension', v_window.dimension,
        'window_start', v_window.window_start,
        'window_end', v_window.window_end,
        'quota_limit', v_window.quota_limit,
        'observed_usage', v_window.observed_usage,
        'reserved_usage', v_window.reserved_usage,
        'window_status', v_window.status,
        'rule_policy_version', v_window.rule_policy_version,
        'refreshed_at', v_window.refreshed_at
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.verify_model_quota_readiness(
    p_provider_id VARCHAR(50),
    p_model_id UUID,
    p_project_id UUID DEFAULT NULL,
    p_as_of TIMESTAMPTZ DEFAULT now()
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_provider llm.providers%ROWTYPE;
    v_model llm.models%ROWTYPE;
    v_as_of TIMESTAMPTZ := COALESCE(p_as_of, now());
    v_rule RECORD;
    v_window llm.quota_windows%ROWTYPE;
    v_window_count INTEGER;
    v_required_count INTEGER := 0;
    v_used BIGINT;
    v_ratio NUMERIC;
    v_pct NUMERIC;
    v_band TEXT;
    v_max_ratio NUMERIC := 0;
    v_max_pct NUMERIC := 0;
    v_worst_band TEXT := 'NORMAL';
    v_windows JSONB := '[]'::jsonb;
BEGIN
    SELECT *
    INTO v_provider
    FROM llm.providers
    WHERE provider_id = p_provider_id;

    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'status', 'QUOTA_BLOCKED',
            'reason', 'UNKNOWN_PROVIDER',
            'provider_id', p_provider_id
        );
    END IF;

    SELECT *
    INTO v_model
    FROM llm.models
    WHERE provider_id = p_provider_id
      AND model_id = p_model_id;

    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'status', 'QUOTA_BLOCKED',
            'reason', 'UNKNOWN_MODEL',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF v_provider.provider_type = 'LOCAL' THEN
        RETURN jsonb_build_object(
            'status', 'QUOTA_NOT_REQUIRED',
            'provider_id', v_provider.provider_id,
            'provider_type', v_provider.provider_type,
            'model_id', v_model.model_id,
            'policy_version', v_provider.policy_version
        );
    END IF;

    IF NOT v_provider.is_enabled THEN
        RETURN jsonb_build_object(
            'status', 'QUOTA_BLOCKED',
            'reason', 'PROVIDER_DISABLED',
            'provider_id', v_provider.provider_id,
            'model_id', v_model.model_id
        );
    END IF;

    IF NOT v_provider.privacy_verified OR NOT v_provider.free_eligibility_verified THEN
        RETURN jsonb_build_object(
            'status', 'QUOTA_BLOCKED',
            'reason', 'PROVIDER_NOT_VERIFIED',
            'provider_id', v_provider.provider_id,
            'model_id', v_model.model_id
        );
    END IF;

    FOR v_rule IN
        SELECT *
        FROM llm.quota_rules r
        WHERE r.provider_id = v_provider.provider_id
          AND r.is_active
          AND r.is_required
          AND (
              r.scope_type = 'PROVIDER_ACCOUNT'
              OR (r.scope_type = 'MODEL' AND r.model_id = v_model.model_id)
              OR (
                  r.scope_type = 'PROJECT'
                  AND p_project_id IS NOT NULL
                  AND r.quota_scope = 'PROJECT:' || p_project_id::TEXT
              )
          )
        ORDER BY r.quota_scope ASC, r.dimension ASC, r.rule_id ASC
    LOOP
        v_required_count := v_required_count + 1;

        IF NOT v_rule.is_verified THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'UNVERIFIED_QUOTA_RULE',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'quota_scope', v_rule.quota_scope,
                'dimension', v_rule.dimension
            );
        END IF;

        IF v_rule.policy_version <> v_provider.policy_version THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'STALE_QUOTA_RULE_POLICY',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'rule_policy_version', v_rule.policy_version,
                'provider_policy_version', v_provider.policy_version
            );
        END IF;

        IF v_rule.verification_expires_at IS NULL OR v_rule.verification_expires_at <= v_as_of THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'EXPIRED_QUOTA_RULE_VERIFICATION',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'verification_expires_at', v_rule.verification_expires_at
            );
        END IF;

        IF v_rule.unit = 'UNKNOWN' OR NOT v_rule.metering_supported THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'UNSUPPORTED_QUOTA_UNIT',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'unit', v_rule.unit
            );
        END IF;

        IF v_rule.reset_strategy = 'UNKNOWN' THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'UNKNOWN_RESET_STRATEGY',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        IF v_rule.quota_limit IS NULL OR v_rule.quota_limit <= 0 THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'INVALID_QUOTA_LIMIT',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        SELECT COUNT(*)
        INTO v_window_count
        FROM llm.quota_windows w
        WHERE w.rule_id = v_rule.rule_id
          AND w.window_start <= v_as_of
          AND w.window_end > v_as_of;

        IF v_window_count = 0 THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'MISSING_ACTIVE_QUOTA_WINDOW',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'quota_scope', v_rule.quota_scope,
                'dimension', v_rule.dimension
            );
        END IF;

        IF v_window_count > 1 THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'AMBIGUOUS_QUOTA_WINDOW',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        SELECT *
        INTO v_window
        FROM llm.quota_windows w
        WHERE w.rule_id = v_rule.rule_id
          AND w.window_start <= v_as_of
          AND w.window_end > v_as_of;

        IF v_window.rule_policy_version IS DISTINCT FROM v_provider.policy_version THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'STALE_QUOTA_WINDOW_POLICY',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id
            );
        END IF;

        IF v_window.status <> 'AVAILABLE' THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'QUOTA_WINDOW_NOT_AVAILABLE',
                'window_status', v_window.status,
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id
            );
        END IF;

        IF v_window.quota_limit IS NULL OR v_window.quota_limit <> v_rule.quota_limit THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'QUOTA_WINDOW_LIMIT_MISMATCH',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id
            );
        END IF;

        IF v_window.refreshed_at > v_as_of THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'INVALID_QUOTA_WINDOW_TIMESTAMP',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id
            );
        END IF;

        IF EXTRACT(EPOCH FROM (v_as_of - v_window.refreshed_at)) > v_rule.max_stale_seconds THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'STALE_QUOTA_WINDOW',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id,
                'refreshed_at', v_window.refreshed_at,
                'max_stale_seconds', v_rule.max_stale_seconds
            );
        END IF;

        v_used := v_window.observed_usage + v_window.reserved_usage;

        IF v_used >= v_window.quota_limit THEN
            RETURN jsonb_build_object(
                'status', 'QUOTA_BLOCKED',
                'reason', 'QUOTA_WINDOW_EXHAUSTED',
                'provider_id', v_provider.provider_id,
                'model_id', v_model.model_id,
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id,
                'window_end', v_window.window_end
            );
        END IF;

        v_ratio := v_used::NUMERIC / v_window.quota_limit::NUMERIC;
        v_pct := ROUND(v_ratio * 100.0, 2);

        IF v_ratio < 0.50 THEN
            v_band := 'NORMAL';
        ELSIF v_ratio < 0.70 THEN
            v_band := 'OPTIMIZE';
        ELSIF v_ratio < 0.85 THEN
            v_band := 'COMPLEX_ONLY';
        ELSIF v_ratio < 0.95 THEN
            v_band := 'CRITICAL_ONLY';
        ELSE
            v_band := 'SWITCH_OR_DEFER';
        END IF;

        IF v_ratio >= v_max_ratio THEN
            v_max_ratio := v_ratio;
            v_max_pct := v_pct;
            v_worst_band := v_band;
        END IF;

        v_windows := v_windows || jsonb_build_array(
            jsonb_build_object(
                'rule_id', v_rule.rule_id,
                'window_id', v_window.window_id,
                'scope_type', v_rule.scope_type,
                'quota_scope', v_rule.quota_scope,
                'dimension', v_rule.dimension,
                'unit', v_rule.unit,
                'quota_limit', v_window.quota_limit,
                'observed_usage', v_window.observed_usage,
                'reserved_usage', v_window.reserved_usage,
                'remaining', v_window.quota_limit - v_used,
                'window_end', v_window.window_end,
                'utilization_pct', v_pct,
                'policy_band', v_band
            )
        );
    END LOOP;

    IF v_required_count = 0 THEN
        RETURN jsonb_build_object(
            'status', 'QUOTA_BLOCKED',
            'reason', 'NO_VERIFIED_QUOTA_RULES',
            'provider_id', v_provider.provider_id,
            'model_id', v_model.model_id
        );
    END IF;

    RETURN jsonb_build_object(
        'status', 'QUOTA_READY',
        'provider_id', v_provider.provider_id,
        'model_id', v_model.model_id,
        'policy_version', v_provider.policy_version,
        'rule_count', v_required_count,
        'max_utilization_pct', v_max_pct,
        'policy_band', v_worst_band,
        'applicable_windows', v_windows
    );
END;
$$;

REVOKE ALL ON TABLE llm.quota_rules FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.register_quota_rule(
    VARCHAR, VARCHAR, VARCHAR, VARCHAR, INTEGER, VARCHAR, BIGINT, INTEGER,
    JSONB, UUID, UUID, BOOLEAN, BOOLEAN, TIMESTAMPTZ, TIMESTAMPTZ, BOOLEAN, BOOLEAN
) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.record_quota_window_snapshot(
    UUID, TIMESTAMPTZ, TIMESTAMPTZ, BIGINT, BIGINT, VARCHAR, TIMESTAMPTZ
) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.verify_model_quota_readiness(
    VARCHAR, UUID, UUID, TIMESTAMPTZ
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.verify_model_quota_readiness(
    VARCHAR, UUID, UUID, TIMESTAMPTZ
) TO agency_llm_gateway;