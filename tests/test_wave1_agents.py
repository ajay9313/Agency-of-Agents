import pytest

from backend.agents.wave1_contracts import (
    WAVE1_AGENT_DEFINITIONS,
    AgentOutputValidationError,
    validate_wave1_output,
)


EXPECTED_ROLES = {
    "PM": ("WF-01", "MAIN", None),
    "PM-01": ("WF-01", "SPECIALIST", "PM"),
    "PM-02": ("WF-01", "SPECIALIST", "PM"),
    "TL": ("WF-02", "MAIN", None),
    "TL-01": ("WF-02", "SPECIALIST", "TL"),
    "TL-02": ("WF-02", "SPECIALIST", "TL"),
    "SA": ("WF-03", "MAIN", None),
    "SA-01": ("WF-03", "SPECIALIST", "SA"),
    "SA-02": ("WF-03", "SPECIALIST", "SA"),
    "CS": ("WF-04", "MAIN", None),
    "CS-01": ("WF-04", "SPECIALIST", "CS"),
    "CS-02": ("WF-04", "SPECIALIST", "CS"),
}


def test_all_12_wave1_definitions_present_and_hygienic():
    assert set(WAVE1_AGENT_DEFINITIONS.keys()) == set(EXPECTED_ROLES.keys())

    seen_prompt_keys = set()
    for role_code, (wf, rtype, parent) in EXPECTED_ROLES.items():
        d = WAVE1_AGENT_DEFINITIONS[role_code]
        assert d.workflow_code == wf
        assert d.role_type == rtype
        assert d.parent_role_code == parent
        assert "{{INSTRUCTION}}" in d.user_prompt_template
        assert "<|im_start|>" not in d.system_prompt
        assert "<|im_end|>" not in d.system_prompt

        key = (d.prompt_version, d.output_schema_id)
        assert key not in seen_prompt_keys
        seen_prompt_keys.add(key)

        schema = d.response_model.model_json_schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False
        assert "result_status" in schema["properties"]


