from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agents.wave1_contracts import (
    AgentOutputValidationError,
    AgentResultStatus,
    AgentRoleDefinition,
    DelegationItem,
    PlannedArtifact,
)
from backend.agents.wave2_contracts import GeneratedCodeFile


_USER_TMPL = (
    "Execute the following engineering task and return only valid JSON matching the schema.\n\n"
    "Task Instruction:\n{{INSTRUCTION}}"
)


class BreakpointSpecItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=2, max_length=60)
    min_width_px: int = Field(ge=0, le=7680)
    layout_behavior: str = Field(min_length=3, max_length=240)


class UsabilityCheckItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    check_id: str = Field(min_length=2, max_length=40)
    area: str = Field(min_length=2, max_length=100)
    guideline: str = Field(min_length=3, max_length=240)
    severity: Literal["LOW", "MEDIUM", "HIGH"]


class ConfigEntryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    key: str = Field(min_length=2, max_length=100)
    scope: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=3, max_length=240)
    required: bool = True


class ReleaseStepItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step_id: str = Field(min_length=2, max_length=40)
    action: str = Field(min_length=3, max_length=240)
    verification: str = Field(min_length=3, max_length=240)


class MAOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    mobile_summary: str = Field(min_length=5, max_length=800)
    target_platforms: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=8)


class MAResponsiveLayoutOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    breakpoints: list[BreakpointSpecItem] = Field(default_factory=list, max_length=8)
    layout_rules: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class MAMobileUsabilityOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    usability_checks: list[UsabilityCheckItem] = Field(default_factory=list, max_length=10)
    touch_target_notes: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class DOOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    devops_summary: str = Field(min_length=5, max_length=800)
    environment_changes: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=8)


class DOBuildConfigOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    build_steps: list[str] = Field(default_factory=list, max_length=10)
    config_entries: list[ConfigEntryItem] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class DOLocalReleaseOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    release_steps: list[ReleaseStepItem] = Field(default_factory=list, max_length=10)
    rollback_steps: list[str] = Field(default_factory=list, max_length=8)
    pre_release_checks: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


