"""Verify the installed manager dispatches the complete roster once, without an LLM."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace as NS
import sys

source, plans = map(Path, sys.argv[1:3])
import core.commit_gate as gate
gate.live=lambda workspace,owner: {owner:["ok","test"]}
manager = ast.parse((source / "core/manager.py").read_text())
method = next(n for n in ast.walk(manager) if isinstance(n, ast.FunctionDef) and n.name == "assign_task")
namespace = {"SubAgent": NS}
exec(compile(ast.Module(body=[method], type_ignores=[]), "test_dispatch.py", "exec"), namespace)
assign_task = namespace["assign_task"]
for paper in sys.argv[3:]:
    plan = json.loads((plans / f"{paper}.json").read_text())
    manager = NS(workspace=None, fixed_paperbench_plan=plan, task=NS(get_work_dir=lambda: "/submission"),
                 current_round=1, log=lambda _: None)
    results = [NS(engineer_id=f"engineer_{i}", round_num=1) for i in range(1, 9)]
    owners = [r.engineer_id for r in results]
    for i, current in enumerate(results[:-1], 1):
        waiting = assign_task(manager, current, results[:i], owners[i:], idle_agents=owners[:i - 1])
        assert waiting == {"assignments": [], "status": "waiting_for_round_one"}
    dispatched = assign_task(manager, results[-1], results, [], idle_agents=owners[:-1])
    assert {a.engineer_id for a in dispatched["assignments"]} == set(owners)
    assert {a.task_id for a in dispatched["assignments"]} == {
        t["task_id"] for t in plan["fixed_second_round"]
    }
    assert manager.current_round == 2
    assert assign_task(manager, results[-1], results, [], idle_agents=owners)["assignments"] == []
    print(f"{paper}: fixed round-two dispatch passes")
