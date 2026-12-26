import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from backend.agents.wave1_contracts import WAVE1_AGENT_DEFINITIONS


ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = ROOT / "workflows"

GATEWAY_SUBMIT_PATH = "/internal/v1/llm/requests"
TOOL_EXECUTE_PATH = "/internal/v1/tools/execute"


WAVE1_WORKFLOWS = [
    {
        "workflow_code": "WF-01",
        "name": "WF-01 - Project Manager",
        "filename": "project-manager.json",
        "main_role": "PM",
    },
    {
        "workflow_code": "WF-02",
        "name": "WF-02 - Team Lead",
        "filename": "team-lead.json",
        "main_role": "TL",
    },
    {
        "workflow_code": "WF-03",
        "name": "WF-03 - Software Architect",
        "filename": "software-architect.json",
        "main_role": "SA",
    },
    {
        "workflow_code": "WF-04",
        "name": "WF-04 - Client Services",
        "filename": "client-services.json",
        "main_role": "CS",
    },
]


def _node_id(workflow_code: str, node_name: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"agency-of-agents/{workflow_code}/{node_name}"))


def _workflow_role_specs(workflow_code: str, agent_definitions=WAVE1_AGENT_DEFINITIONS, enable_code_writes: bool = False) -> dict:
    specs = {}
    for role_code, defn in sorted(agent_definitions.items()):
        if workflow_code != "TEMPLATE" and defn.workflow_code != workflow_code:
            continue
        specs[role_code] = {
            "role_code": defn.role_code,
            "workflow_code": defn.workflow_code,
            "role_type": defn.role_type,
            "parent_role_code": defn.parent_role_code,
            "display_name": defn.display_name,
            "prompt_version": defn.prompt_version,
            "output_schema_id": defn.output_schema_id,
            "task_class": "ROUTINE",
            "input_budget": defn.default_input_budget,
            "output_budget": defn.default_output_budget,
            "allowed_delegation_targets": sorted(defn.allowed_delegation_targets),
            "can_write_docs": role_code != "SA-02",
        }
    if enable_code_writes:
        for rc, spec in specs.items():
            defn = agent_definitions[rc]
            spec["can_write_code"] = "code_files" in getattr(defn.response_model, "model_fields", {})
    return specs


def _validate_assignment_js() -> str:
    return """const items = $input.all();

function check(condition, message) {
  if (!condition) {
    throw new Error("INVALID_TASK_ASSIGNMENT: " + message);
  }
}

check(items.length === 1, "Exactly one assignment is required");

const data = items[0].json;

const requiredFields = [
  "schema_version",
  "message_type",
  "message_id",
  "project_id",
  "task_id",
  "parent_task_id",
  "correlation_id",
  "execution_id",
  "lease_epoch",
  "sender",
  "recipient",
  "attempt",
  "instruction",
  "priority",
  "context_refs",
  "dependencies",
  "idempotency_key"
];

for (const field of requiredFields) {
  check(
    Object.prototype.hasOwnProperty.call(data, field),
    "Missing field: " + field
  );
}

for (const field of Object.keys(data)) {
  check(
    requiredFields.includes(field),
    "Unexpected field: " + field
  );
}

const isUUID = value =>
  typeof value === "string" &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);

check(data.schema_version === "1.0", "Invalid schema version");
check(data.message_type === "TASK_ASSIGNMENT", "Invalid message type");

for (const field of [
  "message_id",
  "project_id",
  "task_id",
  "correlation_id",
  "execution_id"
]) {
  check(isUUID(data[field]), "Invalid UUID: " + field);
}

check(
  data.parent_task_id === null || isUUID(data.parent_task_id),
  "Invalid parent task ID"
);

check(
  data.parent_task_id === null ||
  data.parent_task_id.toLowerCase() !== data.task_id.toLowerCase(),
  "Task cannot be its own parent"
);

check(
  Number.isSafeInteger(data.lease_epoch) && data.lease_epoch >= 1,
  "Invalid lease epoch"
);

check(
  Number.isSafeInteger(data.attempt) && data.attempt >= 1,
  "Invalid execution attempt"
);

check(data.sender === "WF-00", "Invalid sender");

check(
  typeof data.recipient === "string" &&
  data.recipient.trim().length > 0 &&
  data.recipient.length <= 50 &&
  !["WF-00", "WF-13"].includes(data.recipient),
  "Invalid recipient"
);

check(
  typeof data.instruction === "string" &&
  data.instruction.trim().length > 0,
  "Invalid instruction"
);

check(
  Number.isInteger(data.priority) &&
  [25, 50, 75, 100].includes(data.priority),
  "Invalid priority"
);

check(
  Array.isArray(data.context_refs) &&
  data.context_refs.every(value => typeof value === "string"),
  "Invalid context references"
);

check(
  Array.isArray(data.dependencies) &&
  data.dependencies.every(isUUID),
  "Invalid dependencies"
);

const dependencies = data.dependencies.map(value => value.toLowerCase());

check(
  !dependencies.includes(data.task_id.toLowerCase()),
  "Self-dependency prohibited"
);

check(
  new Set(dependencies).size === dependencies.length,
  "Duplicate dependencies"
);

check(
  typeof data.idempotency_key === "string" &&
  data.idempotency_key.length >= 1 &&
  data.idempotency_key.length <= 255,
  "Invalid idempotency key"
);

return [{ json: data }];"""


