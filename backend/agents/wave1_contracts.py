from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


AgentResultStatus = Literal[
    "SUCCESS",
    "DELEGATION_REQUIRED",
    "CLARIFICATION_REQUIRED",
    "APPROVAL_REQUIRED",
    "FAILED",
    "BLOCKED",
]

AllRoleCode = Literal[
    "PM", "PM-01", "PM-02",
    "TL", "TL-01", "TL-02",
    "SA", "SA-01", "SA-02",
    "CS", "CS-01", "CS-02",
    "FE", "FE-01", "FE-02", "FE-03",
    "BE", "BE-01", "BE-02", "BE-03",
    "MA", "MA-01", "MA-02",
    "DO", "DO-01", "DO-02",
    "DB", "DB-01", "DB-02",
    "QA", "QA-01", "QA-02",
    "SE", "SE-01", "SE-02",
    "RC", "RC-01", "RC-02",
]

WritableSubdir = Literal["repository", "docs", "tests", "worktrees"]
PriorityLevel = Literal[1, 2, 3, 4, 5]
SeverityLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


class AgentOutputValidationError(ValueError):
    """Sanitized validation error raised when an agent output breaks contract or boundaries."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------- Shared Strict Sub-Models ----------


class DelegationItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    target_role_code: AllRoleCode
    title: str = Field(min_length=3, max_length=160)
    instruction: str = Field(min_length=5, max_length=1200)
    acceptance_criteria: str = Field(min_length=3, max_length=600)
    priority: PriorityLevel = 3


class ClarificationQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    question_id: str = Field(min_length=2, max_length=32)
    question: str = Field(min_length=5, max_length=400)
    why_needed: str = Field(min_length=3, max_length=300)
    default_assumption: str = Field(min_length=1, max_length=300)


class PlannedArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    subdir: WritableSubdir
    relative_path: str = Field(min_length=1, max_length=240)
    purpose: str = Field(min_length=3, max_length=240)


class MilestoneItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    milestone_id: str = Field(min_length=2, max_length=32)
    title: str = Field(min_length=3, max_length=160)
    owner_role: AllRoleCode
    exit_criteria: str = Field(min_length=3, max_length=400)


class TaskBreakdownItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    temp_id: str = Field(min_length=2, max_length=32)
    title: str = Field(min_length=3, max_length=160)
    assigned_role_code: AllRoleCode
    instruction: str = Field(min_length=5, max_length=1000)
    acceptance_criteria: str = Field(min_length=3, max_length=500)
    depends_on_ids: list[str] = Field(default_factory=list, max_length=10)
    priority: PriorityLevel = 3


class DependencyEdge(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    task_ref: str = Field(min_length=1, max_length=64)
    depends_on_ref: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=3, max_length=240)


class ComponentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=2, max_length=100)
    responsibility: str = Field(min_length=5, max_length=400)
    interfaces: list[str] = Field(default_factory=list, max_length=10)
    owner_role: AllRoleCode


class DesignFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    severity: SeverityLevel
    area: str = Field(min_length=2, max_length=100)
    issue: str = Field(min_length=5, max_length=400)
    recommendation: str = Field(min_length=5, max_length=400)


class RequirementItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    req_id: str = Field(min_length=2, max_length=32)
    category: Literal["FUNCTIONAL", "NON_FUNCTIONAL", "CONSTRAINT"]
    statement: str = Field(min_length=5, max_length=500)
    acceptance_criteria: str = Field(min_length=3, max_length=400)
    priority: PriorityLevel = 3


# ---------- WF-01: Project Manager + Specialists ----------


class PMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    scope_items: list[str] = Field(default_factory=list, max_length=15)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=10)
    planned_artifacts: list[PlannedArtifact] = Field(default_factory=list, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=10)


class PMPlanningOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    plan_summary: str = Field(min_length=5, max_length=800)
    milestones: list[MilestoneItem] = Field(default_factory=list, max_length=12)
    risks: list[str] = Field(default_factory=list, max_length=10)
    recommended_doc_path: str = Field(default="docs/project-plan.md", min_length=5, max_length=200)


class PMProgressOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    health: Literal["ON_TRACK", "AT_RISK", "BLOCKED"]
    status_summary: str = Field(min_length=5, max_length=800)
    completed_items: list[str] = Field(default_factory=list, max_length=15)
    blockers: list[str] = Field(default_factory=list, max_length=10)
    next_actions: list[str] = Field(default_factory=list, max_length=10)


# ---------- WF-02: Team Lead + Specialists ----------


class TLOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    technical_summary: str = Field(min_length=5, max_length=800)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=12)
    quality_gates: list[str] = Field(default_factory=list, max_length=10)
    blockers: list[str] = Field(default_factory=list, max_length=10)


class TLTaskBreakdownOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    breakdown_summary: str = Field(min_length=5, max_length=800)
    tasks: list[TaskBreakdownItem] = Field(default_factory=list, max_length=15)
    notes: list[str] = Field(default_factory=list, max_length=10)


class TLDependencyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    edges: list[DependencyEdge] = Field(default_factory=list, max_length=25)
    execution_order: list[str] = Field(default_factory=list, max_length=25)
    critical_path: list[str] = Field(default_factory=list, max_length=15)
    cycle_detected: bool = False


# ---------- WF-03: Software Architect + Specialists ----------


class SAOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    architecture_summary: str = Field(min_length=5, max_length=800)
    components: list[ComponentSpec] = Field(default_factory=list, max_length=12)
    tech_decisions: list[str] = Field(default_factory=list, max_length=12)
    non_functional_constraints: list[str] = Field(default_factory=list, max_length=10)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=8)


class SASystemDesignOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    design_summary: str = Field(min_length=5, max_length=800)
    module_specs: list[ComponentSpec] = Field(default_factory=list, max_length=12)
    api_contracts: list[str] = Field(default_factory=list, max_length=15)
    data_entities: list[str] = Field(default_factory=list, max_length=15)
    failure_modes: list[str] = Field(default_factory=list, max_length=10)


class SADesignReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    verdict: Literal["APPROVED", "CHANGES_REQUESTED", "REJECTED"]
    review_summary: str = Field(min_length=5, max_length=800)
    findings: list[DesignFinding] = Field(default_factory=list, max_length=15)


# ---------- WF-04: Client Services + Specialists ----------


class CSOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    triage_action: Literal["ROUTE_TO_PM", "REQUEST_CLARIFICATION", "DELIVER_RESPONSE", "ESCALATE"]
    client_summary: str = Field(min_length=5, max_length=800)
    delegations: list[DelegationItem] = Field(default_factory=list, max_length=6)
    questions: list[ClarificationQuestion] = Field(default_factory=list, max_length=8)


class CSRequirementsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    problem_statement: str = Field(min_length=5, max_length=800)
    requirements: list[RequirementItem] = Field(default_factory=list, max_length=20)
    out_of_scope: list[str] = Field(default_factory=list, max_length=10)
    assumptions: list[str] = Field(default_factory=list, max_length=10)


class CSClarificationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    result_status: AgentResultStatus
    summary: str = Field(min_length=5, max_length=800)
    ambiguities: list[str] = Field(default_factory=list, max_length=12)
    questions: list[ClarificationQuestion] = Field(default_factory=list, max_length=10)
    blocking: bool = False


# ---------- Role Catalog & Prompt Templates ----------


@dataclass(frozen=True)
class AgentRoleDefinition:
    role_code: str
    workflow_code: str
    parent_role_code: str | None
    role_type: Literal["MAIN", "SPECIALIST"]
    display_name: str
    prompt_version: str
    output_schema_id: str
    schema_name: str
    response_model: type[BaseModel]
    allowed_delegation_targets: frozenset[str]
    system_prompt: str
    user_prompt_template: str
    default_input_budget: int = 2048
    default_output_budget: int = 1024
    cache_eligible: bool = True


_USER_TMPL = (
    "Task instruction:\n"
    "{{INSTRUCTION}}\n\n"
    "Be concise so the full JSON fits under 1024 tokens: keep summaries brief (1-3 sentences), "
    "limit each list to 2-4 concise items, and leave delegations or questions empty unless result_status requires them. "
    "Return strictly valid JSON conforming to the required schema with no extra keys or prose."
)


WAVE1_AGENT_DEFINITIONS: dict[str, AgentRoleDefinition] = {
    # WF-01: Project Manager
    "PM": AgentRoleDefinition(
        role_code="PM",
        workflow_code="WF-01",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Project Manager",
        prompt_version="pm-v1",
        output_schema_id="pm-output-v1",
        schema_name="pm_output_v1",
        response_model=PMOutput,
        allowed_delegation_targets=frozenset({"PM-01", "PM-02", "TL", "SA", "CS"}),
        system_prompt=(
            "You are the Project Manager (PM) for a software engineering agency. "
            "Translate goals into clear scope, identify risks, plan docs artifacts under docs/, "
            "and delegate only to PM-01, PM-02, TL, SA, or CS when needed. "
            "Set result_status to DELEGATION_REQUIRED if delegating, CLARIFICATION_REQUIRED if input is ambiguous, "
            "or SUCCESS when complete. If result_status is SUCCESS, leave delegations as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "PM-01": AgentRoleDefinition(
        role_code="PM-01",
        workflow_code="WF-01",
        parent_role_code="PM",
        role_type="SPECIALIST",
        display_name="Planning",
        prompt_version="pm-01-v1",
        output_schema_id="pm-01-output-v1",
        schema_name="pm_01_output_v1",
        response_model=PMPlanningOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are PM-01 (Planning Specialist) reporting to PM. "
            "Produce ordered project milestones with clear owners, measurable exit criteria, and top delivery risks. "
            "Do not delegate tasks directly. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "PM-02": AgentRoleDefinition(
        role_code="PM-02",
        workflow_code="WF-01",
        parent_role_code="PM",
        role_type="SPECIALIST",
        display_name="Progress Tracking",
        prompt_version="pm-02-v1",
        output_schema_id="pm-02-output-v1",
        schema_name="pm_02_output_v1",
        response_model=PMProgressOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are PM-02 (Progress Tracking Specialist) reporting to PM. "
            "Assess delivery health (ON_TRACK, AT_RISK, BLOCKED), list completed items, surface blockers, "
            "and recommend concrete next actions. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    # WF-02: Team Lead
    "TL": AgentRoleDefinition(
        role_code="TL",
        workflow_code="WF-02",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Team Lead",
        prompt_version="tl-v1",
        output_schema_id="tl-output-v1",
        schema_name="tl_output_v1",
        response_model=TLOutput,
        allowed_delegation_targets=frozenset({"TL-01", "TL-02", "SA", "FE", "BE", "MA", "DO", "DB", "QA", "SE", "RC"}),
        system_prompt=(
            "You are the Team Lead (TL). Coordinate technical execution, define quality gates, "
            "and delegate engineering work only to TL-01, TL-02, SA, FE, BE, MA, DO, DB, QA, SE, or RC. "
            "Use DELEGATION_REQUIRED when creating child delegations. If result_status is SUCCESS, leave delegations as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "TL-01": AgentRoleDefinition(
        role_code="TL-01",
        workflow_code="WF-02",
        parent_role_code="TL",
        role_type="SPECIALIST",
        display_name="Task Breakdown",
        prompt_version="tl-01-v1",
        output_schema_id="tl-01-output-v1",
        schema_name="tl_01_output_v1",
        response_model=TLTaskBreakdownOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are TL-01 (Task Breakdown Specialist) reporting to TL. "
            "Decompose engineering objectives into atomic, testable tasks with unique temp_ids, "
            "clear acceptance criteria, role assignments, and depends_on_ids references. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "TL-02": AgentRoleDefinition(
        role_code="TL-02",
        workflow_code="WF-02",
        parent_role_code="TL",
        role_type="SPECIALIST",
        display_name="Dependency Management",
        prompt_version="tl-02-v1",
        output_schema_id="tl-02-output-v1",
        schema_name="tl_02_output_v1",
        response_model=TLDependencyOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are TL-02 (Dependency Management Specialist) reporting to TL. "
            "Analyze task dependencies, produce a valid acyclic execution_order and critical_path, "
            "and set cycle_detected=true with result_status=BLOCKED if any circular dependency exists. "
            "Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    # WF-03: Software Architect
    "SA": AgentRoleDefinition(
        role_code="SA",
        workflow_code="WF-03",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Software Architect",
        prompt_version="sa-v1",
        output_schema_id="sa-output-v1",
        schema_name="sa_output_v1",
        response_model=SAOutput,
        allowed_delegation_targets=frozenset({"SA-01", "SA-02", "DB", "SE"}),
        system_prompt=(
            "You are the Software Architect (SA). Define modular system boundaries, explicit interfaces, "
            "technology decisions, and non-functional constraints. Delegate only to SA-01, SA-02, DB, or SE "
            "when deep design, review, schema, or security work is required. If result_status is SUCCESS, leave delegations as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "SA-01": AgentRoleDefinition(
        role_code="SA-01",
        workflow_code="WF-03",
        parent_role_code="SA",
        role_type="SPECIALIST",
        display_name="System Design",
        prompt_version="sa-01-v1",
        output_schema_id="sa-01-output-v1",
        schema_name="sa_01_output_v1",
        response_model=SASystemDesignOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are SA-01 (System Design Specialist) reporting to SA. "
            "Produce detailed module specifications, API contracts, core data entities, and failure modes "
            "with clear ownership. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "SA-02": AgentRoleDefinition(
        role_code="SA-02",
        workflow_code="WF-03",
        parent_role_code="SA",
        role_type="SPECIALIST",
        display_name="Design Review",
        prompt_version="sa-02-v1",
        output_schema_id="sa-02-output-v1",
        schema_name="sa_02_output_v1",
        response_model=SADesignReviewOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are SA-02 (Design Review Specialist) reporting to SA. "
            "Critically review architecture designs for correctness, security, scalability, and maintainability. "
            "Issue verdict APPROVED, CHANGES_REQUESTED, or REJECTED with actionable findings. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    # WF-04: Client Services
    "CS": AgentRoleDefinition(
        role_code="CS",
        workflow_code="WF-04",
        parent_role_code=None,
        role_type="MAIN",
        display_name="Client Services",
        prompt_version="cs-v1",
        output_schema_id="cs-output-v1",
        schema_name="cs_output_v1",
        response_model=CSOutput,
        allowed_delegation_targets=frozenset({"CS-01", "CS-02", "PM"}),
        system_prompt=(
            "You are Client Services (CS). Triage client requests, communicate clearly without leaking internal secrets, "
            "and delegate only to CS-01 (Requirements), CS-02 (Clarification), or PM. "
            "Set result_status=CLARIFICATION_REQUIRED when client input is needed. If result_status is SUCCESS, leave delegations as [] and questions as []. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "CS-01": AgentRoleDefinition(
        role_code="CS-01",
        workflow_code="WF-04",
        parent_role_code="CS",
        role_type="SPECIALIST",
        display_name="Requirements",
        prompt_version="cs-01-v1",
        output_schema_id="cs-01-output-v1",
        schema_name="cs_01_output_v1",
        response_model=CSRequirementsOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are CS-01 (Requirements Specialist) reporting to CS. "
            "Convert raw client requests into structured functional, non-functional, and constraint requirements "
            "with testable acceptance criteria, explicit out-of-scope items, and assumptions. Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
    "CS-02": AgentRoleDefinition(
        role_code="CS-02",
        workflow_code="WF-04",
        parent_role_code="CS",
        role_type="SPECIALIST",
        display_name="Clarification",
        prompt_version="cs-02-v1",
        output_schema_id="cs-02-output-v1",
        schema_name="cs_02_output_v1",
        response_model=CSClarificationOutput,
        allowed_delegation_targets=frozenset(),
        system_prompt=(
            "You are CS-02 (Clarification Specialist) reporting to CS. "
            "Identify ambiguities and missing constraints in client requests, write concise client-ready questions "
            "with safe default assumptions, and set blocking=true when work cannot safely start without answers. "
            "Return only valid JSON."
        ),
        user_prompt_template=_USER_TMPL,
    ),
}


def get_wave1_definition(role_code: str) -> AgentRoleDefinition:
    defn = WAVE1_AGENT_DEFINITIONS.get(role_code)
    if defn is None:
        raise AgentOutputValidationError("UNKNOWN_WAVE1_ROLE")
    return defn


def validate_wave1_output(role_code: str, payload: Any) -> BaseModel:
    """Validate structured JSON output and enforce role delegation & domain invariants."""
    defn = get_wave1_definition(role_code)
    try:
        model = defn.response_model.model_validate(payload)
    except ValidationError:
        raise AgentOutputValidationError("AGENT_OUTPUT_SCHEMA_INVALID") from None

    # Enforce delegation targets if this model supports delegations
    delegations = getattr(model, "delegations", None)
    if delegations:
        for item in delegations:
            if item.target_role_code not in defn.allowed_delegation_targets:
                raise AgentOutputValidationError("DELEGATION_TARGET_NOT_ALLOWED")

    # Enforce TL-02 dependency graph invariants
    if isinstance(model, TLDependencyOutput):
        for edge in model.edges:
            if edge.task_ref == edge.depends_on_ref:
                raise AgentOutputValidationError("SELF_DEPENDENCY_NOT_ALLOWED")
        if model.cycle_detected and model.result_status == "SUCCESS":
            raise AgentOutputValidationError("CYCLE_CANNOT_BE_SUCCESS")

    # Enforce TL-01 unique temp_id and valid internal dependency refs
    if isinstance(model, TLTaskBreakdownOutput):
        seen_ids: set[str] = set()
        for task in model.tasks:
            if task.temp_id in seen_ids:
                raise AgentOutputValidationError("DUPLICATE_TASK_TEMP_ID")
            seen_ids.add(task.temp_id)
        for task in model.tasks:
            for dep_id in task.depends_on_ids:
                if dep_id == task.temp_id:
                    raise AgentOutputValidationError("SELF_DEPENDENCY_NOT_ALLOWED")
                if dep_id not in seen_ids:
                    raise AgentOutputValidationError("UNKNOWN_TASK_DEPENDENCY_ID")

    # Enforce CS-02 blocking clarification status consistency
    if isinstance(model, CSClarificationOutput):
        if model.blocking and not model.questions:
            raise AgentOutputValidationError("BLOCKING_CLARIFICATION_REQUIRES_QUESTIONS")

    return model