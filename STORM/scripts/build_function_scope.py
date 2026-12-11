"""Generate and validate a fixed-assignment scope from a Commit0 checkout."""
import argparse
import ast
import json
from pathlib import Path

from core.delegation import build_file_proportional_delegation


def inventory(source: Path) -> dict[str, list[str]]:
    """Find candidate stubs in a Commit0 starter checkout."""
    source = source.resolve()
    functions = {}
    for path in sorted(source.rglob("*.py")):
        relative = path.relative_to(source).as_posix()
        parts = path.relative_to(source).parts
        if any(part.startswith(".") for part in parts):
            continue
        if (any(part.lower() in {"test", "tests", "testing"}
                or part.lower().endswith("_tests")
                for part in parts[:-1])
                or path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, SyntaxError):
            continue
        stubs = []

        def visit_definitions(nodes, parents=()):
            for node in nodes:
                if isinstance(node, ast.ClassDef):
                    visit_definitions(node.body, parents + (node.name,))
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    body = [item for item in node.body if not isinstance(item, ast.Expr)
                            or not isinstance(item.value, ast.Constant)
                            or not isinstance(item.value.value, str)]
                    if not body:
                        continue
                    first = body[0]
                    placeholder = (
                        isinstance(first, ast.Pass)
                        or (isinstance(first, ast.Expr)
                            and isinstance(first.value, ast.Constant)
                            and first.value.value is Ellipsis)
                        or (isinstance(first, ast.Raise)
                            and ((isinstance(first.exc, ast.Name)
                                  and first.exc.id == "NotImplementedError")
                                 or (isinstance(first.exc, ast.Call)
                                     and isinstance(first.exc.func, ast.Name)
                                     and first.exc.func.id == "NotImplementedError")))
                    )
                    if placeholder:
                        stubs.append(".".join(parents + (node.name,)))

        visit_definitions(tree.body)
        if stubs:
            functions[relative] = sorted(set(stubs))
    return functions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--workers", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not args.source.is_dir():
        parser.error("--source must be a Commit0 starter checkout directory")
    scope = inventory(args.source)
    try:
        build_file_proportional_delegation(scope, args.workers)
    except ValueError as error:
        parser.error(str(error))
    manifest = {"repo": args.repo, "functions_by_file": scope}
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
