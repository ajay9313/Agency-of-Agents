import json
from pathlib import Path

import pytest

from backend.agents.wave1_contracts import WAVE1_AGENT_DEFINITIONS
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY


WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"

EXPECTED_WAVE1_FILES = {
    "WF-01": ("project-manager.json", ["PM", "PM-01", "PM-02"]),
    "WF-02": ("team-lead.json", ["TL", "TL-01", "TL-02"]),
    "WF-03": ("software-architect.json", ["SA", "SA-01", "SA-02"]),
    "WF-04": ("client-services.json", ["CS", "CS-01", "CS-02"]),
}


@pytest.mark.parametrize("wf_code", sorted(EXPECTED_WAVE1_FILES.keys()))
def test_wave1_workflow_json_structure_and_sync(wf_code: str):
    filename, expected_roles = EXPECTED_WAVE1_FILES[wf_code]
    path = WORKFLOWS_DIR / filename
    assert path.exists(), f"Missing {path}"

    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)

    assert data["name"].startswith(wf_code)
    assert data["active"] is False

    node_names = {n["name"] for n in data["nodes"]}
    node_ids = [n["id"] for n in data["nodes"]]
    assert len(node_ids) == len(set(node_ids)), "Duplicate node IDs"

    # Verify all connection sources and targets reference real nodes
    for src, conn_map in data["connections"].items():
        assert src in node_names, f"Unknown source node {src}"
        for branch_list in conn_map.get("main", []):
            for edge in branch_list:
                assert edge["node"] in node_names, f"Unknown target node {edge['node']}"

    by_name = {n["name"]: n for n in data["nodes"]}
    assert by_name["Submit LLM Request"]["parameters"]["url"] == "http://127.0.0.1:8000/internal/v1/llm/requests"
    assert "http://127.0.0.1:8000/internal/v1/llm/requests/" in by_name["Poll LLM Request Status"]["parameters"]["url"]
    assert by_name["Write Artifact via Tool Executor"]["parameters"]["url"] == "http://127.0.0.1:8001/internal/v1/tools/execute"

    # Ensure zero hardcoded credentials or Bearer secrets
    assert "Bearer " not in raw
    for node in data["nodes"]:
        assert "credentials" not in node

    # Verify embedded role specs match Python WAVE1_AGENT_DEFINITIONS and PROMPT_REGISTRY
    prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
    for role_code in expected_roles:
        defn = WAVE1_AGENT_DEFINITIONS[role_code]
        assert f'"{role_code}"' in prep_code
        assert f'"{defn.prompt_version}"' in prep_code
        assert f'"{defn.output_schema_id}"' in prep_code
        assert (defn.prompt_version, defn.output_schema_id) in PROMPT_REGISTRY

    # SA-02 must remain read-only (can_write_docs: false)
    if wf_code == "WF-03":
        assert '"can_write_docs": false' in prep_code