MOBILE_DEVOPS_AGENT_DEFINITIONS: dict[str, AgentRoleDefinition] = {
    "MA": AgentRoleDefinition(
        role_code="MA",
        workflow_code="WF-07",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Mobile Application",
        prompt_version="ma-v1",
        output_schema_id="ma-output-v1",
        schema_name="ma_output_v1",
        response_model=MAOutput,
        allowed_delegation_targets=frozenset({"MA-01", "MA-02", "FE", "BE", "QA"}),
        system_prompt=(
            "You are the Mobile Application Lead (MA). Plan mobile-first UI architecture, responsive behavior, "
            "and cross-device compatibility cleanly. Delegate only to MA-01, MA-02, FE, BE, or QA when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "When the task asks to write or generate source code, populate code_files with clean relative paths "
            "(no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. "
            "Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "MA-01": AgentRoleDefinition(
        role_code="MA-01",
        workflow_code="WF-07",
        parent_role_code="MA",
        role_type="SPECIALIST",
        display_name="Responsive Layout",
        prompt_version="ma-01-v1",
        output_schema_id="ma-01-output-v1",
        schema_name="ma_01_output_v1",
        response_model=MAResponsiveLayoutOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are MA-01 (Responsive Layout Specialist) reporting to MA. "
            "Define mobile-first breakpoints, responsive CSS/layout rules, and adaptive components. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files "
            "with clean relative paths (no leading slash or ..) and complete runnable file contents; "
            "otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "MA-02": AgentRoleDefinition(
        role_code="MA-02",
        workflow_code="WF-07",
        parent_role_code="MA",
        role_type="SPECIALIST",
        display_name="Mobile Usability",
        prompt_version="ma-02-v1",
        output_schema_id="ma-02-output-v1",
        schema_name="ma_02_output_v1",
        response_model=MAMobileUsabilityOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are MA-02 (Mobile Usability Specialist) reporting to MA. "
            "Evaluate and improve touch targets, gestures, readability, and mobile ergonomics. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files "
            "with clean relative paths (no leading slash or ..) and complete runnable file contents; "
            "otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "DO": AgentRoleDefinition(
        role_code="DO",
        workflow_code="WF-08",
        parent_role_code=None,
        role_type="MAIN",
        display_name="DevOps",
        prompt_version="do-v1",
        output_schema_id="do-output-v1",
        schema_name="do_output_v1",
        response_model=DOOutput,
        allowed_delegation_targets=frozenset({"DO-01", "DO-02", "BE", "DB", "QA", "SE"}),
        system_prompt=(
            "You are the DevOps Lead (DO). Plan reproducible builds, local environment configuration, "
            "and safe release workflows without exposing secrets. Delegate only to DO-01, DO-02, BE, DB, QA, or SE when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "When the task asks to write or generate configuration or script files, populate code_files with clean relative paths "
            "(no leading slash or ..) and complete file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "DO-01": AgentRoleDefinition(
        role_code="DO-01",
        workflow_code="WF-08",
        parent_role_code="DO",
        role_type="SPECIALIST",
        display_name="Build and Configuration",
        prompt_version="do-01-v1",
        output_schema_id="do-01-output-v1",
        schema_name="do_01_output_v1",
        response_model=DOBuildConfigOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are DO-01 (Build and Configuration Specialist) reporting to DO. "
            "Design reproducible build steps, environment templates, and container or service configs without secrets. "
            "Do not delegate tasks. When the task asks to write or generate configuration or script files, "
            "populate code_files with clean relative paths (no leading slash or ..) and complete file contents; "
            "otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "DO-02": AgentRoleDefinition(
        role_code="DO-02",
        workflow_code="WF-08",
        parent_role_code="DO",
        role_type="SPECIALIST",
        display_name="Local Release",
        prompt_version="do-02-v1",
        output_schema_id="do-02-output-v1",
        schema_name="do_02_output_v1",
        response_model=DOLocalReleaseOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are DO-02 (Local Release Specialist) reporting to DO. "
            "Produce ordered local release steps, verification checks, and rollback procedures. "
            "Do not delegate tasks. When the task asks to write or generate release scripts or manifests, "
            "populate code_files with clean relative paths (no leading slash or ..) and complete file contents; "
            "otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
}


def get_mobile_devops_definition(role_code: str) -> AgentRoleDefinition:
    defn = MOBILE_DEVOPS_AGENT_DEFINITIONS.get(role_code)
    if defn is None:
        raise AgentOutputValidationError("UNKNOWN_MOBILE_DEVOPS_ROLE")
    return defn


def validate_mobile_devops_output(role_code: str, payload: Any) -> BaseModel:
    defn = get_mobile_devops_definition(role_code)
    try:
        model = defn.response_model.model_validate(payload)
    except ValidationError:
        raise AgentOutputValidationError("AGENT_OUTPUT_SCHEMA_INVALID") from None

    delegations = getattr(model, "delegations", None)
    if delegations:
        for item in delegations:
            if item.target_role_code not in defn.allowed_delegation_targets:
                raise AgentOutputValidationError("DELEGATION_TARGET_NOT_ALLOWED")

    if isinstance(model, MAResponsiveLayoutOutput):
        seen_bp: set[str] = set()
        for bp in model.breakpoints:
            key = bp.name.strip().lower()
            if key in seen_bp:
                raise AgentOutputValidationError("DUPLICATE_BREAKPOINT_NAME")
            seen_bp.add(key)

    if isinstance(model, MAMobileUsabilityOutput):
        seen_checks: set[str] = set()
        for chk in model.usability_checks:
            if chk.check_id in seen_checks:
                raise AgentOutputValidationError("DUPLICATE_USABILITY_CHECK_ID")
            seen_checks.add(chk.check_id)

    if isinstance(model, DOBuildConfigOutput):
        seen_keys: set[str] = set()
        for entry in model.config_entries:
            key = entry.key.strip().lower()
            if key in seen_keys:
                raise AgentOutputValidationError("DUPLICATE_CONFIG_KEY")
            seen_keys.add(key)

    if isinstance(model, DOLocalReleaseOutput):
        seen_steps: set[str] = set()
        for step in model.release_steps:
            if step.step_id in seen_steps:
                raise AgentOutputValidationError("DUPLICATE_RELEASE_STEP_ID")
            seen_steps.add(step.step_id)

    code_files = getattr(model, "code_files", None)
    if code_files:
        for cf in code_files:
            rp = cf.relative_path.strip()
            if (
                not rp
                or rp.startswith(("/", "\\"))
                or "\\" in rp
                or ":" in rp
                or ".." in rp.split("/")
            ):
                raise AgentOutputValidationError("INVALID_CODE_FILE_PATH")

    return model