def _resolve_role_js(workflow_code: str) -> str:
    return f"""const assignment = $input.first().json;
const EXPECTED_WORKFLOW = {json.dumps(workflow_code)};

const groups = [
  ["WF-01", "PM", 2],
  ["WF-02", "TL", 2],
  ["WF-03", "SA", 2],
  ["WF-04", "CS", 2],
  ["WF-05", "FE", 3],
  ["WF-06", "BE", 3],
  ["WF-07", "MA", 2],
  ["WF-08", "DO", 2],
  ["WF-09", "DB", 2],
  ["WF-10", "QA", 2],
  ["WF-11", "SE", 2],
  ["WF-12", "RC", 2]
];

const registry = new Map();

for (const [workflow, mainRole, specialists] of groups) {{
  registry.set(mainRole, {{
    workflow_code: workflow,
    role_code: mainRole,
    role_type: "MAIN",
    parent_role_code: null
  }});

  for (let i = 1; i <= specialists; i++) {{
    const roleCode = mainRole + "-" + String(i).padStart(2, "0");
    registry.set(roleCode, {{
      workflow_code: workflow,
      role_code: roleCode,
      role_type: "SPECIALIST",
      parent_role_code: mainRole
    }});
  }}
}}

const role = registry.get(assignment.recipient);
if (!role) {{
  throw new Error("UNKNOWN_AGENT_ROLE");
}}

if (EXPECTED_WORKFLOW !== "TEMPLATE" && role.workflow_code !== EXPECTED_WORKFLOW) {{
  throw new Error("ROLE_WORKFLOW_MISMATCH: " + role.role_code + " belongs to " + role.workflow_code);
}}

return [{{
  json: {{
    assignment,
    role,
    registry_verified: true,
    execution_allowed: false
  }}
}}];"""


def _prepare_execution_js(workflow_code: str, role_specs: dict) -> str:
    specs_json = json.dumps(role_specs, indent=2)
    return f"""const assignment = $('Receive Task Assignment').first().json;
const authorization = $input.first().json.authorization;
const WORKFLOW_CODE = {json.dumps(workflow_code)};
const ROLE_SPECS = {specs_json};

if (
  $input.all().length !== 1 ||
  $('Receive Task Assignment').all().length !== 1 ||
  !authorization ||
  authorization.status !== 'AUTHORIZED'
) {{
  throw new Error('EXECUTION_NOT_AUTHORIZED');
}}

if (
  authorization.execution_id !== assignment.execution_id ||
  authorization.task_id !== assignment.task_id ||
  String(authorization.lease_epoch) !== String(assignment.lease_epoch) ||
  authorization.role_code !== assignment.recipient
) {{
  throw new Error('AUTHORIZATION_MISMATCH');
}}

const expiry = Date.parse(authorization.expires_at);
if (!Number.isFinite(expiry) || expiry <= Date.now()) {{
  throw new Error('EXECUTION_LEASE_EXPIRED');
}}

const roleSpec = ROLE_SPECS[assignment.recipient];
if (!roleSpec) {{
  throw new Error('UNSUPPORTED_WORKFLOW_ROLE: ' + assignment.recipient);
}}

const isSmokeTest = assignment.instruction === 'AGENCY_ORCHESTRATOR_SMOKE_TEST';

return [{{
  json: {{
    workflow_code: WORKFLOW_CODE,
    role_spec: roleSpec,
    is_smoke_test: isSmokeTest,
    authorization
  }}
}}];"""


def _smoke_result_js(workflow_name: str) -> str:
    return f"""const assignment = $('Receive Task Assignment').first().json;
return [{{
  json: {{
    status: 'SUCCESS',
    result: {{
      summary: {json.dumps(workflow_name)} + ' orchestrator smoke test succeeded for ' + assignment.recipient,
      role_code: assignment.recipient,
      test_only: true,
      llm_called: false,
      tools_called: false
    }},
    artifacts: [],
    errors: []
  }}
}}];"""


