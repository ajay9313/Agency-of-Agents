import pytest

from backend.agents.wave1_contracts import AgentOutputValidationError
from backend.agents.wave2_contracts import (
    WAVE2_AGENT_DEFINITIONS,
    validate_wave2_output,
)
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY


EXPECTED_ROLES = {
    "FE": ("WF-05", "MAIN", None),
    "FE-01": ("WF-05", "SPECIALIST", "FE"),
    "FE-02": ("WF-05", "SPECIALIST", "FE"),
    "FE-03": ("WF-05", "SPECIALIST", "FE"),
    "BE": ("WF-06", "MAIN", None),
    "BE-01": ("WF-06", "SPECIALIST", "BE"),
    "BE-02": ("WF-06", "SPECIALIST", "BE"),
    "BE-03": ("WF-06", "SPECIALIST", "BE"),
    "DB": ("WF-09", "MAIN", None),
    "DB-01": ("WF-09", "SPECIALIST", "DB"),
    "DB-02": ("WF-09", "SPECIALIST", "DB"),
    "QA": ("WF-10", "MAIN", None),
    "QA-01": ("WF-10", "SPECIALIST", "QA"),
    "QA-02": ("WF-10", "SPECIALIST", "QA"),
}


def test_all_14_wave2_definitions_present_and_hygienic():
    assert set(WAVE2_AGENT_DEFINITIONS.keys()) == set(EXPECTED_ROLES.keys())

    seen_prompt_keys = set()
    for role_code, (wf, rtype, parent) in EXPECTED_ROLES.items():
        d = WAVE2_AGENT_DEFINITIONS[role_code]
        assert d.workflow_code == wf
        assert d.role_type == rtype
        assert d.parent_role_code == parent
        assert "{{INSTRUCTION}}" in d.user_prompt_template
        assert "<|im_start|>" not in d.system_prompt
        assert "<|im_end|>" not in d.system_prompt

        key = (d.prompt_version, d.output_schema_id)
        assert key not in seen_prompt_keys
        seen_prompt_keys.add(key)
        assert key in PROMPT_REGISTRY

        schema = d.response_model.model_json_schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False
        assert "result_status" in schema["properties"]


