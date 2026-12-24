import json
from pathlib import Path

import pytest

from backend.agents.wave2_contracts import WAVE2_AGENT_DEFINITIONS
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY


WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"

EXPECTED_WAVE2_FILES = {
    "WF-05": ("frontend.json", ["FE", "FE-01", "FE-02", "FE-03"]),
    "WF-06": ("backend.json", ["BE", "BE-01", "BE-02", "BE-03"]),
    "WF-09": ("dba.json", ["DB", "DB-01", "DB-02"]),
    "WF-10": ("qa-testing.json", ["QA", "QA-01", "QA-02"]),
}


@pytest.mark.parametrize("wf_code", sorted(EXPECTED_WAVE2_FILES.keys()))
def test_wave2_workflow_json_structure_and_sync(wf_code: str):
    filename, expected_roles = EXPECTED_WAVE2_FILES[wf_code]
    path = WORKFLOWS_DIR / filename
    assert path.exists(), f"Missing {path}"

    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)

    assert data["name"].startswith(wf_code)
    assert data["active"] is False

    node_names = {n["name"] for n in data["nodes"]}
    node_ids = [n["id"] for n in data["nodes"]]
    assert len(node_ids) == len(set(node_ids)), "Duplicate node IDs"

    for src, conn_map in data["connections"].items():
        assert src in node_names, f"Unknown source node {src}"
        for branch_list in conn_map.get("main", []):
            for edge in branch_list:
                assert edge["node"] in node_names, f"Unknown target node {edge['node']}"

    by_name = {n["name"]: n for n in data["nodes"]}
    assert by_name["Submit LLM Request"]["parameters"]["url"] == "http://127.0.0.1:8000/internal/v1/llm/requests"
    assert "http://127.0.0.1:8000/internal/v1/llm/requests/" in by_name["Poll LLM Request Status"]["parameters"]["url"]
    assert by_name["Write Artifact via Tool Executor"]["parameters"]["url"] == "http://127.0.0.1:8001/internal/v1/tools/execute"

    assert "Bearer " not in raw
    for node in data["nodes"]:
        assert "credentials" not in node

    prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
    for role_code in expected_roles:
        defn = WAVE2_AGENT_DEFINITIONS[role_code]
        assert f'"{role_code}"' in prep_code
        assert f'"{defn.prompt_version}"' in prep_code
        assert f'"{defn.output_schema_id}"' in prep_code
        assert (defn.prompt_version, defn.output_schema_id) in PROMPT_REGISTRY


@pytest.mark.parametrize("filename", ["frontend.json", "backend.json"])
def test_fe_be_workflows_support_code_writes(filename: str):
    data = json.loads((WORKFLOWS_DIR / filename).read_text(encoding="utf-8"))
    by_name = {n["name"]: n for n in data["nodes"]}
    assert "Expand Artifact Writes" in by_name
    prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
    assert '"can_write_code": true' in prep_code
    assert '"output_budget": 1024' in prep_code
    map_code = by_name["Validate & Map Agent Output"]["parameters"]["jsCode"]
    assert "subdir: 'repository'" in map_code