def _build_llm_payload_js() -> str:
    return """const assignment = $('Receive Task Assignment').first().json;
const prep = $('Prepare Agent Execution').first().json;
const reqId = $input.first().json.llm_request_id;

const uuidRe = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
if (typeof reqId !== 'string' || !uuidRe.test(reqId)) {
  throw new Error('INVALID_LLM_REQUEST_ID');
}

const idempotencyKey = `llm:${assignment.execution_id}:${assignment.lease_epoch}:${assignment.attempt}:${assignment.recipient}`;

const llmRequest = {
  schema_version: '1.0',
  request_id: reqId,
  project_id: assignment.project_id,
  task_id: assignment.task_id,
  execution_id: assignment.execution_id,
  lease_epoch: assignment.lease_epoch,
  role_id: assignment.recipient,
  attempt: assignment.attempt,
  correlation_id: assignment.correlation_id,
  idempotency_key: idempotencyKey,
  prompt_version: prep.role_spec.prompt_version,
  context_refs: [],
  output_schema_id: prep.role_spec.output_schema_id,
  task_class: prep.role_spec.task_class,
  input_budget: prep.role_spec.input_budget,
  output_budget: prep.role_spec.output_budget
};

return [{
  json: {
    llm_request_id: reqId,
    llm_request: llmRequest
  }
}];"""


def _evaluate_poll_js() -> str:
    return """const resp = $input.first().json || {};
const statusCode = Number(resp.statusCode || 0);
const body = resp.body && typeof resp.body === 'object' ? resp.body : resp;
const pollCount = $runIndex + 1;
const MAX_POLLS = 60;

const PENDING_STATES = new Set([
  'SUBMITTED',
  'QUEUED',
  'RESERVED',
  'RUNNING',
  'IN_PROGRESS',
  'PENDING'
]);

if (statusCode >= 400 || statusCode === 0) {
  return [{
    json: {
      poll_state: 'ERROR',
      poll_count: pollCount,
      http_status: statusCode,
      llm_status: null,
      error_code: String(body.detail || body.error || ('LLM_POLL_HTTP_' + statusCode)),
      retryable: statusCode === 503 || statusCode === 429,
      llm_body: body
    }
  }];
}

const llmStatus = String(body.status || '').toUpperCase();

if (llmStatus === 'COMPLETED' && body.result && typeof body.result === 'object') {
  return [{
    json: {
      poll_state: 'READY',
      poll_count: pollCount,
      http_status: statusCode,
      llm_status: llmStatus,
      result: body.result,
      cache_hit: Boolean(body.cache_hit),
      provider: body.provider || null,
      model_name: body.model_name || null,
      llm_request_id: body.request_id || $('Generate LLM Request ID').first().json.llm_request_id
    }
  }];
}

if (PENDING_STATES.has(llmStatus)) {
  if (pollCount >= MAX_POLLS) {
    return [{
      json: {
        poll_state: 'ERROR',
        poll_count: pollCount,
        http_status: statusCode,
        llm_status: llmStatus,
        error_code: 'LLM_POLL_TIMEOUT',
        retryable: true,
        llm_body: body
      }
    }];
  }
  return [{
    json: {
      poll_state: 'PENDING',
      poll_count: pollCount,
      http_status: statusCode,
      llm_status: llmStatus
    }
  }];
}

return [{
  json: {
    poll_state: 'ERROR',
    poll_count: pollCount,
    http_status: statusCode,
    llm_status: llmStatus || 'UNKNOWN',
    error_code: String(body.error_code || body.detail || ('LLM_TERMINAL_' + (llmStatus || 'UNKNOWN'))),
    retryable: llmStatus === 'RECONCILING',
    llm_body: body
  }
}];"""


