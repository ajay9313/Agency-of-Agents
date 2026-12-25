import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.agents.mobile_devops_contracts import MOBILE_DEVOPS_AGENT_DEFINITIONS
from build_wave1_workflows import (
    GATEWAY_SUBMIT_PATH,
    TOOL_EXECUTE_PATH,
    WORKFLOWS_DIR,
    build_workflow,
)


MOBILE_DEVOPS_WORKFLOWS = [
    {
        "workflow_code": "WF-07",
        "name": "WF-07 - Mobile Application",
        "filename": "mobile-application.json",
        "main_role": "MA",
    },
    {
        "workflow_code": "WF-08",
        "name": "WF-08 - DevOps",
        "filename": "devops.json",
        "main_role": "DO",
    },
]


def main() -> int:
    gw_app = (ROOT / "backend" / "llm_gateway" / "app.py").read_text(encoding="utf-8")
    tool_app = (ROOT / "backend" / "tool_executor" / "app.py").read_text(encoding="utf-8")
    assert f'"{GATEWAY_SUBMIT_PATH}"' in gw_app, f"Expected {GATEWAY_SUBMIT_PATH} in llm_gateway/app.py"
    assert f'"{TOOL_EXECUTE_PATH}"' in tool_app, f"Expected {TOOL_EXECUTE_PATH} in tool_executor/app.py"

    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    for wf in MOBILE_DEVOPS_WORKFLOWS:
        doc = build_workflow(
            wf["workflow_code"],
            wf["name"],
            agent_definitions=MOBILE_DEVOPS_AGENT_DEFINITIONS,
            enable_code_writes=True,
        )
        out_path = WORKFLOWS_DIR / wf["filename"]
        out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"GENERATED: workflows/{wf['filename']} ({len(doc['nodes'])} nodes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
