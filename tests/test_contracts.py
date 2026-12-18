from uuid import uuid4

import pytest

from pydantic import ValidationError
from backend.contracts import TaskAssignment, TaskResult


def assignment():
    return {
        "schema_version": "1.0",
        "message_type": "TASK_ASSIGNMENT",
        "message_id": uuid4(),
        "project_id": uuid4(),
        "task_id": uuid4(),
        "parent_task_id": None,
        "correlation_id": uuid4(),
        "execution_id": uuid4(),
        "lease_epoch": 1,
        "sender": "WF-00",
        "recipient": "PM",
        "attempt": 1,
        "instruction": "Prepare project plan",
        "priority": 50,
        "context_refs": [],
        "dependencies": [],
        "idempotency_key": str(uuid4())
    }


def result():
    data = assignment()

    for key in (
        "instruction", "priority", "context_refs",
        "dependencies", "idempotency_key"
    ):
        del data[key]

    data.update(
        message_type="TASK_RESULT",
        sender="PM",
        recipient="WF-00",
        status="SUCCESS",
        result={"summary": "Plan prepared"},
        artifacts=[],
        errors=[]
    )

    return data


def test_valid_assignment():
    assert TaskAssignment.model_validate(assignment())


def test_valid_result():
    assert TaskResult.model_validate(result())


@pytest.mark.parametrize("field,value", [
    ("schema_version", "9.0"),
    ("priority", 10),
    ("priority", 26),
    ("priority", 50.0),
    ("attempt", 0),
    ("lease_epoch", 0),
    ("sender", "FE"),
    ("instruction", " "),
    ("project_id", "invalid-uuid"),
    ("unexpected_field", True)
])
def test_invalid_assignment(field, value):
    data = assignment()
    data[field] = value

    with pytest.raises(ValidationError):
        TaskAssignment.model_validate(data)


def test_self_dependency():
    data = assignment()
    data["dependencies"] = [data["task_id"]]

    with pytest.raises(ValidationError):
        TaskAssignment.model_validate(data)


def test_failure_requires_error():
    data = result()
    data["status"] = "FAILED"

    with pytest.raises(ValidationError):
        TaskResult.model_validate(data)


def test_unauthorized_result_routing():
    data = result()
    data["recipient"] = "FE"

    with pytest.raises(ValidationError):
        TaskResult.model_validate(data)