def _validate_map_output_js(code_write_subdir: str = "repository") -> str:
    return """const assignment = $('Receive Task Assignment').first().json;
const prep = $('Prepare Agent Execution').first().json;
const roleSpec = prep.role_spec;
const incoming = $input.first().json || {};

const ALLOWED_STATUSES = new Set([
  'SUCCESS',
  'DELEGATION_REQUIRED',
  'CLARIFICATION_REQUIRED',
  'APPROVAL_REQUIRED',
  'FAILED',
  'BLOCKED'
]);

// Case 1: Submit HTTP request was rejected (came directly from Submit LLM Request)
if (!incoming.poll_state) {
  const code = Number(incoming.statusCode || 0);
  const body = incoming.body && typeof incoming.body === 'object' ? incoming.body : incoming;
  const errCode = String(body.detail || body.error || ('LLM_SUBMIT_HTTP_' + code));
  return [{
    json: {
      should_write_artifact: false,
      execution: {
        status: code === 503 ? 'BLOCKED' : 'FAILED',
        result: {
          summary: 'LLM Gateway rejected request for ' + assignment.recipient,
          role_code: assignment.recipient,
          llm_called: true,
          tools_called: false,
          http_status: code
        },
        artifacts: [],
        errors: [{
          code: errCode,
          message: 'LLM Gateway submission failed with HTTP ' + code,
          retryable: code === 503 || code === 429
        }]
      }
    }
  }];
}

// Case 2: Poll ended in error or timeout
if (incoming.poll_state !== 'READY') {
  return [{
    json: {
      should_write_artifact: false,
      execution: {
        status: incoming.retryable ? 'BLOCKED' : 'FAILED',
        result: {
          summary: 'LLM inference did not complete for ' + assignment.recipient,
          role_code: assignment.recipient,
          llm_called: true,
          tools_called: false,
          llm_status: incoming.llm_status,
          poll_count: incoming.poll_count
        },
        artifacts: [],
        errors: [{
          code: String(incoming.error_code || 'LLM_INFERENCE_FAILED'),
          message: 'LLM request ended in state ' + String(incoming.llm_status || 'ERROR'),
          retryable: Boolean(incoming.retryable)
        }]
      }
    }
  }];
}

// Case 3: LLM returned verified structured JSON output
const output = incoming.result;
const resultStatus = String(output.result_status || '');
if (!ALLOWED_STATUSES.has(resultStatus)) {
  return [{
    json: {
      should_write_artifact: false,
      execution: {
        status: 'FAILED',
        result: {
          summary: 'Agent returned invalid result_status',
          role_code: assignment.recipient,
          llm_called: true,
          tools_called: false
        },
        artifacts: [],
        errors: [{
          code: 'INVALID_AGENT_RESULT_STATUS',
          message: 'Unexpected result_status: ' + resultStatus,
          retryable: false
        }]
      }
    }
  }];
}

// Enforce role delegation boundaries
const allowedTargets = new Set(roleSpec.allowed_delegation_targets || []);
if (Array.isArray(output.delegations)) {
  for (const item of output.delegations) {
    if (!item || !allowedTargets.has(item.target_role_code)) {
      return [{
        json: {
          should_write_artifact: false,
          execution: {
            status: 'FAILED',
            result: {
              summary: 'Blocked unauthorized delegation from ' + assignment.recipient,
              role_code: assignment.recipient,
              llm_called: true,
              tools_called: false
            },
            artifacts: [],
            errors: [{
              code: 'DELEGATION_TARGET_NOT_ALLOWED',
              message: 'Role ' + assignment.recipient + ' cannot delegate to ' + String(item && item.target_role_code),
              retryable: false
            }]
          }
        }
      }];
    }
  }
}

const canPersist = (resultStatus === 'SUCCESS' || resultStatus === 'DELEGATION_REQUIRED');
const shouldWriteDocs = Boolean(roleSpec.can_write_docs && canPersist);
const shouldWrite = shouldWriteDocs;

const shortTask = assignment.task_id.slice(0, 8).toLowerCase();
const roleSlug = assignment.recipient.toLowerCase();
const relPath = `${roleSlug}-${shortTask}.md`;
const markdownDoc = [
  `# ${roleSpec.display_name} (${assignment.recipient}) Deliverable`,
  '',
  `- **Task ID:** \`${assignment.task_id}\``,
  `- **Execution ID:** \`${assignment.execution_id}\``,
  `- **Status:** \`${resultStatus}\``,
  `- **Prompt Version:** \`${roleSpec.prompt_version}\``,
  '',
  '## Structured Output',
  '```json',
  JSON.stringify(output, null, 2),
  '```',
  ''
].join('\\n');

const toolPayload = shouldWriteDocs ? {
  project_id: assignment.project_id,
  task_id: assignment.task_id,
  execution_id: assignment.execution_id,
  lease_epoch: assignment.lease_epoch,
  role_code: assignment.recipient,
  tool_code: 'workspace.write_file',
  operation_key: `agent-doc:${assignment.execution_id}:${assignment.lease_epoch}:${assignment.recipient}`,
  arguments: {
    subdir: 'docs',
    relative_path: relPath,
    content: markdownDoc,
    overwrite: true
  }
} : null;

const toolPayloads = [];
if (toolPayload) {
  toolPayloads.push(toolPayload);
}
if (roleSpec.can_write_code && canPersist && Array.isArray(output.code_files)) {
  const maxCodeFiles = Math.min(output.code_files.length, 4);
  for (let idx = 0; idx < maxCodeFiles; idx++) {
    const cf = output.code_files[idx];
    if (!cf || typeof cf.relative_path !== 'string' || typeof cf.content !== 'string') continue;
    let cleanRel = cf.relative_path.trim();
    while (cleanRel.startsWith('./')) cleanRel = cleanRel.slice(2);
    if (cleanRel.startsWith('__CODE_SUBDIR__/')) cleanRel = cleanRel.slice('__CODE_SUBDIR__/'.length);
    if (!cleanRel || cleanRel.startsWith('/') || cleanRel.includes(String.fromCharCode(92)) || cleanRel.includes(':') || cleanRel.split('/').includes('..')) {
      continue;
    }
    toolPayloads.push({
      project_id: assignment.project_id,
      task_id: assignment.task_id,
      execution_id: assignment.execution_id,
      lease_epoch: assignment.lease_epoch,
      role_code: assignment.recipient,
      tool_code: 'workspace.write_file',
      operation_key: `agent-code:${assignment.execution_id}:${assignment.lease_epoch}:${assignment.recipient}:${idx}`,
      arguments: {
        subdir: '__CODE_SUBDIR__',
        relative_path: cleanRel,
        content: cf.content,
        overwrite: true
      }
    });
  }
}

return [{
  json: {
    should_write_artifact: toolPayloads.length > 0,
    tool_payload: toolPayload,
    tool_payloads: toolPayloads,
    execution: {
      status: resultStatus,
      result: {
        role_code: assignment.recipient,
        workflow_code: roleSpec.workflow_code,
        prompt_version: roleSpec.prompt_version,
        output_schema_id: roleSpec.output_schema_id,
        llm_request_id: incoming.llm_request_id,
        cache_hit: incoming.cache_hit,
        llm_called: true,
        tools_called: false,
        output
      },
      artifacts: [],
      errors: []
    }
  }
}];""".replace("__CODE_SUBDIR__", code_write_subdir)


