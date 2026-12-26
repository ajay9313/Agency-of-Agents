import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.agents.wave2_contracts import WAVE2_AGENT_DEFINITIONS
from build_wave1_workflows import (
    GATEWAY_SUBMIT_PATH,
    TOOL_EXECUTE_PATH,
    WORKFLOWS_DIR,
    build_workflow,
)


WAVE2_WORKFLOWS = [
    {
        "workflow_code": "WF-05",
        "name": "WF-05 - Frontend",
        "filename": "frontend.json",
        "main_role": "FE",
    },
    {
        "workflow_code": "WF-06",
        "name": "WF-06 - Backend",
        "filename": "backend.json",
        "main_role": "BE",
    },
    {
        "workflow_code": "WF-09",
        "name": "WF-09 - DBA",
        "filename": "dba.json",
        "main_role": "DB",
    },
    {
        "workflow_code": "WF-10",
        "name": "WF-10 - QA and Testing",
        "filename": "qa-testing.json",
        "main_role": "QA",
    },
]


def main() -> int:
    gw_app = (ROOT / "backend" / "llm_gateway" / "app.py").read_text(encoding="utf-8")
    tool_app = (ROOT / "backend" / "tool_executor" / "app.py").read_text(encoding="utf-8")
    assert f'"{GATEWAY_SUBMIT_PATH}"' in gw_app, f"Expected {GATEWAY_SUBMIT_PATH} in llm_gateway/app.py"
    assert f'"{TOOL_EXECUTE_PATH}"' in tool_app, f"Expected {TOOL_EXECUTE_PATH} in tool_executor/app.py"

    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    for wf in WAVE2_WORKFLOWS:
        doc = build_workflow(
            wf["workflow_code"],
            wf["name"],
            agent_definitions=WAVE2_AGENT_DEFINITIONS,
            enable_code_writes=wf["workflow_code"] in ("WF-05", "WF-06", "WF-09", "WF-10"),
            code_write_subdir="tests" if wf["workflow_code"] == "WF-10" else "repository",
        )
        out_path = WORKFLOWS_DIR / wf["filename"]
        out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"GENERATED: workflows/{wf['filename']} ({len(doc['nodes'])} nodes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
