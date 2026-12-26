from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agents.wave1_contracts import (
    AgentOutputValidationError,
    AgentResultStatus,
    AgentRoleDefinition,
    DelegationItem,
    PlannedArtifact,
)


_USER_TMPL = (
    "Execute the following security or root-cause analysis task and return only valid JSON matching the schema.\n\n"
    "Task Instruction:\n{{INSTRUCTION}}"
)


class SecurityFindingItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    finding_id: str = Field(min_length=2, max_length=40)
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    category: str = Field(min_length=2, max_length=80)
    location: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=5, max_length=300)
    remediation: str = Field(min_length=5, max_length=300)


class SecretScanMatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    match_id: str = Field(min_length=2, max_length=40)
    file_path: str = Field(min_length=2, max_length=160)
    pattern_type: str = Field(min_length=2, max_length=80)
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    redacted_excerpt: str = Field(min_length=3, max_length=160)
    remediation: str = Field(min_length=5, max_length=240)


class RootCauseItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    cause_id: str = Field(min_length=2, max_length=40)
    component: str = Field(min_length=2, max_length=100)
    mechanism: str = Field(min_length=5, max_length=300)
    evidence: str = Field(min_length=3, max_length=240)
    preventive_action: str = Field(min_length=5, max_length=240)


class TimelineEventItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step_order: int = Field(ge=1, le=50)
    component: str = Field(min_length=2, max_length=80)
    event: str = Field(min_length=3, max_length=240)


class SEOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    security_summary: str = Field(min_length=5, max_length=800)
    risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    security_controls: list[str] = Field(default_factory=list, max_length=10)
    findings: list[SecurityFindingItem] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)


class SECodeSecretScanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    scan_verdict: Literal["CLEAN", "FINDINGS_DETECTED", "BLOCKED"]
    scanned_scopes: list[str] = Field(default_factory=list, max_length=10)
    matches: list[SecretScanMatchItem] = Field(default_factory=list, max_length=12)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)


class SESecurityReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    verdict: Literal["APPROVED", "CHANGES_REQUIRED", "BLOCKED"]
    review_summary: str = Field(min_length=5, max_length=800)
    findings: list[SecurityFindingItem] = Field(default_factory=list, max_length=12)
    hardening_recommendations: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)


class RCOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    rca_summary: str = Field(min_length=5, max_length=800)
    incident_severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    root_causes: list[RootCauseItem] = Field(default_factory=list, max_length=8)
    corrective_actions: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)


class RCFailureInvestigationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    timeline: list[TimelineEventItem] = Field(default_factory=list, max_length=12)
    root_causes: list[RootCauseItem] = Field(default_factory=list, max_length=8)
    reproduction_steps: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)


class RCSecurityFindingsReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    verdict: Literal["CONTAINED", "REMEDIATION_REQUIRED", "ESCALATE"]
    reviewed_findings: list[SecurityFindingItem] = Field(default_factory=list, max_length=12)
    root_causes: list[RootCauseItem] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)


