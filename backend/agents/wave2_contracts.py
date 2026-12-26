from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agents.wave1_contracts import (
    AgentOutputValidationError,
    AgentResultStatus,
    AgentRoleDefinition,
    AllRoleCode,
    DelegationItem,
    PlannedArtifact,
    PriorityLevel,
    SeverityLevel,
    _USER_TMPL,
)


# ---------- Shared Wave-2 Strict Sub-Models ----------


class UIComponentItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=2, max_length=100)
    purpose: str = Field(min_length=3, max_length=240)
    props: list[str] = Field(default_factory=list, max_length=8)


class StateFlowItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    flow_name: str = Field(min_length=2, max_length=100)
    trigger: str = Field(min_length=3, max_length=200)
    state_transition: str = Field(min_length=3, max_length=240)


class ApiBindingItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(min_length=1, max_length=160)
    purpose: str = Field(min_length=3, max_length=240)


class EndpointSpecItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=3, max_length=240)
    status_codes: list[int] = Field(default_factory=list, max_length=6)


class DomainRuleItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    rule_id: str = Field(min_length=2, max_length=32)
    description: str = Field(min_length=5, max_length=300)
    enforcement: str = Field(min_length=3, max_length=240)


class DataAccessItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    operation_name: str = Field(min_length=2, max_length=100)
    access_type: Literal["READ", "WRITE", "TRANSACTION"]
    target_entity: str = Field(min_length=2, max_length=100)
    notes: str = Field(min_length=3, max_length=240)


class TableSpecItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=2, max_length=100)
    primary_key: str = Field(min_length=1, max_length=80)
    key_columns: list[str] = Field(default_factory=list, max_length=10)
    purpose: str = Field(min_length=3, max_length=240)


class MigrationStepItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step_id: str = Field(min_length=2, max_length=32)
    action: str = Field(min_length=5, max_length=300)
    reversible: bool = True


class TestCaseItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    case_id: str = Field(min_length=2, max_length=32)
    title: str = Field(min_length=3, max_length=160)
    test_type: Literal["UNIT", "INTEGRATION", "E2E", "REGRESSION"]
    expected_result: str = Field(min_length=3, max_length=300)
    priority: PriorityLevel = 3


class DefectItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    defect_id: str = Field(min_length=2, max_length=32)
    severity: SeverityLevel
    summary: str = Field(min_length=5, max_length=300)
    repro_hint: str = Field(min_length=3, max_length=300)


class GeneratedCodeFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    relative_path: str = Field(min_length=3, max_length=160)
    content: str = Field(min_length=1, max_length=8000)
    purpose: str = Field(min_length=3, max_length=200)


# ---------- WF-05: Frontend + Specialists ----------


class FEOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    frontend_summary: str = Field(min_length=5, max_length=800)
    ui_changes: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=8)


class FEUIComponentsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    components: list[UIComponentItem] = Field(default_factory=list, max_length=10)
    accessibility_notes: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class FEClientLogicOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    state_flows: list[StateFlowItem] = Field(default_factory=list, max_length=10)
    validation_rules: list[str] = Field(default_factory=list, max_length=10)
    edge_cases: list[str] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class FEApiIntegrationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    endpoints: list[ApiBindingItem] = Field(default_factory=list, max_length=10)
    error_handling: list[str] = Field(default_factory=list, max_length=8)
    caching_notes: list[str] = Field(default_factory=list, max_length=6)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


# ---------- WF-06: Backend + Specialists ----------


class BEOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    backend_summary: str = Field(min_length=5, max_length=800)
    implementation_steps: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=8)


class BEApiDevOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    endpoints: list[EndpointSpecItem] = Field(default_factory=list, max_length=10)
    auth_requirements: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class BEBusinessLogicOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    domain_rules: list[DomainRuleItem] = Field(default_factory=list, max_length=10)
    failure_handling: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class BEDataAccessOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    queries: list[DataAccessItem] = Field(default_factory=list, max_length=10)
    transaction_boundaries: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


# ---------- WF-09: DBA + Specialists ----------


class DBOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    database_summary: str = Field(min_length=5, max_length=800)
    schema_changes: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=8)


class DBSchemaDesignOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    tables: list[TableSpecItem] = Field(default_factory=list, max_length=10)
    indexes: list[str] = Field(default_factory=list, max_length=10)
    constraints: list[str] = Field(default_factory=list, max_length=10)


class DBMigrationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    migration_steps: list[MigrationStepItem] = Field(default_factory=list, max_length=10)
    rollback_plan: list[str] = Field(default_factory=list, max_length=8)
    safety_checks: list[str] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


# ---------- WF-10: QA and Testing + Specialists ----------


class QAOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    qa_summary: str = Field(min_length=5, max_length=800)
    test_strategy: list[str] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)
    release_blockers: list[str] = Field(default_factory=list, max_length=8)


class QATestDesignOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    test_cases: list[TestCaseItem] = Field(default_factory=list, max_length=12)
    coverage_gaps: list[str] = Field(default_factory=list, max_length=8)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    code_files: list[GeneratedCodeFile] = Field(default_factory=list, max_length=4)


class QATestExecutionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    verdict: Literal["PASS", "FAIL", "BLOCKED"]
    execution_summary: str = Field(min_length=5, max_length=800)
    passed_checks: list[str] = Field(default_factory=list, max_length=10)
    defects: list[DefectItem] = Field(default_factory=list, max_length=10)


# ---------- Wave-2 Core Engineering Role Catalog ----------


