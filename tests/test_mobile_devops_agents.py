import pytest

from backend.agents.mobile_devops_contracts import (
    MOBILE_DEVOPS_AGENT_DEFINITIONS,
    get_mobile_devops_definition,
    validate_mobile_devops_output,
)
from backend.agents.wave1_contracts import AgentOutputValidationError
from backend.agents.wave2_contracts import validate_wave2_output
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY, render_trusted_prompt


def test_mobile_devops_roles_registered_in_prompt_registry():
    expected_roles = {"MA", "MA-01", "MA-02", "DO", "DO-01", "DO-02"}
    assert set(MOBILE_DEVOPS_AGENT_DEFINITIONS.keys()) == expected_roles
    for role_code, defn in MOBILE_DEVOPS_AGENT_DEFINITIONS.items():
        key = (defn.prompt_version, defn.output_schema_id)
        assert key in PROMPT_REGISTRY
        rendered = render_trusted_prompt(
            role_id=role_code,
            instruction="Produce a minimal deliverable.",
            prompt_version=defn.prompt_version,
            output_schema_id=defn.output_schema_id,
            task_class="ROUTINE",
            input_budget=2048,
            output_budget=1024,
        )
        assert rendered.role_id == role_code


def test_mobile_lead_valid_delegation_and_code_files():
    out = validate_mobile_devops_output(
        "MA",
        {
            "result_status": "DELEGATION_REQUIRED",
            "mobile_summary": "Delegate responsive breakpoints and touch ergonomics.",
            "target_platforms": ["iOS", "Android"],
            "planned_artifacts": [],
            "code_files": [
                {
                    "relative_path": "mobile/viewport.css",
                    "content": "body { margin: 0; }",
                    "purpose": "Base mobile stylesheet",
                }
            ],
            "delegations": [
                {
                    "target_role_code": "MA-01",
                    "title": "Build responsive breakpoints",
                    "instruction": "Define mobile and tablet breakpoints.",
                    "acceptance_criteria": "Breakpoints cover mobile and tablet widths cleanly.",
                }
            ],
            "risks": [],
        },
    )
    assert len(out.code_files) == 1
    assert out.delegations[0].target_role_code == "MA-01"


def test_mobile_lead_rejects_disallowed_delegation():
    with pytest.raises(AgentOutputValidationError, match="DELEGATION_TARGET_NOT_ALLOWED"):
        validate_mobile_devops_output(
            "MA",
            {
                "result_status": "DELEGATION_REQUIRED",
                "mobile_summary": "Attempt invalid delegation.",
                "delegations": [
                    {
                        "target_role_code": "PM",
                        "title": "Invalid target",
                        "instruction": "Should fail allowlist check.",
                        "acceptance_criteria": "Validation rejects disallowed delegation targets.",
                    }
                ],
            },
        )


def test_ma01_rejects_duplicate_breakpoints():
    with pytest.raises(AgentOutputValidationError, match="DUPLICATE_BREAKPOINT_NAME"):
        validate_mobile_devops_output(
            "MA-01",
            {
                "result_status": "SUCCESS",
                "summary": "Responsive layout rules.",
                "breakpoints": [
                    {"name": "mobile", "min_width_px": 0, "layout_behavior": "Single column"},
                    {"name": "Mobile", "min_width_px": 480, "layout_behavior": "Compact grid"},
                ],
            },
        )


def test_ma02_rejects_duplicate_usability_checks():
    with pytest.raises(AgentOutputValidationError, match="DUPLICATE_USABILITY_CHECK_ID"):
        validate_mobile_devops_output(
            "MA-02",
            {
                "result_status": "SUCCESS",
                "summary": "Mobile ergonomics review.",
                "usability_checks": [
                    {"check_id": "U1", "area": "Buttons", "guideline": "Min 44px touch target", "severity": "HIGH"},
                    {"check_id": "U1", "area": "Inputs", "guideline": "Readable 16px font", "severity": "MEDIUM"},
                ],
            },
        )