SECURITY_RCA_AGENT_DEFINITIONS: dict[str, AgentRoleDefinition] = {
    "SE": AgentRoleDefinition(
        role_code="SE",
        workflow_code="WF-11",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Security",
        prompt_version="se-v1",
        output_schema_id="se-output-v1",
        schema_name="se_output_v1",
        response_model=SEOutput,
        allowed_delegation_targets=frozenset({"SE-01", "SE-02", "BE", "FE", "MA", "DO", "DB", "RC"}),
        system_prompt=(
            "You are the Security Lead (SE). Assess threat surfaces, access boundaries, and security controls "
            "without exposing secrets. Delegate only to SE-01, SE-02, BE, FE, MA, DO, DB, or RC when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "SE-01": AgentRoleDefinition(
        role_code="SE-01",
        workflow_code="WF-11",
        parent_role_code="SE",
        role_type="SPECIALIST",
        display_name="Code and Secret Scanning",
        prompt_version="se-01-v1",
        output_schema_id="se-01-output-v1",
        schema_name="se_01_output_v1",
        response_model=SECodeSecretScanOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are SE-01 (Code and Secret Scanning Specialist) reporting to SE. "
            "Detect hardcoded secrets, unsafe patterns, and credential leaks, always redacting sensitive values. "
            "If scan_verdict is CLEAN, leave matches as []. If scan_verdict is FINDINGS_DETECTED, include at least one match. "
            "Do not delegate tasks. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "SE-02": AgentRoleDefinition(
        role_code="SE-02",
        workflow_code="WF-11",
        parent_role_code="SE",
        role_type="SPECIALIST",
        display_name="Security Review",
        prompt_version="se-02-v1",
        output_schema_id="se-02-output-v1",
        schema_name="se_02_output_v1",
        response_model=SESecurityReviewOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are SE-02 (Security Review Specialist) reporting to SE. "
            "Evaluate architecture, authorization, input validation, and hardening gaps with verdict APPROVED, CHANGES_REQUIRED, or BLOCKED. "
            "If verdict is APPROVED, set result_status to SUCCESS. If verdict is CHANGES_REQUIRED, include at least one finding. If verdict is BLOCKED, set result_status to BLOCKED or FAILED. "
            "Do not delegate tasks. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "RC": AgentRoleDefinition(
        role_code="RC",
        workflow_code="WF-12",
        parent_role_code=None,
        role_type="MAIN",
        display_name="RCA",
        prompt_version="rc-v1",
        output_schema_id="rc-output-v1",
        schema_name="rc_output_v1",
        response_model=RCOutput,
        allowed_delegation_targets=frozenset({"RC-01", "RC-02", "BE", "FE", "DB", "DO", "QA", "SE"}),
        system_prompt=(
            "You are the Root Cause Analysis Lead (RC). Synthesize incident causes, evidence, and durable preventive actions. "
            "Delegate only to RC-01, RC-02, BE, FE, DB, DO, QA, or SE when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "RC-01": AgentRoleDefinition(
        role_code="RC-01",
        workflow_code="WF-12",
        parent_role_code="RC",
        role_type="SPECIALIST",
        display_name="Failure Investigation",
        prompt_version="rc-01-v1",
        output_schema_id="rc-01-output-v1",
        schema_name="rc_01_output_v1",
        response_model=RCFailureInvestigationOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are RC-01 (Failure Investigation Specialist) reporting to RC. "
            "Reconstruct ordered failure timelines with unique step_order values, isolate root causes with evidence, and list reproduction steps. "
            "Do not delegate tasks. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "RC-02": AgentRoleDefinition(
        role_code="RC-02",
        workflow_code="WF-12",
        parent_role_code="RC",
        role_type="SPECIALIST",
        display_name="Security Findings Review",
        prompt_version="rc-02-v1",
        output_schema_id="rc-02-output-v1",
        schema_name="rc_02_output_v1",
        response_model=RCSecurityFindingsReviewOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are RC-02 (Security Findings Review Specialist) reporting to RC. "
            "Trace security findings to systemic root causes with verdict CONTAINED, REMEDIATION_REQUIRED, or ESCALATE. "
            "If verdict is ESCALATE, set result_status to BLOCKED or FAILED. "
            "Do not delegate tasks. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
}


def get_security_rca_definition(role_code: str) -> AgentRoleDefinition:
    defn = SECURITY_RCA_AGENT_DEFINITIONS.get(role_code)
    if defn is None:
        raise AgentOutputValidationError("UNKNOWN_SECURITY_RCA_ROLE")
    return defn


def validate_security_rca_output(role_code: str, payload: Any) -> BaseModel:
    defn = get_security_rca_definition(role_code)
    try:
        model = defn.response_model.model_validate(payload)
    except ValidationError:
        raise AgentOutputValidationError("AGENT_OUTPUT_SCHEMA_INVALID") from None

    delegations = getattr(model, "delegations", None)
    if delegations:
        for item in delegations:
            if item.target_role_code not in defn.allowed_delegation_targets:
                raise AgentOutputValidationError("DELEGATION_TARGET_NOT_ALLOWED")

    findings = getattr(model, "findings", None) or getattr(model, "reviewed_findings", None)
    if findings:
        seen_fids: set[str] = set()
        for f in findings:
            if f.finding_id in seen_fids:
                raise AgentOutputValidationError("DUPLICATE_SECURITY_FINDING_ID")
            seen_fids.add(f.finding_id)

    root_causes = getattr(model, "root_causes", None)
    if root_causes:
        seen_cids: set[str] = set()
        for rc in root_causes:
            if rc.cause_id in seen_cids:
                raise AgentOutputValidationError("DUPLICATE_ROOT_CAUSE_ID")
            seen_cids.add(rc.cause_id)

    if isinstance(model, SECodeSecretScanOutput):
        seen_mids: set[str] = set()
        for m in model.matches:
            if m.match_id in seen_mids:
                raise AgentOutputValidationError("DUPLICATE_SCAN_MATCH_ID")
            seen_mids.add(m.match_id)
        if model.scan_verdict == "FINDINGS_DETECTED" and not model.matches:
            raise AgentOutputValidationError("SCAN_FINDINGS_REQUIRED")
        if model.scan_verdict == "CLEAN" and model.matches:
            raise AgentOutputValidationError("CLEAN_SCAN_CANNOT_HAVE_MATCHES")

    if isinstance(model, SESecurityReviewOutput):
        if model.verdict == "CHANGES_REQUIRED" and not model.findings:
            raise AgentOutputValidationError("SECURITY_CHANGES_REQUIRE_FINDINGS")
        if model.verdict == "BLOCKED" and model.result_status == "SUCCESS":
            raise AgentOutputValidationError("BLOCKED_REVIEW_CANNOT_BE_SUCCESS")

    if isinstance(model, RCFailureInvestigationOutput):
        seen_orders: set[int] = set()
        for ev in model.timeline:
            if ev.step_order in seen_orders:
                raise AgentOutputValidationError("DUPLICATE_TIMELINE_STEP_ORDER")
            seen_orders.add(ev.step_order)

    if isinstance(model, RCSecurityFindingsReviewOutput):
        if model.verdict == "ESCALATE" and model.result_status == "SUCCESS":
            raise AgentOutputValidationError("ESCALATED_REVIEW_CANNOT_BE_SUCCESS")

    return model