@pytest.mark.parametrize(
    ("role_code", "payload"),
    [
        (
            "PM",
            {
                "result_status": "DELEGATION_REQUIRED",
                "summary": "Initial project scoping complete; delegating planning and architecture.",
                "scope_items": ["Local expense tracker API"],
                "delegations": [
                    {
                        "target_role_code": "PM-01",
                        "title": "Build Milestone Plan",
                        "instruction": "Create MVP milestone schedule.",
                        "acceptance_criteria": "At least 3 ordered milestones with owners.",
                        "priority": 2,
                    }
                ],
                "planned_artifacts": [
                    {"subdir": "docs", "relative_path": "project-brief.md", "purpose": "Project scope brief"}
                ],
                "risks": ["Scope creep"],
            },
        ),
        (
            "PM-01",
            {
                "result_status": "SUCCESS",
                "plan_summary": "Three-milestone MVP delivery plan.",
                "milestones": [
                    {
                        "milestone_id": "M1",
                        "title": "Requirements & Architecture",
                        "owner_role": "SA",
                        "exit_criteria": "Approved system design doc.",
                    }
                ],
                "risks": ["Unclear auth scope"],
                "recommended_doc_path": "docs/project-plan.md",
            },
        ),
        (
            "PM-02",
            {
                "result_status": "SUCCESS",
                "health": "ON_TRACK",
                "status_summary": "Milestone M1 is progressing on schedule.",
                "completed_items": ["Requirements drafted"],
                "blockers": [],
                "next_actions": ["Review design with SA-02"],
            },
        ),
        (
            "TL",
            {
                "result_status": "DELEGATION_REQUIRED",
                "technical_summary": "Breaking implementation into backend and QA tracks.",
                "delegations": [
                    {
                        "target_role_code": "TL-01",
                        "title": "Decompose Backend Tasks",
                        "instruction": "Split API endpoints into atomic tasks.",
                        "acceptance_criteria": "Each task has acceptance criteria and owner.",
                        "priority": 2,
                    }
                ],
                "quality_gates": ["All pytest suites pass"],
                "blockers": [],
            },
        ),
        (
            "TL-01",
            {
                "result_status": "SUCCESS",
                "breakdown_summary": "Two ordered tasks for API and tests.",
                "tasks": [
                    {
                        "temp_id": "T1",
                        "title": "Implement health endpoint",
                        "assigned_role_code": "BE",
                        "instruction": "Create GET /health route returning status ok.",
                        "acceptance_criteria": "Returns HTTP 200 JSON.",
                        "depends_on_ids": [],
                        "priority": 2,
                    },
                    {
                        "temp_id": "T2",
                        "title": "Add API tests",
                        "assigned_role_code": "QA",
                        "instruction": "Write pytest test for GET /health.",
                        "acceptance_criteria": "Pytest passes cleanly.",
                        "depends_on_ids": ["T1"],
                        "priority": 3,
                    },
                ],
                "notes": ["Keep changes minimal"],
            },
        ),
        (
            "TL-02",
            {
                "result_status": "SUCCESS",
                "summary": "Dependency graph is acyclic with 2 steps.",
                "edges": [{"task_ref": "T2", "depends_on_ref": "T1", "reason": "Tests need endpoint"}],
                "execution_order": ["T1", "T2"],
                "critical_path": ["T1", "T2"],
                "cycle_detected": False,
            },
        ),
        (
            "SA",
            {
                "result_status": "DELEGATION_REQUIRED",
                "architecture_summary": "Modular FastAPI + PostgreSQL architecture.",
                "components": [
                    {
                        "name": "API Layer",
                        "responsibility": "Validate HTTP inputs and route to services.",
                        "interfaces": ["HTTP JSON"],
                        "owner_role": "BE",
                    }
                ],
                "tech_decisions": ["Use PostgreSQL 17 for durable state"],
                "non_functional_constraints": ["Local-first, fail-closed auth"],
                "delegations": [
                    {
                        "target_role_code": "SA-01",
                        "title": "Detail API Contracts",
                        "instruction": "Specify endpoints and schemas.",
                        "acceptance_criteria": "All endpoints and failure modes listed.",
                        "priority": 2,
                    }
                ],
            },
        ),
        (
            "SA-01",
            {
                "result_status": "SUCCESS",
                "design_summary": "Detailed module and data contract specification.",
                "module_specs": [
                    {
                        "name": "LedgerService",
                        "responsibility": "Persist expense entries atomically.",
                        "interfaces": ["create_expense"],
                        "owner_role": "BE",
                    }
                ],
                "api_contracts": ["POST /api/v1/expenses -> 201"],
                "data_entities": ["expenses(id, amount_inr, category, created_at)"],
                "failure_modes": ["DB timeout -> 503"],
            },
        ),
        (
            "SA-02",
            {
                "result_status": "SUCCESS",
                "verdict": "APPROVED",
                "review_summary": "Architecture meets reliability and security constraints.",
                "findings": [
                    {
                        "severity": "LOW",
                        "area": "Indexing",
                        "issue": "Missing created_at index on expenses.",
                        "recommendation": "Add btree index on (project_id, created_at).",
                    }
                ],
            },
        ),
        (
            "CS",
            {
                "result_status": "DELEGATION_REQUIRED",
                "triage_action": "ROUTE_TO_PM",
                "client_summary": "Client request captured; extracting structured requirements.",
                "delegations": [
                    {
                        "target_role_code": "CS-01",
                        "title": "Extract Requirements",
                        "instruction": "Structure the client brief into requirements.",
                        "acceptance_criteria": "Functional and non-functional items listed.",
                        "priority": 2,
                    }
                ],
                "questions": [],
            },
        ),
        (
            "CS-01",
            {
                "result_status": "SUCCESS",
                "problem_statement": "Client needs a local budget tracker with CSV export.",
                "requirements": [
                    {
                        "req_id": "REQ-01",
                        "category": "FUNCTIONAL",
                        "statement": "Users can record expenses with category and INR amount.",
                        "acceptance_criteria": "Saved expense appears in monthly summary.",
                        "priority": 1,
                    }
                ],
                "out_of_scope": ["Bank OAuth syncing"],
                "assumptions": ["Single local user"],
            },
        ),
        (
            "CS-02",
            {
                "result_status": "CLARIFICATION_REQUIRED",
                "summary": "Need currency and reporting period confirmation.",
                "ambiguities": ["Monthly vs weekly summary cutoff"],
                "questions": [
                    {
                        "question_id": "Q1",
                        "question": "Should budget periods reset on the 1st of each calendar month?",
                        "why_needed": "Determines aggregation query boundaries.",
                        "default_assumption": "Reset on the 1st of each calendar month.",
                    }
                ],
                "blocking": True,
            },
        ),
    ],
)
def test_valid_outputs_pass_all_12_roles(role_code, payload):
    model = validate_wave1_output(role_code, payload)
    assert model.result_status == payload["result_status"]