@pytest.mark.parametrize(
    ("role_code", "payload"),
    [
        (
            "FE",
            {
                "result_status": "SUCCESS",
                "frontend_summary": "Defined task list and filter bar UI updates.",
                "ui_changes": ["Add filter bar", "Display empty-state banner"],
                "planned_artifacts": [
                    {"subdir": "docs", "relative_path": "fe-plan.md", "purpose": "Frontend plan"}
                ],
                "delegations": [],
                "risks": ["Mobile viewport overflow"],
            },
        ),
        (
            "FE-01",
            {
                "result_status": "SUCCESS",
                "summary": "Defined reusable todo list components.",
                "components": [{"name": "TaskRow", "purpose": "Renders a single task item", "props": ["task", "onToggle"]}],
                "accessibility_notes": ["Use aria-label on delete buttons"],
                "planned_artifacts": [],
            },
        ),
        (
            "FE-02",
            {
                "result_status": "SUCCESS",
                "summary": "Specified client filter and form validation logic.",
                "state_flows": [{"flow_name": "AddTask", "trigger": "Form submit", "state_transition": "IDLE -> SAVING -> IDLE"}],
                "validation_rules": ["Title must be 1-120 chars"],
                "edge_cases": ["Double-click submit prevention"],
            },
        ),
        (
            "FE-03",
            {
                "result_status": "SUCCESS",
                "summary": "Mapped task CRUD API endpoints.",
                "endpoints": [{"method": "GET", "path": "/api/tasks", "purpose": "Fetch task list"}],
                "error_handling": ["Show retry banner on 503"],
                "caching_notes": ["Invalidate list after POST/DELETE"],
            },
        ),
        (
            "BE",
            {
                "result_status": "DELEGATION_REQUIRED",
                "backend_summary": "Splitting CLI storage and API service layers.",
                "implementation_steps": ["Define JSON repository", "Add input validation"],
                "planned_artifacts": [],
                "delegations": [
                    {
                        "target_role_code": "BE-03",
                        "title": "Build JSON Storage Adapter",
                        "instruction": "Implement atomic JSON read/write helper.",
                        "acceptance_criteria": "Writes are atomic and UTF-8 safe.",
                        "priority": 2,
                    }
                ],
                "risks": ["Concurrent file writes"],
            },
        ),
        (
            "BE-01",
            {
                "result_status": "SUCCESS",
                "summary": "Defined REST endpoint contracts.",
                "endpoints": [{"method": "POST", "path": "/api/tasks", "summary": "Create task", "status_codes": [201, 400]}],
                "auth_requirements": ["Bearer token required"],
                "planned_artifacts": [],
            },
        ),
        (
            "BE-02",
            {
                "result_status": "SUCCESS",
                "summary": "Defined task completion business rules.",
                "domain_rules": [{"rule_id": "BR-01", "description": "Completed tasks cannot be re-completed.", "enforcement": "Raise DomainError"}],
                "failure_handling": ["Return structured 409 conflict"],
                "planned_artifacts": [],
            },
        ),
        (
            "BE-03",
            {
                "result_status": "SUCCESS",
                "summary": "Defined parameterized task repository operations.",
                "queries": [{"operation_name": "insert_task", "access_type": "WRITE", "target_entity": "tasks", "notes": "Uses RETURNING task_id"}],
                "transaction_boundaries": ["Single transaction per state update"],
                "planned_artifacts": [],
            },
        ),
        (
            "DB",
            {
                "result_status": "SUCCESS",
                "database_summary": "Designed normalized PostgreSQL tables for todo storage.",
                "schema_changes": ["Create todo_items table with status check constraint"],
                "planned_artifacts": [],
                "delegations": [],
                "risks": ["Missing index on status column"],
            },
        ),
        (
            "DB-01",
            {
                "result_status": "SUCCESS",
                "summary": "Defined normalized todo schema.",
                "tables": [{"name": "todo_items", "primary_key": "item_id", "key_columns": ["title", "status"], "purpose": "Stores user todos"}],
                "indexes": ["idx_todo_items_status"],
                "constraints": ["CHECK (status IN ('OPEN', 'DONE'))"],
            },
        ),
        (
            "DB-02",
            {
                "result_status": "SUCCESS",
                "summary": "Defined reversible migration sequence.",
                "migration_steps": [{"step_id": "M-01", "action": "CREATE TABLE IF NOT EXISTS todo_items", "reversible": True}],
                "rollback_plan": ["DROP TABLE IF EXISTS todo_items"],
                "safety_checks": ["Verify table exists and constraint passes"],
            },
        ),
        (
            "QA",
            {
                "result_status": "SUCCESS",
                "qa_summary": "Prepared unit and CLI integration verification strategy.",
                "test_strategy": ["Unit tests for storage", "CLI smoke tests with tmp_path"],
                "planned_artifacts": [],
                "delegations": [],
                "release_blockers": [],
            },
        ),
        (
            "QA-01",
            {
                "result_status": "SUCCESS",
                "summary": "Created core CLI todo test matrix.",
                "test_cases": [
                    {"case_id": "TC-01", "title": "Add todo item", "test_type": "UNIT", "expected_result": "Item persisted to JSON", "priority": 1}
                ],
                "coverage_gaps": ["Corrupt JSON recovery"],
                "planned_artifacts": [],
            },
        ),
        (
            "QA-02",
            {
                "result_status": "SUCCESS",
                "verdict": "PASS",
                "execution_summary": "All 12 pytest cases passed cleanly.",
                "passed_checks": ["CRUD operations", "Empty file handling"],
                "defects": [],
            },
        ),
    ],
)
def test_valid_wave2_outputs_pass(role_code: str, payload: dict):
    model = validate_wave2_output(role_code, payload)
    assert model.result_status == payload["result_status"]