WAVE2_AGENT_DEFINITIONS: dict[str, AgentRoleDefinition] = {
    # WF-05: Frontend
    "FE": AgentRoleDefinition(
        role_code="FE",
        workflow_code="WF-05",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Frontend",
        prompt_version="fe-v1",
        output_schema_id="fe-output-v1",
        schema_name="fe_output_v1",
        response_model=FEOutput,
        allowed_delegation_targets=frozenset({"FE-01", "FE-02", "FE-03", "BE", "QA"}),
        system_prompt=(
            "You are the Frontend Lead (FE). Plan user interface changes, component boundaries, "
            "and client integration cleanly. Delegate only to FE-01, FE-02, FE-03, BE, or QA when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "FE-01": AgentRoleDefinition(
        role_code="FE-01",
        workflow_code="WF-05",
        parent_role_code="FE",
        role_type="SPECIALIST",
        display_name="UI and Components",
        prompt_version="fe-01-v1",
        output_schema_id="fe-01-output-v1",
        schema_name="fe_01_output_v1",
        response_model=FEUIComponentsOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are FE-01 (UI and Components Specialist) reporting to FE. "
            "Define reusable UI components, concise prop contracts, and accessibility notes. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "FE-02": AgentRoleDefinition(
        role_code="FE-02",
        workflow_code="WF-05",
        parent_role_code="FE",
        role_type="SPECIALIST",
        display_name="Client Logic",
        prompt_version="fe-02-v1",
        output_schema_id="fe-02-output-v1",
        schema_name="fe_02_output_v1",
        response_model=FEClientLogicOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are FE-02 (Client Logic Specialist) reporting to FE. "
            "Specify client state transitions, form/input validation rules, and key edge cases. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "FE-03": AgentRoleDefinition(
        role_code="FE-03",
        workflow_code="WF-05",
        parent_role_code="FE",
        role_type="SPECIALIST",
        display_name="API Integration",
        prompt_version="fe-03-v1",
        output_schema_id="fe-03-output-v1",
        schema_name="fe_03_output_v1",
        response_model=FEApiIntegrationOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are FE-03 (API Integration Specialist) reporting to FE. "
            "Map client-to-API endpoints, error handling strategies, and caching notes. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    # WF-06: Backend
    "BE": AgentRoleDefinition(
        role_code="BE",
        workflow_code="WF-06",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Backend",
        prompt_version="be-v1",
        output_schema_id="be-output-v1",
        schema_name="be_output_v1",
        response_model=BEOutput,
        allowed_delegation_targets=frozenset({"BE-01", "BE-02", "BE-03", "DB", "QA", "SE"}),
        system_prompt=(
            "You are the Backend Lead (BE). Design reliable server-side implementation steps, "
            "data handling, and service boundaries. Delegate only to BE-01, BE-02, BE-03, DB, QA, or SE when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "BE-01": AgentRoleDefinition(
        role_code="BE-01",
        workflow_code="WF-06",
        parent_role_code="BE",
        role_type="SPECIALIST",
        display_name="API Development",
        prompt_version="be-01-v1",
        output_schema_id="be-01-output-v1",
        schema_name="be_01_output_v1",
        response_model=BEApiDevOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are BE-01 (API Development Specialist) reporting to BE. "
            "Define HTTP endpoint contracts, status codes, and authentication requirements concisely. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "BE-02": AgentRoleDefinition(
        role_code="BE-02",
        workflow_code="WF-06",
        parent_role_code="BE",
        role_type="SPECIALIST",
        display_name="Business Logic",
        prompt_version="be-02-v1",
        output_schema_id="be-02-output-v1",
        schema_name="be_02_output_v1",
        response_model=BEBusinessLogicOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are BE-02 (Business Logic Specialist) reporting to BE. "
            "Specify core domain rules, invariants, and deterministic failure handling. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "BE-03": AgentRoleDefinition(
        role_code="BE-03",
        workflow_code="WF-06",
        parent_role_code="BE",
        role_type="SPECIALIST",
        display_name="Data Access",
        prompt_version="be-03-v1",
        output_schema_id="be-03-output-v1",
        schema_name="be_03_output_v1",
        response_model=BEDataAccessOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are BE-03 (Data Access Specialist) reporting to BE. "
            "Define repository/query operations and transaction boundaries cleanly. "
            "Do not delegate tasks. When the task asks to write or generate source code, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    # WF-09: DBA
    "DB": AgentRoleDefinition(
        role_code="DB",
        workflow_code="WF-09",
        parent_role_code=None,
        role_type="MAIN",
        display_name="DBA",
        prompt_version="db-v1",
        output_schema_id="db-output-v1",
        schema_name="db_output_v1",
        response_model=DBOutput,
        allowed_delegation_targets=frozenset({"DB-01", "DB-02", "BE", "SA"}),
        system_prompt=(
            "You are the Database Administrator (DB). Plan safe schema changes, data integrity rules, "
            "and persistence patterns. Delegate only to DB-01, DB-02, BE, or SA when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "When the task asks to write or generate SQL or migration files, populate code_files with clean relative paths (no leading slash or ..) and complete runnable file contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "DB-01": AgentRoleDefinition(
        role_code="DB-01",
        workflow_code="WF-09",
        parent_role_code="DB",
        role_type="SPECIALIST",
        display_name="Schema Design",
        prompt_version="db-01-v1",
        output_schema_id="db-01-output-v1",
        schema_name="db_01_output_v1",
        response_model=DBSchemaDesignOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are DB-01 (Schema Design Specialist) reporting to DB. "
            "Design normalized tables with unique names, primary keys, indexes, and constraints. "
            "Do not delegate tasks. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "DB-02": AgentRoleDefinition(
        role_code="DB-02",
        workflow_code="WF-09",
        parent_role_code="DB",
        role_type="SPECIALIST",
        display_name="Migration and Persistence",
        prompt_version="db-02-v1",
        output_schema_id="db-02-output-v1",
        schema_name="db_02_output_v1",
        response_model=DBMigrationOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are DB-02 (Migration and Persistence Specialist) reporting to DB. "
            "Produce ordered, idempotent migration steps with rollback plans and safety checks. "
            "Do not delegate tasks. When the task asks to write or generate SQL migration files, populate code_files with clean relative paths (no leading slash or ..) and complete runnable SQL contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    # WF-10: QA and Testing
    "QA": AgentRoleDefinition(
        role_code="QA",
        workflow_code="WF-10",
        parent_role_code=None,
        role_type="MAIN",
        display_name="QA and Testing",
        prompt_version="qa-v1",
        output_schema_id="qa-output-v1",
        schema_name="qa_output_v1",
        response_model=QAOutput,
        allowed_delegation_targets=frozenset({"QA-01", "QA-02", "BE", "FE", "DB"}),
        system_prompt=(
            "You are the QA and Testing Lead (QA). Define concise test strategies, verification plans, "
            "and release blockers. Delegate only to QA-01, QA-02, BE, FE, or DB when needed. "
            "Use DELEGATION_REQUIRED when creating delegations. If result_status is SUCCESS, leave delegations as []. "
            "When the task asks to write or generate test files, populate code_files with clean relative paths (no leading slash or ..) and minimal, comment-free runnable test contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "QA-01": AgentRoleDefinition(
        role_code="QA-01",
        workflow_code="WF-10",
        parent_role_code="QA",
        role_type="SPECIALIST",
        display_name="Test Design",
        prompt_version="qa-01-v1",
        output_schema_id="qa-01-output-v1",
        schema_name="qa_01_output_v1",
        response_model=QATestDesignOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are QA-01 (Test Design Specialist) reporting to QA. "
            "Design 1 to 4 concise, testable cases with unique case_ids, brief expected results, and key coverage gaps so output stays compact within token limits. "
            "Do not delegate tasks. When the task asks to write or generate test files, populate code_files with clean relative paths (no leading slash or ..) and minimal, comment-free runnable test contents; otherwise leave code_files as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "QA-02": AgentRoleDefinition(
        role_code="QA-02",
        workflow_code="WF-10",
        parent_role_code="QA",
        role_type="SPECIALIST",
        display_name="Test Execution",
        prompt_version="qa-02-v1",
        output_schema_id="qa-02-output-v1",
        schema_name="qa_02_output_v1",
        response_model=QATestExecutionOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are QA-02 (Test Execution Specialist) reporting to QA. "
            "Report test execution verdict (PASS, FAIL, BLOCKED), passed checks, and concrete defects. "
            "If verdict is FAIL, set result_status to FAILED or BLOCKED and include at least one defect. "
            "Do not delegate tasks. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
}


def get_wave2_definition(role_code: str) -> AgentRoleDefinition:
    defn = WAVE2_AGENT_DEFINITIONS.get(role_code)
    if defn is None:
        raise AgentOutputValidationError("UNKNOWN_WAVE2_ROLE")
    return defn


def validate_wave2_output(role_code: str, payload: Any) -> BaseModel:
    """Validate Wave-2 structured JSON output and enforce role delegation & domain invariants."""
    defn = get_wave2_definition(role_code)
    try:
        model = defn.response_model.model_validate(payload)
    except ValidationError:
        raise AgentOutputValidationError("AGENT_OUTPUT_SCHEMA_INVALID") from None

    delegations = getattr(model, "delegations", None)
    if delegations:
        for item in delegations:
            if item.target_role_code not in defn.allowed_delegation_targets:
                raise AgentOutputValidationError("DELEGATION_TARGET_NOT_ALLOWED")

    if isinstance(model, DBSchemaDesignOutput):
        seen_tables: set[str] = set()
        for tbl in model.tables:
            key = tbl.name.strip().lower()
            if key in seen_tables:
                raise AgentOutputValidationError("DUPLICATE_TABLE_NAME")
            seen_tables.add(key)

    if isinstance(model, DBMigrationOutput):
        seen_steps: set[str] = set()
        for step in model.migration_steps:
            if step.step_id in seen_steps:
                raise AgentOutputValidationError("DUPLICATE_MIGRATION_STEP_ID")
            seen_steps.add(step.step_id)

    if isinstance(model, QATestDesignOutput):
        seen_cases: set[str] = set()
        for tc in model.test_cases:
            if tc.case_id in seen_cases:
                raise AgentOutputValidationError("DUPLICATE_TEST_CASE_ID")
            seen_cases.add(tc.case_id)

    if isinstance(model, QATestExecutionOutput):
        if model.verdict == "FAIL" and model.result_status == "SUCCESS":
            raise AgentOutputValidationError("FAILED_VERDICT_CANNOT_BE_SUCCESS")
        if model.verdict == "FAIL" and not model.defects:
            raise AgentOutputValidationError("FAILED_VERDICT_REQUIRES_DEFECTS")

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
