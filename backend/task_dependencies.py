from graphlib import TopologicalSorter, CycleError
from uuid import UUID


def validate_dependency_graph(tasks, dependencies):
    graph = {}
    parents = {}

    for task_id, parent_id in tasks:
        task_id = UUID(str(task_id))

        if task_id in graph:
            raise ValueError("DUPLICATE_TASK")

        graph[task_id] = set()

        if parent_id is not None:
            parents[task_id] = UUID(str(parent_id))

    for child_id, parent_id in parents.items():
        if parent_id not in graph:
            raise ValueError("INVALID_PARENT_TASK")

        graph[parent_id].add(child_id)

    for task_id, prerequisite_id in dependencies:
        task_id = UUID(str(task_id))
        prerequisite_id = UUID(str(prerequisite_id))

        if task_id not in graph or prerequisite_id not in graph:
            raise ValueError("INVALID_DEPENDENCY_SCOPE")

        if task_id == prerequisite_id:
            raise ValueError("SELF_DEPENDENCY")

        graph[task_id].add(prerequisite_id)

    try:
        order = tuple(
            TopologicalSorter(graph).static_order()
        )
    except CycleError as error:
        raise ValueError("DEPENDENCY_CYCLE") from error

    return order


def validate_project_dependencies(conn, project_id):
    project_id = UUID(str(project_id))

    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT task_id, parent_task_id, 'TASK'
            FROM tasks.tasks
            WHERE project_id = %s

            UNION ALL

            SELECT task_id, prerequisite_task_id, 'DEPENDENCY'
            FROM tasks.dependencies
            WHERE project_id = %s
            """,
            (project_id, project_id)
        )

        rows = cursor.fetchall()

    tasks = [
        (task_id, related_id)
        for task_id, related_id, kind in rows
        if kind == "TASK"
    ]

    dependencies = [
        (task_id, related_id)
        for task_id, related_id, kind in rows
        if kind == "DEPENDENCY"
    ]

    return validate_dependency_graph(tasks, dependencies)