def _expand_artifact_writes_js() -> str:
    return """const mapped = $input.first().json || {};
const payloads = Array.isArray(mapped.tool_payloads) && mapped.tool_payloads.length > 0
  ? mapped.tool_payloads
  : (mapped.tool_payload ? [mapped.tool_payload] : []);
return payloads.map((tp, idx) => ({
  json: {
    artifact_index: idx,
    tool_payload: tp
  }
}));"""


def _merge_execution_js() -> str:
    return """const mapped = $('Validate & Map Agent Output').last().json;
const execOut = JSON.parse(JSON.stringify(mapped.execution));
const responses = $input.all().map((item) => item.json || {});

if (mapped.should_write_artifact) {
  execOut.result.tools_called = true;
  const uuidRe = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  for (const incoming of responses) {
    const statusCode = Number(incoming.statusCode || 0);
    const body = incoming.body && typeof incoming.body === 'object' ? incoming.body : incoming;

    if (statusCode === 200 && body.operation_status === 'VERIFIED') {
      if (!Array.isArray(execOut.result.written_artifacts)) {
        execOut.result.written_artifacts = [];
      }
      const refPath = body.result_ref || null;
      const artType = typeof refPath === 'string' && refPath.startsWith('repository/') ? 'code' : (typeof refPath === 'string' && refPath.startsWith('tests/') ? 'test' : 'document');
      execOut.result.written_artifacts.push({
        type: artType,
        path: refPath,
        operation_id: body.operation_id || null,
        idempotent_replay: Boolean(body.idempotent_replay)
      });
      if (typeof body.artifact_id === 'string' && uuidRe.test(body.artifact_id)) {
        execOut.artifacts.push(body.artifact_id);
      }
    } else {
      const warn = {
        http_status: statusCode || null,
        operation_status: body.operation_status || null,
        error: body.error || incoming.message || 'TOOL_ARTIFACT_WRITE_SKIPPED'
      };
      if (!execOut.result.artifact_warning) {
        execOut.result.artifact_warning = warn;
      }
      if (!Array.isArray(execOut.result.artifact_warnings)) {
        execOut.result.artifact_warnings = [];
      }
      execOut.result.artifact_warnings.push(warn);
    }
  }
}

return [{ json: execOut }];"""


def _finalize_execution_js() -> str:
    return """const data = $input.first().json;
return [{ json: data }];"""


def _format_result_js() -> str:
    return """const assignment = $('Receive Task Assignment').first().json;
const execution = $('Finalize Execution Payload').last().json;
const messageId = $input.first().json.result_message_id;

const uuidPattern = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
if (typeof messageId !== 'string' || !uuidPattern.test(messageId)) {
  throw new Error('INVALID_RESULT_MESSAGE_ID');
}

return [{
  json: {
    schema_version: '1.0',
    message_type: 'TASK_RESULT',
    message_id: messageId,
    project_id: assignment.project_id,
    task_id: assignment.task_id,
    parent_task_id: assignment.parent_task_id,
    correlation_id: assignment.correlation_id,
    execution_id: assignment.execution_id,
    lease_epoch: assignment.lease_epoch,
    sender: assignment.recipient,
    recipient: 'WF-00',
    attempt: assignment.attempt,
    status: execution.status,
    result: execution.result,
    artifacts: execution.artifacts,
    errors: execution.errors
  }
}];"""


def _bool_if_params(left_expr: str, cond_id: str) -> dict:
    return {
        "conditions": {
            "options": {
                "caseSensitive": True,
                "leftValue": "",
                "typeValidation": "strict",
                "version": 2,
            },
            "conditions": [
                {
                    "id": cond_id,
                    "leftValue": left_expr,
                    "rightValue": True,
                    "operator": {
                        "type": "boolean",
                        "operation": "equals",
                    },
                }
            ],
            "combinator": "and",
        },
        "options": {},
    }


def _http_headers() -> dict:
    return {
        "parameters": [
            {
                "name": "X-Agency-Role",
                "value": "={{ $('Receive Task Assignment').first().json.recipient }}",
            },
            {
                "name": "X-Agency-Execution-Id",
                "value": "={{ String($execution.id) }}",
            },
        ]
    }