def test_wave2_invariants_reject_violations():
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output("UNKNOWN", {})
    assert exc.value.code == "UNKNOWN_WAVE2_ROLE"

    # Unauthorized delegation target
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output(
            "FE",
            {
                "result_status": "DELEGATION_REQUIRED",
                "frontend_summary": "Delegating outside allowed boundary.",
                "delegations": [
                    {
                        "target_role_code": "DB",
                        "title": "Illegal DB delegation",
                        "instruction": "Should be blocked by FE boundary.",
                        "acceptance_criteria": "Rejected.",
                        "priority": 3,
                    }
                ],
            },
        )
    assert exc.value.code == "DELEGATION_TARGET_NOT_ALLOWED"

    # Duplicate table name in DB-01
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output(
            "DB-01",
            {
                "result_status": "SUCCESS",
                "summary": "Duplicate table test.",
                "tables": [
                    {"name": "Todos", "primary_key": "id", "key_columns": [], "purpose": "First"},
                    {"name": "todos", "primary_key": "id", "key_columns": [], "purpose": "Duplicate"},
                ],
            },
        )
    assert exc.value.code == "DUPLICATE_TABLE_NAME"

    # Duplicate step_id in DB-02
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output(
            "DB-02",
            {
                "result_status": "SUCCESS",
                "summary": "Duplicate step test.",
                "migration_steps": [
                    {"step_id": "M-01", "action": "Create table A", "reversible": True},
                    {"step_id": "M-01", "action": "Create table B", "reversible": True},
                ],
            },
        )
    assert exc.value.code == "DUPLICATE_MIGRATION_STEP_ID"

    # Duplicate test case_id in QA-01
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output(
            "QA-01",
            {
                "result_status": "SUCCESS",
                "summary": "Duplicate case test.",
                "test_cases": [
                    {"case_id": "TC-01", "title": "First", "test_type": "UNIT", "expected_result": "Pass"},
                    {"case_id": "TC-01", "title": "Second", "test_type": "UNIT", "expected_result": "Pass"},
                ],
            },
        )
    assert exc.value.code == "DUPLICATE_TEST_CASE_ID"

    # QA-02 FAIL verdict cannot be SUCCESS
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output(
            "QA-02",
            {
                "result_status": "SUCCESS",
                "verdict": "FAIL",
                "execution_summary": "Tests failed.",
                "defects": [{"defect_id": "D-1", "severity": "HIGH", "summary": "Crash on empty input", "repro_hint": "Run with empty JSON"}],
            },
        )
    assert exc.value.code == "FAILED_VERDICT_CANNOT_BE_SUCCESS"

    # QA-02 FAIL verdict requires at least one defect
    with pytest.raises(AgentOutputValidationError) as exc:
        validate_wave2_output(
            "QA-02",
            {
                "result_status": "FAILED",
                "verdict": "FAIL",
                "execution_summary": "Tests failed with no defect listed.",
                "defects": [],
            },
        )
    assert exc.value.code == "FAILED_VERDICT_REQUIRES_DEFECTS"


def test_wave2_fe_be_code_files_validation():
    parsed_be = validate_wave2_output(
        "BE-02",
        {
            "result_status": "SUCCESS",
            "summary": "Implemented todo helper module.",
            "domain_rules": [],
            "failure_handling": [],
            "planned_artifacts": [],
            "code_files": [
                {
                    "relative_path": "todo_core.py",
                    "content": "def add_item(items, title):\n    items.append(title)\n    return items\n",
                    "purpose": "Core todo helper functions",
                }
            ],
        },
    )
    assert len(parsed_be.code_files) == 1
    assert parsed_be.code_files[0].relative_path == "todo_core.py"

    parsed_fe = validate_wave2_output(
        "FE-01",
        {
            "result_status": "SUCCESS",
            "summary": "Created todo widget markup.",
            "components": [],
            "accessibility_notes": [],
            "planned_artifacts": [],
            "code_files": [
                {
                    "relative_path": "frontend/todo_widget.html",
                    "content": "<section id=\"todo-app\"><h1>Todos</h1></section>\n",
                    "purpose": "Lightweight HTML todo widget",
                }
            ],
        },
    )
    assert len(parsed_fe.code_files) == 1

    for bad_path in ("../escape.py", "/abs/path.py", "sub\\win.py", "C:drive.py"):
        with pytest.raises(AgentOutputValidationError, match="INVALID_CODE_FILE_PATH"):
            validate_wave2_output(
                "BE",
                {
                    "result_status": "SUCCESS",
                    "backend_summary": "Attempted unsafe code file path.",
                    "implementation_steps": [],
                    "planned_artifacts": [],
                    "code_files": [
                        {
                            "relative_path": bad_path,
                            "content": "print('nope')\n",
                            "purpose": "Invalid path test",
                        }
                    ],
                    "delegations": [],
                    "risks": [],
                },
            )