def test_boundary_and_invariant_rejections():
    # PM cannot delegate directly to BE (must go through TL)
    with pytest.raises(AgentOutputValidationError) as e1:
        validate_wave1_output(
            "PM",
            {
                "result_status": "DELEGATION_REQUIRED",
                "summary": "Bypassing TL directly to BE.",
                "delegations": [
                    {
                        "target_role_code": "BE",
                        "title": "Code directly",
                        "instruction": "Write backend code directly.",
                        "acceptance_criteria": "Works.",
                        "priority": 2,
                    }
                ],
            },
        )
    assert e1.value.code == "DELEGATION_TARGET_NOT_ALLOWED"

    # Extra unknown field rejected by strict schema
    with pytest.raises(AgentOutputValidationError) as e2:
        validate_wave1_output(
            "PM-02",
            {
                "result_status": "SUCCESS",
                "health": "ON_TRACK",
                "status_summary": "All good so far.",
                "unexpected_key": 123,
            },
        )
    assert e2.value.code == "AGENT_OUTPUT_SCHEMA_INVALID"

    # TL-02 self-dependency and cycle+SUCCESS rejected
    with pytest.raises(AgentOutputValidationError) as e3:
        validate_wave1_output(
            "TL-02",
            {
                "result_status": "BLOCKED",
                "summary": "Self loop detected.",
                "edges": [{"task_ref": "T1", "depends_on_ref": "T1", "reason": "invalid"}],
                "cycle_detected": True,
            },
        )
    assert e3.value.code == "SELF_DEPENDENCY_NOT_ALLOWED"

    with pytest.raises(AgentOutputValidationError) as e4:
        validate_wave1_output(
            "TL-02",
            {
                "result_status": "SUCCESS",
                "summary": "Cycle marked success.",
                "edges": [],
                "cycle_detected": True,
            },
        )
    assert e4.value.code == "CYCLE_CANNOT_BE_SUCCESS"

    # TL-01 unknown dependency reference rejected
    with pytest.raises(AgentOutputValidationError) as e5:
        validate_wave1_output(
            "TL-01",
            {
                "result_status": "SUCCESS",
                "breakdown_summary": "Bad dependency reference.",
                "tasks": [
                    {
                        "temp_id": "T1",
                        "title": "Task one",
                        "assigned_role_code": "BE",
                        "instruction": "Do task one.",
                        "acceptance_criteria": "Done.",
                        "depends_on_ids": ["T99"],
                        "priority": 2,
                    }
                ],
            },
        )
    assert e5.value.code == "UNKNOWN_TASK_DEPENDENCY_ID"

    # CS-02 blocking without questions rejected
    with pytest.raises(AgentOutputValidationError) as e6:
        validate_wave1_output(
            "CS-02",
            {
                "result_status": "CLARIFICATION_REQUIRED",
                "summary": "Blocked but forgot questions.",
                "ambiguities": ["Missing spec"],
                "questions": [],
                "blocking": True,
            },
        )
    assert e6.value.code == "BLOCKING_CLARIFICATION_REQUIRES_QUESTIONS"