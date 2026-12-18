from uuid import uuid4

import pytest

from backend.task_dependencies import validate_dependency_graph


def test_valid_dependency():
    a, b = uuid4(), uuid4()

    order = validate_dependency_graph(
        [(a, None), (b, None)],
        [(b, a)]
    )

    assert order.index(a) < order.index(b)


def test_circular_dependency():
    a, b = uuid4(), uuid4()

    with pytest.raises(ValueError, match="DEPENDENCY_CYCLE"):
        validate_dependency_graph(
            [(a, None), (b, None)],
            [(a, b), (b, a)]
        )


def test_self_dependency():
    a = uuid4()

    with pytest.raises(ValueError, match="SELF_DEPENDENCY"):
        validate_dependency_graph(
            [(a, None)],
            [(a, a)]
        )


def test_invalid_dependency_scope():
    a, b = uuid4(), uuid4()

    with pytest.raises(ValueError, match="INVALID_DEPENDENCY_SCOPE"):
        validate_dependency_graph(
            [(a, None)],
            [(a, b)]
        )


def test_parent_specialist_order():
    parent, child = uuid4(), uuid4()

    order = validate_dependency_graph(
        [(parent, None), (child, parent)],
        []
    )

    assert order.index(child) < order.index(parent)


def test_parent_specialist_cycle():
    parent, child = uuid4(), uuid4()

    with pytest.raises(ValueError, match="DEPENDENCY_CYCLE"):
        validate_dependency_graph(
            [(parent, None), (child, parent)],
            [(child, parent)]
        )
