import pytest

from backend.agents.security_rca_contracts import (
    SECURITY_RCA_AGENT_DEFINITIONS,
    validate_security_rca_output,
)
from backend.agents.wave1_contracts import AgentOutputValidationError
from backend.agents.wave2_contracts import validate_wave2_output
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY, render_trusted_prompt


EXPECTED_ROLES = {
    "SE": ("WF-11", "MAIN", None),
    "SE-01": ("WF-11", "SPECIALIST", "SE"),
    "SE-02": ("WF-11", "SPECIALIST", "SE"),
    "RC": ("WF-12", "MAIN", None),
    "RC-01": ("WF-12", "SPECIALIST", "RC"),
    "RC-02": ("WF-12", "SPECIALIST", "RC"),
}


def test_all_6_security_rca_definitions_present_and_registered():
    assert set(SECURITY_RCA_AGENT_DEFINITIONS.keys()) == set(EXPECTED_ROLES.keys())
    for role_code, (wf_code, role_type, parent) in EXPECTED_ROLES.items():
        defn = SECURITY_RCA_AGENT_DEFINITIONS[role_code]
        assert defn.workflow_code == wf_code
        assert defn.role_type == role_type
        assert defn.parent_role_code == parent
        assert (defn.prompt_version, defn.output_schema_id) in PROMPT_REGISTRY

        rendered = render_trusted_prompt(
            role_id=role_code,
            instruction="Audit local API authentication boundaries.",
            prompt_version=defn.prompt_version,
            output_schema_id=defn.output_schema_id,
            task_class="ROUTINE",
            input_budget=defn.default_input_budget,
            output_budget=defn.default_output_budget,
            context_refs=[],
        )
        assert rendered.response_model is defn.response_model


@pytest.mark.parametrize(
    ("role_code", "payload"),
    [
        (
            "SE",
            {
                "result_status": "SUCCESS",
                "security_summary": "Reviewed auth middleware and role tool grants.",
                "risk_level": "LOW",
                "security_controls": ["Least-privilege DB roles", "Bearer token header auth"],
                "findings": [],
                "planned_artifacts": [],
                "delegations": [],
            },
        ),
        (
            "SE-01",
            {
                "result_status": "SUCCESS",
                "summary": "Scanned repository and workflow files for hardcoded secrets.",
                "scan_verdict": "CLEAN",
                "scanned_scopes": ["backend/", "workflows/"],
                "matches": [],
                "planned_artifacts": [],
            },
        ),
        (
            "SE-02",
            {
                "result_status": "SUCCESS",
                "verdict": "APPROVED",
                "review_summary": "Path validation blocks traversal outside allowed subdirs.",
                "findings": [],
                "hardening_recommendations": ["Keep write scopes restricted to docs for audit roles."],
                "planned_artifacts": [],
            },
        ),
        (
            "RC",
            {
                "result_status": "SUCCESS",
                "rca_summary": "Identified queue starvation from an unreleased prior-project lease.",
                "incident_severity": "MEDIUM",
                "root_causes": [
                    {
                        "cause_id": "RC-1",
                        "component": "execution.leases",
                        "mechanism": "Single AGENT-01 slot held by unverified STOPPING lease.",
                        "evidence": "execution.leases row remained open after n8n execution succeeded.",
                        "preventive_action": "Auto-verify and release leases globally across projects.",
                    }
                ],
                "corrective_actions": ["Run global lease reconciliation before dispatching new work."],
                "planned_artifacts": [],
                "delegations": [],
            },
        ),
        (
            "RC-01",
            {
                "result_status": "SUCCESS",
                "summary": "Reconstructed dispatch stall timeline.",
                "timeline": [
                    {"step_order": 1, "component": "WF-00", "event": "Dispatched prior project task"},
                    {"step_order": 2, "component": "execution.slots", "event": "AGENT-01 slot stayed occupied"},
                ],
                "root_causes": [],
                "reproduction_steps": ["Leave a completed lease in STOPPING state and poll queue."],
                "planned_artifacts": [],
            },
        ),
        (
            "RC-02",
            {
                "result_status": "SUCCESS",
                "summary": "Confirmed finding was isolated to local test configuration.",
                "verdict": "CONTAINED",
                "reviewed_findings": [],
                "root_causes": [],
                "planned_artifacts": [],
            },
        ),
    ],
)
def test_valid_security_rca_outputs_pass(role_code: str, payload: dict):
    parsed = validate_security_rca_output(role_code, payload)
    assert parsed.result_status == "SUCCESS"


