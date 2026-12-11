"""Validate Commit0 plans and optionally allocate a frozen scope by file size.

Manager plans are validated unchanged. The separately selected file_proportional
allocator is deterministic and never acts as a fallback for a failed model plan.
"""

from copy import deepcopy
from pathlib import PurePosixPath


def _positive_integer(value, field):
    if type(value) is not int or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _text(value, field, *, canonical=False):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    if canonical and (value != value.strip() or any(ord(c) < 32 for c in value)):
        raise ValueError(f"{field} must not contain surrounding whitespace or control characters")
    return value


def _path(value, field):
    value = _text(value, field, canonical=True)
    path = PurePosixPath(value)
    if (path.is_absolute() or "\\" in value or ":" in value
            or str(path) != value or value == "."
            or any(part in (".", "..") or part != part.strip() for part in path.parts)):
        raise ValueError(f"{field} must be a normalized relative POSIX file path without '..': {value!r}")
    return value


def _functions(value, field):
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field} must be a nonempty list of named functions")
    result = []
    for index, name in enumerate(value):
        name = _text(name, f"{field}[{index}]", canonical=True)
        if not all(part.isidentifier() for part in name.split(".")):
            raise ValueError(f"{field}[{index}] must be a function name or qualified method name: {name!r}")
        if name in result:
            raise ValueError(f"{field} repeats function {name!r}")
        result.append(name)
    return result


