"""Validated, run-local Commit0 optimization subset selected by the model."""

import json
import os
import re
from pathlib import Path


_PATH = re.compile(r"[A-Za-z0-9_./-]+")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


def subset_test_targets(data):
    """Return selected test files, including specs written before multi-file support."""
    targets = data.get("test_targets")
    if targets is None:
        targets = [data.get("test_target")]
    return targets


def load_optimization_subset(repo_name=None):
    source = os.environ.get("STORM_OPTIMIZATION_SUBSET_FILE")
    if not source:
        return None
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("repo"), str):
        raise ValueError("optimization subset needs a repo name")
    if repo_name is not None and data["repo"] != repo_name:
        raise ValueError("optimization subset repo does not match Commit0 repo")
    groups = data.get("functions_by_file")
    if not isinstance(groups, dict) or not groups:
        raise ValueError("optimization subset needs functions_by_file")
    seen = set()
    for path, names in groups.items():
        if (not isinstance(path, str) or not _PATH.fullmatch(path)
                or path.startswith("/") or ".." in Path(path).parts
                or not path.endswith(".py")):
            raise ValueError(f"invalid optimization subset source path: {path!r}")
        if not isinstance(names, list) or not names:
            raise ValueError(f"optimization subset source {path} needs function names")
        for name in names:
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise ValueError(f"invalid optimization subset function: {name!r}")
            if (path, name) in seen:
                raise ValueError(f"duplicate optimization subset function: {path}:{name}")
            seen.add((path, name))
    targets = subset_test_targets(data)
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 4
            or len(targets) != len(set(target for target in targets if isinstance(target, str)))):
        raise ValueError("optimization subset needs 1..4 distinct test files")
    for target in targets:
        test_parts = Path(target).parts if isinstance(target, str) else ()
        in_test_dir = any(part.lower() in {"test", "tests", "testing"}
                          or part.lower().endswith("_tests")
                          for part in test_parts[:-1])
        test_filename = (isinstance(target, str) and
                         (Path(target).name.startswith("test_")
                          or Path(target).name.endswith("_test.py")))
        if (not isinstance(target, str) or not _PATH.fullmatch(target)
                or target.startswith("/") or ".." in test_parts
                or not target.endswith(".py")
                or Path(target).name in {"__init__.py", "conftest.py"}
                or not (in_test_dir or test_filename)):
            raise ValueError("optimization subset test targets must be relative Python test files")
    data["test_targets"] = targets
    return data


def load_controlled_function_scope(repo_name=None):
    """Load a run-local coverage checklist; the manager chooses all assignments."""
    source = os.environ.get("STORM_COMMIT0_FUNCTION_SCOPE_FILE")
    if not source:
        return None
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("repo"), str):
        raise ValueError("controlled function scope needs a repo name")
    if repo_name is not None and data["repo"] != repo_name:
        raise ValueError("controlled function scope repo does not match Commit0 repo")
    groups = data.get("functions_by_file")
    if not isinstance(groups, dict) or not groups:
        raise ValueError("controlled function scope needs functions_by_file")
    for path, names in groups.items():
        if (not isinstance(path, str) or not _PATH.fullmatch(path)
                or path.startswith("/") or ".." in Path(path).parts
                or not path.endswith(".py")):
            raise ValueError(f"invalid controlled function path: {path!r}")
        if (not isinstance(names, list) or not names
                or any(not isinstance(name, str) or not _NAME.fullmatch(name)
                       for name in names) or len(names) != len(set(names))):
            raise ValueError(f"invalid controlled functions for {path!r}")
    return data