def build_workflow(workflow_code: str, workflow_name: str, agent_definitions=WAVE1_AGENT_DEFINITIONS, enable_code_writes: bool = False, code_write_subdir: str = "repository") -> dict:
    role_specs = _workflow_role_specs(workflow_code, agent_definitions, enable_code_writes=enable_code_writes)

    nodes = [
        {
            "parameters": {"inputSource": "passthrough"},
            "type": "n8n-nodes-base.executeWorkflowTrigger",
            "typeVersion": 1.3,
            "position": [-600, 0],
            "id": _node_id(workflow_code, "Receive Task Assignment"),
            "name": "Receive Task Assignment",
        },
        {
            "parameters": {"jsCode": _validate_assignment_js()},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [-380, 0],
            "id": _node_id(workflow_code, "Validate Task Assignment"),
            "name": "Validate Task Assignment",
        },
        {
            "parameters": {"jsCode": _resolve_role_js(workflow_code)},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [-160, 0],
            "id": _node_id(workflow_code, "Resolve Agent Role"),
            "name": "Resolve Agent Role",
        },
        {
            "parameters": {
                "operation": "executeQuery",
                "query": (
                    "SELECT execution.authorize_agent_start(\n"
                    "    $1::JSONB,\n"
                    "    $2::TEXT,\n"
                    "    $3::TEXT\n"
                    ") AS authorization;"
                ),
                "options": {
                    "queryReplacement": (
                        "={{ [\n"
                        "    JSON.stringify($('Receive Task Assignment').first().json),\n"
                        "    String($workflow.id),\n"
                        "    String($execution.id)\n"
                        "] }}"
                    )
                },
            },
            "type": "n8n-nodes-base.postgres",
            "typeVersion": 2.8,
            "position": [60, 0],
            "id": _node_id(workflow_code, "Authorize Agent Execution"),
            "name": "Authorize Agent Execution",
        },
        {
            "parameters": {"jsCode": _prepare_execution_js(workflow_code, role_specs)},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [280, 0],
            "id": _node_id(workflow_code, "Prepare Agent Execution"),
            "name": "Prepare Agent Execution",
        },
        {
            "parameters": _bool_if_params(
                "={{ $json.is_smoke_test }}",
                _node_id(workflow_code, "cond-smoke"),
            ),
            "type": "n8n-nodes-base.if",
            "typeVersion": 2.2,
            "position": [500, 0],
            "id": _node_id(workflow_code, "Is Orchestrator Smoke Test?"),
            "name": "Is Orchestrator Smoke Test?",
        },
        {
            "parameters": {"jsCode": _smoke_result_js(workflow_name)},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [760, -240],
            "id": _node_id(workflow_code, "Build Smoke Test Result"),
            "name": "Build Smoke Test Result",
        },
        {
            "parameters": {
                "action": "generate",
                "dataPropertyName": "llm_request_id",
            },
            "type": "n8n-nodes-base.crypto",
            "typeVersion": 2,
            "position": [740, 120],
            "id": _node_id(workflow_code, "Generate LLM Request ID"),
            "name": "Generate LLM Request ID",
        },
        {
            "parameters": {"jsCode": _build_llm_payload_js()},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [960, 120],
            "id": _node_id(workflow_code, "Build LLM Request Payload"),
            "name": "Build LLM Request Payload",
        },
        {
            "parameters": {
                "method": "POST",
                "url": f"http://127.0.0.1:8000{GATEWAY_SUBMIT_PATH}",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendHeaders": True,
                "headerParameters": _http_headers(),
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify($json.llm_request) }}",
                "options": {
                    "timeout": 15000,
                    "response": {
                        "response": {
                            "fullResponse": True,
                            "neverError": True,
                        }
                    },
                },
            },
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [1180, 120],
            "id": _node_id(workflow_code, "Submit LLM Request"),
            "name": "Submit LLM Request",
            "onError": "continueRegularOutput",
        },
        {
            "parameters": _bool_if_params(
                "={{ [200, 202].includes(Number($json.statusCode || 0)) }}",
                _node_id(workflow_code, "cond-submit-ok"),
            ),
            "type": "n8n-nodes-base.if",
            "typeVersion": 2.2,
            "position": [1400, 120],
            "id": _node_id(workflow_code, "Was Submit Accepted?"),
            "name": "Was Submit Accepted?",
        },
        {
            "parameters": {"amount": 3, "unit": "seconds"},
            "type": "n8n-nodes-base.wait",
            "typeVersion": 1.1,
            "position": [1640, 20],
            "id": _node_id(workflow_code, "Wait Before Poll"),
            "name": "Wait Before Poll",
        },
        {
            "parameters": {
                "operation": "executeQuery",
                "query": (
                    "SELECT execution.renew_agent_workflow_lease(\n"
                    "    $1::UUID,\n"
                    "    $2::BIGINT,\n"
                    "    $3::TEXT,\n"
                    "    $4::TEXT\n"
                    ") AS heartbeat;"
                ),
                "options": {
                    "queryReplacement": (
                        "={{ [\n"
                        "    $('Receive Task Assignment').first().json.execution_id,\n"
                        "    $('Receive Task Assignment').first().json.lease_epoch,\n"
                        "    String($workflow.id),\n"
                        "    String($execution.id)\n"
                        "] }}"
                    )
                },
            },
            "type": "n8n-nodes-base.postgres",
            "typeVersion": 2.8,
            "position": [1860, 20],
            "id": _node_id(workflow_code, "Renew Lease During Wait"),
            "name": "Renew Lease During Wait",
        },
        {
            "parameters": {
                "method": "GET",
                "url": f"=http://127.0.0.1:8000{GATEWAY_SUBMIT_PATH}/{{{{ $('Generate LLM Request ID').first().json.llm_request_id }}}}",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendHeaders": True,
                "headerParameters": _http_headers(),
                "options": {
                    "timeout": 15000,
                    "response": {
                        "response": {
                            "fullResponse": True,
                            "neverError": True,
                        }
                    },
                },
            },
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [2080, 20],
            "id": _node_id(workflow_code, "Poll LLM Request Status"),
            "name": "Poll LLM Request Status",
            "onError": "continueRegularOutput",
        },
        {
            "parameters": {"jsCode": _evaluate_poll_js()},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [2300, 20],
            "id": _node_id(workflow_code, "Evaluate LLM Poll"),
            "name": "Evaluate LLM Poll",
        },
        {
            "parameters": _bool_if_params(
                "={{ $json.poll_state === 'PENDING' }}",
                _node_id(workflow_code, "cond-poll-pending"),
            ),
            "type": "n8n-nodes-base.if",
            "typeVersion": 2.2,
            "position": [2520, 20],
            "id": _node_id(workflow_code, "Is LLM Still Pending?"),
            "name": "Is LLM Still Pending?",
        },
        {
            "parameters": {"jsCode": _validate_map_output_js(code_write_subdir=code_write_subdir)},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [2760, 120],
            "id": _node_id(workflow_code, "Validate & Map Agent Output"),
            "name": "Validate & Map Agent Output",
        },
        {
            "parameters": _bool_if_params(
                "={{ $json.should_write_artifact }}",
                _node_id(workflow_code, "cond-write-artifact"),
            ),
            "type": "n8n-nodes-base.if",
            "typeVersion": 2.2,
            "position": [2980, 120],
            "id": _node_id(workflow_code, "Should Write Doc Artifact?"),
            "name": "Should Write Doc Artifact?",
        },
        {
            "parameters": {
                "method": "POST",
                "url": f"http://127.0.0.1:8001{TOOL_EXECUTE_PATH}",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendHeaders": True,
                "headerParameters": _http_headers(),
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify($json.tool_payload) }}",
                "options": {
                    "timeout": 20000,
                    "response": {
                        "response": {
                            "fullResponse": True,
                            "neverError": True,
                        }
                    },
                },
            },
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [3220, 40],
            "id": _node_id(workflow_code, "Write Artifact via Tool Executor"),
            "name": "Write Artifact via Tool Executor",
            "onError": "continueRegularOutput",
        },
        {
            "parameters": {"jsCode": _merge_execution_js()},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [3460, 120],
            "id": _node_id(workflow_code, "Merge Execution Output"),
            "name": "Merge Execution Output",
        },
        {
            "parameters": {"jsCode": _finalize_execution_js()},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [3680, 0],
            "id": _node_id(workflow_code, "Finalize Execution Payload"),
            "name": "Finalize Execution Payload",
        },
        {
            "parameters": {
                "operation": "executeQuery",
                "query": (
                    "SELECT execution.renew_agent_workflow_lease(\n"
                    "    $1::UUID,\n"
                    "    $2::BIGINT,\n"
                    "    $3::TEXT,\n"
                    "    $4::TEXT\n"
                    ") AS heartbeat;"
                ),
                "options": {
                    "queryReplacement": (
                        "={{ [\n"
                        "    $('Receive Task Assignment').first().json.execution_id,\n"
                        "    $('Receive Task Assignment').first().json.lease_epoch,\n"
                        "    String($workflow.id),\n"
                        "    String($execution.id)\n"
                        "] }}"
                    )
                },
            },
            "type": "n8n-nodes-base.postgres",
            "typeVersion": 2.8,
            "position": [3900, 0],
            "id": _node_id(workflow_code, "Renew Execution Lease"),
            "name": "Renew Execution Lease",
        },
        {
            "parameters": {
                "action": "generate",
                "dataPropertyName": "result_message_id",
            },
            "type": "n8n-nodes-base.crypto",
            "typeVersion": 2,
            "position": [4120, 0],
            "id": _node_id(workflow_code, "Generate Result ID"),
            "name": "Generate Result ID",
        },
        {
            "parameters": {"jsCode": _format_result_js()},
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [4340, 0],
            "id": _node_id(workflow_code, "Format Task Result"),
            "name": "Format Task Result",
        },
    ]

    def _edge(target: str) -> list[dict]:
        return [{"node": target, "type": "main", "index": 0}]

    connections = {
        "Receive Task Assignment": {"main": [_edge("Validate Task Assignment")]},
        "Validate Task Assignment": {"main": [_edge("Resolve Agent Role")]},
        "Resolve Agent Role": {"main": [_edge("Authorize Agent Execution")]},
        "Authorize Agent Execution": {"main": [_edge("Prepare Agent Execution")]},
        "Prepare Agent Execution": {"main": [_edge("Is Orchestrator Smoke Test?")]},
        "Is Orchestrator Smoke Test?": {
            "main": [
                _edge("Build Smoke Test Result"),
                _edge("Generate LLM Request ID"),
            ]
        },
        "Build Smoke Test Result": {"main": [_edge("Finalize Execution Payload")]},
        "Generate LLM Request ID": {"main": [_edge("Build LLM Request Payload")]},
        "Build LLM Request Payload": {"main": [_edge("Submit LLM Request")]},
        "Submit LLM Request": {"main": [_edge("Was Submit Accepted?")]},
        "Was Submit Accepted?": {
            "main": [
                _edge("Wait Before Poll"),
                _edge("Validate & Map Agent Output"),
            ]
        },
        "Wait Before Poll": {"main": [_edge("Renew Lease During Wait")]},
        "Renew Lease During Wait": {"main": [_edge("Poll LLM Request Status")]},
        "Poll LLM Request Status": {"main": [_edge("Evaluate LLM Poll")]},
        "Evaluate LLM Poll": {"main": [_edge("Is LLM Still Pending?")]},
        "Is LLM Still Pending?": {
            "main": [
                _edge("Wait Before Poll"),
                _edge("Validate & Map Agent Output"),
            ]
        },
        "Validate & Map Agent Output": {"main": [_edge("Should Write Doc Artifact?")]},
        "Should Write Doc Artifact?": {
            "main": [
                _edge("Write Artifact via Tool Executor"),
                _edge("Merge Execution Output"),
            ]
        },
        "Write Artifact via Tool Executor": {"main": [_edge("Merge Execution Output")]},
        "Merge Execution Output": {"main": [_edge("Finalize Execution Payload")]},
        "Finalize Execution Payload": {"main": [_edge("Renew Execution Lease")]},
        "Renew Execution Lease": {"main": [_edge("Generate Result ID")]},
        "Generate Result ID": {"main": [_edge("Format Task Result")]},
    }

    if enable_code_writes:
        nodes.append(
            {
                "parameters": {"jsCode": _expand_artifact_writes_js()},
                "type": "n8n-nodes-base.code",
                "typeVersion": 2,
                "position": [3100, 40],
                "id": _node_id(workflow_code, "Expand Artifact Writes"),
                "name": "Expand Artifact Writes",
            }
        )
        connections["Should Write Doc Artifact?"] = {
            "main": [
                _edge("Expand Artifact Writes"),
                _edge("Merge Execution Output"),
            ]
        }
        connections["Expand Artifact Writes"] = {
            "main": [_edge("Write Artifact via Tool Executor")]
        }

    return {
        "name": workflow_name,
        "nodes": nodes,
        "connections": connections,
        "settings": {
            "executionOrder": "v1",
            "binaryMode": "separate",
            "timeSavedMode": "fixed",
            "saveDataErrorExecution": "all",
            "saveDataSuccessExecution": "all",
            "saveExecutionProgress": False,
            "saveManualExecutions": True,
            "callerPolicy": "workflowsFromSameOwner",
            "availableInMCP": False,
        },
        "active": False,
        "pinData": {},
    }


def main() -> int:
    gw_app = (ROOT / "backend" / "llm_gateway" / "app.py").read_text(encoding="utf-8")
    tool_app = (ROOT / "backend" / "tool_executor" / "app.py").read_text(encoding="utf-8")
    assert f'"{GATEWAY_SUBMIT_PATH}"' in gw_app, f"Expected {GATEWAY_SUBMIT_PATH} in llm_gateway/app.py"
    assert f'"{TOOL_EXECUTE_PATH}"' in tool_app, f"Expected {TOOL_EXECUTE_PATH} in tool_executor/app.py"

    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    for wf in WAVE1_WORKFLOWS:
        doc = build_workflow(wf["workflow_code"], wf["name"])
        out_path = WORKFLOWS_DIR / wf["filename"]
        out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"GENERATED: workflows/{wf['filename']} ({len(doc['nodes'])} nodes)")

    tmpl = build_workflow("TEMPLATE", "Standard Agent Template (LLM + Tool Executor)")
    (WORKFLOWS_DIR / "standard-agent-template.json").write_text(
        json.dumps(tmpl, indent=2) + "\n", encoding="utf-8"
    )
    print(f"GENERATED: workflows/standard-agent-template.json ({len(tmpl['nodes'])} nodes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())