def build_file_proportional_delegation(functions_by_file, num_workers):
    """Group whole files first, then apportion workers by function count.

    Integer quotas use floor plus largest deficit, constrained to at least one
    worker per file and at most one worker per function. Lexical file order
    breaks ties. With fewer workers than files, keep files intact and greedily
    place largest files on the least-loaded worker. Function order is preserved
    within each file and split into contiguous groups differing by at most one.
    """
    _positive_integer(num_workers, "num_workers")
    if not isinstance(functions_by_file, dict) or not functions_by_file:
        raise ValueError("functions_by_file must be a nonempty mapping")
    scope = {}
    for path, names in functions_by_file.items():
        scope[_path(path, "functions_by_file path")] = _functions(names, f"functions_by_file[{path!r}]")
    paths = sorted(scope)
    total = sum(len(names) for names in scope.values())
    if num_workers > total:
        raise ValueError(f"Cannot assign {num_workers} nonempty workers to {total} functions")
    groups = []
    if num_workers < len(paths):
        loads = [0] * num_workers
        for path in sorted(paths, key=lambda p: (-len(scope[p]), p)):
            worker = min(range(num_workers), key=lambda i: (loads[i], i))
            groups.append((worker + 1, path, scope[path]))
            loads[worker] += len(scope[path])
    else:
        # All arithmetic stays integral, including ties in fractional quotas.
        counts = {p: max(1, num_workers * len(scope[p]) // total) for p in paths}
        while sum(counts.values()) > num_workers:
            p = min((p for p in paths if counts[p] > 1),
                    key=lambda p: (num_workers * len(scope[p]) - counts[p] * total, p))
            counts[p] -= 1
        while sum(counts.values()) < num_workers:
            p = min((p for p in paths if counts[p] < len(scope[p])),
                    key=lambda p: (counts[p] * total - num_workers * len(scope[p]), p))
            counts[p] += 1
        worker = 1
        for path in paths:
            size, remainder = divmod(len(scope[path]), counts[path])
            start = 0
            for index in range(counts[path]):
                end = start + size + (index < remainder)
                groups.append((worker, path, scope[path][start:end]))
                start = end
                worker += 1
    tasks = []
    for index, (worker, path, names) in enumerate(groups, 1):
        tasks.append({
            "engineer_id": f"engineer_{worker}", "task_id": f"file-task-{index:03d}",
            "file_path": path, "functions_to_implement": names,
            "instruction": (
                f"Implement only these assigned functions in {path}: {', '.join(names)}. "
                "Read their docstrings, relevant tests and dependencies to determine expected behavior. "
                "Other functions may be assigned to other engineers, including in this same file. "
                "Preserve their changes; do not rewrite the whole file or change tests. "
                "Run relevant tests and report implementation results and unresolved dependencies."
            ),
        })
    plan = {"delegation_plan": {
        "first_round": {"num_agents": num_workers,
                        "reasoning": "Deterministic file grouping with function-count proportional worker quotas.",
                        "tasks": tasks},
        "remaining_tasks": [],
    }}
    return validate_manager_delegation(plan, num_workers, scope, max_rounds=1)


def validate_manager_delegation(plan, num_workers=None, functions_by_file=None, max_rounds=2,
                                *, allow_additional_functions=False):
    """Return an unchanged deep copy of a valid manager-authored plan.

    ``num_workers`` is an optional exact worker constraint, not a maximum.
    ``functions_by_file`` optionally supplies the complete allowed scope; every
    function must appear once across first-round and deferred tasks. When
    ``allow_additional_functions`` is true, the manager may also assign helper
    stubs discovered during its scan; the supplied scope remains mandatory.
    Multiple first-round tasks may belong to one engineer, including different
    files.
    The list order, task IDs, instructions, and manager grouping are retained.

    Deferred tasks use the existing scheduler schema: task_id, file_path,
    functions_to_implement and depends_on (a list of file paths). Their worker
    is chosen by the manager when the scheduler asks for a later assignment.
    Validation errors are intended to be shown to the manager for correction.
    """
    _positive_integer(max_rounds, "max_rounds")
    if num_workers is not None:
        _positive_integer(num_workers, "num_workers")
    if type(allow_additional_functions) is not bool:
        raise ValueError("allow_additional_functions must be a boolean")
    if not isinstance(plan, dict) or not isinstance(plan.get("delegation_plan"), dict):
        raise ValueError("output must contain the object delegation_plan, not assign_task")
    delegation = plan["delegation_plan"]
    first = delegation.get("first_round")
    if not isinstance(first, dict):
        raise ValueError("delegation_plan.first_round must be an object")
    declared = _positive_integer(first.get("num_agents"), "first_round.num_agents")
    if num_workers is not None and declared != num_workers:
        raise ValueError(f"first_round.num_agents must be exactly {num_workers}; received {declared}")
    tasks = first.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("first_round.tasks must be a nonempty list of implementation tasks")
    remaining = delegation.get("remaining_tasks")
    if not isinstance(remaining, list):
        raise ValueError("delegation_plan.remaining_tasks must be a list (use [] when none)")
    if max_rounds == 1 and remaining:
        raise ValueError("max_rounds=1 leaves no future assignment round; assign every function in first_round.tasks")
    if "reasoning" in first and not isinstance(first["reasoning"], str):
        raise ValueError("first_round.reasoning must be a string")

    scope = None
    if functions_by_file is not None:
        if not isinstance(functions_by_file, dict) or not functions_by_file:
            raise ValueError("functions_by_file must be a nonempty mapping of file paths to function lists")
        scope = set()
        for path, functions in functions_by_file.items():
            _path(path, "functions_by_file path")
            scope.update((path, name) for name in _functions(functions, f"functions_by_file[{path!r}]"))

    expected_engineers = {f"engineer_{index}" for index in range(1, declared + 1)}
    engineers = set()
    task_ids = set()
    assignments = {}
    for group, entries in (("first_round.tasks", tasks), ("remaining_tasks", remaining)):
        for index, task in enumerate(entries):
            prefix = f"{group}[{index}]"
            if not isinstance(task, dict):
                raise ValueError(f"{prefix} must be an object")
            task_id = _text(task.get("task_id"), f"{prefix}.task_id", canonical=True)
            if any(c.isspace() for c in task_id):
                raise ValueError(f"{prefix}.task_id must not contain whitespace")
            if task_id in task_ids:
                raise ValueError(f"duplicate task_id {task_id!r}; every task must have a unique ID")
            task_ids.add(task_id)
            path = _path(task.get("file_path"), f"{prefix}.file_path")
            functions = _functions(task.get("functions_to_implement"), f"{prefix}.functions_to_implement")
            for name in functions:
                key = (path, name)
                if key in assignments:
                    raise ValueError(f"duplicate function assignment {path}:{name} in {assignments[key]!r} and {task_id!r}")
                assignments[key] = task_id
            if group == "first_round.tasks":
                engineer = _text(task.get("engineer_id"), f"{prefix}.engineer_id", canonical=True)
                if engineer not in expected_engineers:
                    raise ValueError(f"{prefix}.engineer_id must be one of engineer_1 through engineer_{declared}; received {engineer!r}")
                engineers.add(engineer)
                instruction = _text(task.get("instruction"), f"{prefix}.instruction")
                if not any(c.isalnum() for c in instruction) or instruction.strip().lower() in {"todo", "tbd", "n/a", "none", "null"}:
                    raise ValueError(f"{prefix}.instruction must describe the implementation work, not a placeholder")
                if "agent_id" in task:
                    raise ValueError(f"{prefix} must use engineer_id only, not agent_id")
            else:
                if "engineer_id" in task or "agent_id" in task:
                    raise ValueError(f"{prefix} must defer worker selection until the manager's later assign_task response")
                dependencies = task.get("depends_on")
                if not isinstance(dependencies, list):
                    raise ValueError(f"{prefix}.depends_on must be a list of file paths (use [] when none)")
                seen_dependencies = set()
                for dep_index, dependency in enumerate(dependencies):
                    _path(dependency, f"{prefix}.depends_on[{dep_index}]")
                    if dependency in seen_dependencies:
                        raise ValueError(f"{prefix}.depends_on repeats {dependency!r}")
                    seen_dependencies.add(dependency)
            for optional in ("instruction", "context", "requirements", "reason_for_delay", "complexity", "estimated_complexity"):
                if optional in task and not isinstance(task[optional], str):
                    raise ValueError(f"{prefix}.{optional} must be a string")

    missing_engineers = sorted(expected_engineers - engineers)
    if missing_engineers:
        raise ValueError(f"first_round.tasks must give nonempty work to exactly {declared} engineers; missing={missing_engineers}")
    if scope is not None:
        assigned = set(assignments)
        missing = sorted(f"{path}:{name}" for path, name in scope - assigned)
        extra = sorted(f"{path}:{name}" for path, name in assigned - scope)
        if missing or (extra and not allow_additional_functions):
            raise ValueError(f"delegation must cover the specified function scope exactly once; missing={missing}; extra={extra}")
    return deepcopy(plan)
