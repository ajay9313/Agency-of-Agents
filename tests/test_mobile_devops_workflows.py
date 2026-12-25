import json
from pathlib import Path

import pytest

from backend.agents.mobile_devops_contracts import MOBILE_DEVOPS_AGENT_DEFINITIONS
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY


WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"

EXPECTED_FILES = {
    "WF-07": ("mobile-application.json", ["MA", "MA-01", "MA-02"]),
    "WF-08": ("devops.json", ["DO", "DO-01", "DO-02"]),
}


@pytest.mark.parametrize("wf_code", sorted(EXPECTED_FILES.keys()))
def test_mobile_devops_workflow_json_structure_and_hygiene(wf_code: str):
    filename, expected_roles = EXPECTED_FILES[wf_code]
    path = WORKFLOWS_DIR / filename
    assert path.exists(), f"Missing {path}"

    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)

    assert data["name"].startswith(wf_code)
    assert data["active"] is False
    assert len(data["nodes"]) == 25

    node_names = {n["name"] for n in data["nodes"]}
    node_ids = [n["id"] for n in data["nodes"]]
    assert len(node_ids) == len(set(node_ids))

    for src, conn_map in data["connections"].items():
        assert src in node_names
        for branch_list in conn_map.get("main", []):
            for edge in branch_list:
                assert edge["node"] in node_names

    by_name = {n["name"]: n for n in data["nodes"]}
    assert "Expand Artifact Writes" in by_name
    assert by_name["Submit LLM Request"]["parameters"]["url"] == "http://127.0.0.1:8000/internal/v1/llm/requests"
    assert "http://127.0.0.1:8000/internal/v1/llm/requests/" in by_name["Poll LLM Request Status"]["parameters"]["url"]
    assert by_name["Write Artifact via Tool Executor"]["parameters"]["url"] == "http://127.0.0.1:8001/internal/v1/tools/execute"

    assert "Bearer " not in raw
    for node in data["nodes"]:
        assert "credentials" not in node

    prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
    assert '"can_write_code": true' in prep_code
    assert '"output_budget": 1024' in prep_code
    for role_code in expected_roles:
        defn = MOBILE_DEVOPS_AGENT_DEFINITIONS[role_code]
        assert f'"{role_code}"' in prep_code
        assert f'"{defn.prompt_version}"' in prep_code
        assert f'"{defn.output_schema_id}"' in prep_code
        assert (defn.prompt_version, defn.output_schema_id) in PROMPT_REGISTRY


def test_dba_workflow_enables_code_writes_for_db_and_db02_only():
    data = json.loads((WORKFLOWS_DIR / "dba.json").read_text(encoding="utf-8"))
    assert len(data["nodes"]) == 25
    by_name = {n["name"]: n for n in data["nodes"]}
    assert "Expand Artifact Writes" in by_name
    prep_code = by_name["Prepare Agent Execution"]["parameters"]["jsCode"]
    marker = "const ROLE_SPECS = "
    start = prep_code.index(marker) + len(marker)
    end = prep_code.index(";\n\nif (", start)
    role_specs = json.loads(prep_code[start:end])
    assert role_specs["DB"]["can_write_code"] is True
    assert role_specs["DB-01"]["can_write_code"] is False
    assert role_specs["DB-02"]["can_write_code"] is True