def test_security_rca_invariants_reject_violations():
    with pytest.raises(AgentOutputValidationError, match="DELEGATION_TARGET_NOT_ALLOWED"):
        validate_security_rca_output(
            "SE",
            {
                "result_status": "DELEGATION_REQUIRED",
                "security_summary": "Need external delegation.",
                "risk_level": "MEDIUM",
                "delegations": [{"target_role_code": "CS", "title": "Sample title value for delegation check", "instruction": "Sample instruction value for delegation check", "acceptance_criteria": "Sample acceptance_criteria value for delegation check"}],
            },
        )

    with pytest.raises(AgentOutputValidationError, match="SCAN_FINDINGS_REQUIRED"):
        validate_security_rca_output(
            "SE-01",
            {
                "result_status": "FAILED",
                "summary": "Found secret leak.",
                "scan_verdict": "FINDINGS_DETECTED",
                "matches": [],
            },
        )

    with pytest.raises(AgentOutputValidationError, match="CLEAN_SCAN_CANNOT_HAVE_MATCHES"):
        validate_security_rca_output(
            "SE-01",
            {
                "result_status": "SUCCESS",
                "summary": "Clean scan.",
                "scan_verdict": "CLEAN",
                "matches": [
                    {
                        "match_id": "M-1",
                        "file_path": "app.py",
                        "pattern_type": "API_KEY",
                        "severity": "HIGH",
                        "redacted_excerpt": "sk-****",
                        "remediation": "Move key to environment variable.",
                    }
                ],
            },
        )

    with pytest.raises(AgentOutputValidationError, match="SECURITY_CHANGES_REQUIRE_FINDINGS"):
        validate_security_rca_output(
            "SE-02",
            {
                "result_status": "FAILED",
                "verdict": "CHANGES_REQUIRED",
                "review_summary": "Changes needed.",
                "findings": [],
            },
        )

    with pytest.raises(AgentOutputValidationError, match="BLOCKED_REVIEW_CANNOT_BE_SUCCESS"):
        validate_security_rca_output(
            "SE-02",
            {
                "result_status": "SUCCESS",
                "verdict": "BLOCKED",
                "review_summary": "Blocked by missing threat model.",
            },
        )

    with pytest.raises(AgentOutputValidationError, match="DUPLICATE_TIMELINE_STEP_ORDER"):
        validate_security_rca_output(
            "RC-01",
            {
                "result_status": "SUCCESS",
                "summary": "Duplicate order.",
                "timeline": [
                    {"step_order": 1, "component": "WF-00", "event": "First event"},
                    {"step_order": 1, "component": "WF-10", "event": "Colliding event"},
                ],
            },
        )

    with pytest.raises(AgentOutputValidationError, match="ESCALATED_REVIEW_CANNOT_BE_SUCCESS"):
        validate_security_rca_output(
            "RC-02",
            {
                "result_status": "SUCCESS",
                "summary": "Critical issue requires escalation.",
                "verdict": "ESCALATE",
            },
        )


def test_qa_and_qa01_support_test_code_files():
    qa = validate_wave2_output(
        "QA",
        {
            "result_status": "SUCCESS",
            "qa_summary": "Created smoke test harness.",
            "code_files": [{"relative_path": "test_smoke_qa.py", "content": "def test_ok():\n    assert True\n", "purpose": "Smoke test harness for QA lead"}],
        },
    )
    assert len(qa.code_files) == 1

    qa01 = validate_wave2_output(
        "QA-01",
        {
            "result_status": "SUCCESS",
            "summary": "Designed unit tests.",
            "code_files": [{"relative_path": "test_cases_qa01.py", "content": "def test_case():\n    assert 1 + 1 == 2\n", "purpose": "Unit test cases designed by QA-01"}],
        },
    )
    assert len(qa01.code_files) == 1

    with pytest.raises(AgentOutputValidationError, match="INVALID_CODE_FILE_PATH"):
        validate_wave2_output(
            "QA-01",
            {
                "result_status": "SUCCESS",
                "summary": "Bad path.",
                "code_files": [{"relative_path": "../escape.py", "content": "def test_bad():\n    assert True\n", "purpose": "Invalid path traversal check"}],
            },
        )
