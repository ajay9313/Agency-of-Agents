import json
from pathlib import Path

import pytest

from backend.agents.mobile_devops_contracts import MOBILE_DEVOPS_AGENT_DEFINITIONS
from backend.agents.security_rca_contracts import SECURITY_RCA_AGENT_DEFINITIONS
from backend.agents.wave1_contracts import WAVE1_AGENT_DEFINITIONS
from backend.agents.wave2_contracts import WAVE2_AGENT_DEFINITIONS
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY


WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"

ALL_14_WORKFLOWS = {
    "WF-00": ("central-orchestrator.json", []),
    "WF-01": ("project-manager.json", ["PM", "PM-01", "PM-02"]),
    "WF-02": ("team-lead.json", ["TL", "TL-01", "TL-02"]),
    "WF-03": ("software-architect.json", ["SA", "SA-01", "SA-02"]),
    "WF-04": ("client-services.json", ["CS", "CS-01", "CS-02"]),
    "WF-05": ("frontend.json", ["FE", "FE-01", "FE-02", "FE-03"]),
    "WF-06": ("backend.json", ["BE", "BE-01", "BE-02", "BE-03"]),
    "WF-07": ("mobile-application.json", ["MA", "MA-01", "MA-02"]),
    "WF-08": ("devops.json", ["DO", "DO-01", "DO-02"]),
    "WF-09": ("dba.json", ["DB", "DB-01", "DB-02"]),
    "WF-10": ("qa-testing.json", ["QA", "QA-01", "QA-02"]),
    "WF-11": ("security.json", ["SE", "SE-01", "SE-02"]),
    "WF-12": ("rca.json", ["RC", "RC-01", "RC-02"]),
    "WF-13": ("central-error-handler.json", []),
}

ALL_AGENT_DEFINITIONS = {
    **WAVE1_AGENT_DEFINITIONS,
    **WAVE2_AGENT_DEFINITIONS,
    **MOBILE_DEVOPS_AGENT_DEFINITIONS,
    **SECURITY_RCA_AGENT_DEFINITIONS,
}


def test_all_38_agent_roles_are_defined_and_in_prompt_registry():
    expected_roles = [r for _, roles in ALL_14_WORKFLOWS.values() for r in roles]
    assert len(expected_roles) == 38
    assert set(ALL_AGENT_DEFINITIONS.keys()) == set(expected_roles)
    for role_code in expected_roles:
        defn = ALL_AGENT_DEFINITIONS[role_code]
        assert (defn.prompt_version, defn.output_schema_id) in PROMPT_REGISTRY


@pytest.mark.parametrize("wf_code", sorted(ALL_14_WORKFLOWS.keys()))
def test_all_14_workflow_files_valid_and_hygienic(wf_code: str):
    filename, expected_roles = ALL_14_WORKFLOWS[wf_code]
    path = WORKFLOWS_DIR / filename
    assert path.exists(), f"Missing workflow file: {path}"

    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)

    assert data["name"].startswith(wf_code)
    assert data["active"] is False
    assert len(data["nodes"]) >= 12

    node_names = {n["name"] for n in data["nodes"]}
    node_ids = [n["id"] for n in data["nodes"]]
    assert len(node_ids) == len(set(node_ids)), f"Duplicate node IDs in {filename}"

    for src, conn_map in data["connections"].items():
        assert src in node_names, f"Unknown source node {src} in {filename}"
        for branch_list in conn_map.get("main", []):
            for edge in branch_list:
                assert edge["node"] in node_names, f"Unknown target node {edge['node']} in {filename}"

    assert "Bearer " not in raw

    if expected_roles:
        for node in data["nodes"]:
            assert "credentials" not in node

        by_name = {n["name"]: n for n in data["nodes"]}
        assert by_name["Submit LLM Request"]["parameters"]["url"] == "http://127.0.0.1:8000/internal/v1/llm/requests"
        assert "http://127.0.0.1:8000/internal/v1/llm/requests/" in by_name["Poll LLM Request Status"]["parameters"]["url"]
        assert by_name["Write Artifact via Tool Executor"]["parameters"]["url"] == "http://127.0.0.1:8001/internal/v1/tools/execute"

        prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
        for role_code in expected_roles:
            defn = ALL_AGENT_DEFINITIONS[role_code]
            assert f'"{role_code}"' in prep_code
            assert f'"{defn.prompt_version}"' in prep_code
            assert f'"{defn.output_schema_id}"' in prep_code


def test_qa_workflow_writes_tests_subdir_for_qa_and_qa01_only():
    data = json.loads((WORKFLOWS_DIR / "qa-testing.json").read_text(encoding="utf-8"))
    assert len(data["nodes"]) == 25
    by_name = {n["name"]: n for n in data["nodes"]}
    assert "Expand Artifact Writes" in by_name

    prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
    marker = "const ROLE_SPECS = "
    start = prep_code.index(marker) + len(marker)
    end = prep_code.index(";\n\nif (", start)
    role_specs = json.loads(prep_code[start:end])
    assert role_specs["QA"]["can_write_code"] is True
    assert role_specs["QA-01"]["can_write_code"] is True
    assert role_specs["QA-02"]["can_write_code"] is False

    map_code = by_name["Validate & Map Agent Output"]["parameters"]["jsCode"]
    assert "subdir: 'tests'" in map_code


@pytest.mark.parametrize("filename", ["security.json", "rca.json"])
def test_security_and_rca_workflows_are_docs_only(filename: str):
    data = json.loads((WORKFLOWS_DIR / filename).read_text(encoding="utf-8"))
    assert len(data["nodes"]) == 24
    by_name = {n["name"]: n for n in data["nodes"]}
    assert "Expand Artifact Writes" not in by_name


def test_wf13_supports_generalized_verification_and_approval_expiry():
    data = json.loads((WORKFLOWS_DIR / "central-error-handler.json").read_text(encoding="utf-8"))
    by_name = {n["name"]: n for n in data["nodes"]}
    assert "Expire Stale Approvals" in by_name
    assert "approvals.expire_stale_approvals()" in by_name["Expire Stale Approvals"]["parameters"]["query"]
    assert "Find Verifiable Execution Attempt" in by_name
    assert "execution.find_verifiable_execution_attempt()" in by_name["Find Verifiable Execution Attempt"]["parameters"]["query"]
    assert "Finalize Verified Execution" in by_name
    assert "execution.finalize_verified_attempt(" in by_name["Finalize Verified Execution"]["parameters"]["query"]
    val_code = by_name["Validate Execution Completion"]["parameters"]["jsCode"]
    for st in ("success", "error", "canceled", "crashed"):
        assert f"'{st}'" in val_code