def test_devops_lead_and_specialists_valid_and_invariants():
    do_out = validate_mobile_devops_output(
        "DO",
        {
            "result_status": "DELEGATION_REQUIRED",
            "devops_summary": "Prepare local build config and release checklist.",
            "environment_changes": ["Add .env.example"],
            "delegations": [
                {
                    "target_role_code": "DO-01",
                    "title": "Create build config",
                    "instruction": "Generate environment template.",
                    "acceptance_criteria": "Template lists required local environment variables.",
                }
            ],
        },
    )
    assert do_out.delegations[0].target_role_code == "DO-01"

    with pytest.raises(AgentOutputValidationError, match="DUPLICATE_CONFIG_KEY"):
        validate_mobile_devops_output(
            "DO-01",
            {
                "result_status": "SUCCESS",
                "summary": "Config keys.",
                "config_entries": [
                    {"key": "APP_PORT", "scope": "local", "description": "HTTP port", "required": True},
                    {"key": "app_port", "scope": "local", "description": "Duplicate port", "required": True},
                ],
            },
        )

    with pytest.raises(AgentOutputValidationError, match="DUPLICATE_RELEASE_STEP_ID"):
        validate_mobile_devops_output(
            "DO-02",
            {
                "result_status": "SUCCESS",
                "summary": "Release steps.",
                "release_steps": [
                    {"step_id": "R1", "action": "Run pytest", "verification": "Exit code 0"},
                    {"step_id": "R1", "action": "Tag build", "verification": "Git tag present"},
                ],
            },
        )


@pytest.mark.parametrize("bad_path", ["/etc/passwd", "../escape.sh", "a\\b.sh", "C:evil.yml"])
def test_mobile_devops_rejects_invalid_code_paths(bad_path: str):
    with pytest.raises(AgentOutputValidationError, match="INVALID_CODE_FILE_PATH"):
        validate_mobile_devops_output(
            "DO-01",
            {
                "result_status": "SUCCESS",
                "summary": "Bad path test.",
                "code_files": [
                    {"relative_path": bad_path, "content": "PORT=8000", "purpose": "Invalid file"}
                ],
            },
        )


def test_unknown_mobile_devops_role():
    with pytest.raises(AgentOutputValidationError, match="UNKNOWN_MOBILE_DEVOPS_ROLE"):
        get_mobile_devops_definition("XX-99")


def test_dba_db_and_db02_support_sql_code_files():
    db_out = validate_wave2_output(
        "DB",
        {
            "result_status": "SUCCESS",
            "database_summary": "Create todo table SQL.",
            "code_files": [
                {
                    "relative_path": "sql/001_todos.sql",
                    "content": "CREATE TABLE IF NOT EXISTS todos (id SERIAL PRIMARY KEY);",
                    "purpose": "Initial todo table migration",
                }
            ],
        },
    )
    assert len(db_out.code_files) == 1

    db02_out = validate_wave2_output(
        "DB-02",
        {
            "result_status": "SUCCESS",
            "summary": "Idempotent todo migration.",
            "migration_steps": [],
            "rollback_plan": ["DROP TABLE IF EXISTS todos;"],
            "safety_checks": ["Run inside transaction"],
            "code_files": [
                {
                    "relative_path": "migrations/001_create_todos.sql",
                    "content": "BEGIN; CREATE TABLE IF NOT EXISTS todos (id SERIAL PRIMARY KEY); COMMIT;",
                    "purpose": "Todo migration script",
                }
            ],
        },
    )
    assert len(db02_out.code_files) == 1

    with pytest.raises(AgentOutputValidationError, match="INVALID_CODE_FILE_PATH"):
        validate_wave2_output(
            "DB-02",
            {
                "result_status": "SUCCESS",
                "summary": "Bad SQL path.",
                "code_files": [
                    {"relative_path": "../drop.sql", "content": "SELECT 1;", "purpose": "Traversal test"}
                ],
            },
        )
