"""Exercise the serving staging acquisition method with controlled events."""
import ast
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock


def production_acquire(path):
    tree = ast.parse(path.read_text())
    planner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ForgeBatchPlanner")
    method = next(n for n in planner.body if isinstance(n, ast.FunctionDef) and n.name == "_acquire_staging")
    namespace = {"logger": Mock()}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["_acquire_staging"]


def fake_cases(acquire):
    events = [Mock(), Mock()]
    for event in events:
        event.query.return_value = False
    planner = SimpleNamespace(_events=events, _pending=[0, 1], _available=[],
                              copy_slots=2, layers=("draft",))
    assert acquire(planner) == 0
    events[0].synchronize.assert_called_once()
    events[1].synchronize.assert_not_called()
    assert planner._pending == [1] and planner._available == [0]
    planner._available.pop()
    planner._pending.append(0)
    events[0].query.return_value = True
    assert acquire(planner) == 0
    assert planner._pending == [1]
    events[0].synchronize.assert_called_once()

    planner._available.clear()
    events[0].query.return_value = False
    planner._pending = [1, 0]
    events[1].synchronize.side_effect = RuntimeError("injected GPU failure")
    try:
        acquire(planner)
    except RuntimeError as exc:
        assert str(exc) == "injected GPU failure"
    else:
        raise AssertionError("GPU event failure was suppressed")
    assert planner._pending == [1, 0] and planner._available == []
    print("PASS: two busy slots, completed-event fast path, failed-event slot ownership")


def gpu_case(acquire):
    import torch

    assert torch.cuda.device_count() == 1

    class TrackedEvent:
        def __init__(self):
            self.event = torch.cuda.Event()
            self.waits = 0

        def query(self):
            return self.event.query()

        def synchronize(self):
            self.waits += 1
            self.event.synchronize()

    host = [torch.empty(4096, dtype=torch.int64, pin_memory=True) for _ in range(2)]
    device = torch.empty_like(host[0], device="cuda")
    a = torch.ones((4096, 4096), device="cuda", dtype=torch.float16)
    scratch = torch.empty_like(a)
    torch.mm(a, a, out=scratch)
    torch.cuda.synchronize()
    events = [TrackedEvent(), TrackedEvent()]
    planner = SimpleNamespace(_events=events, _pending=[], _available=[0, 1],
                              copy_slots=2, layers=("draft",))
    for _ in range(80):
        torch.mm(a, a, out=scratch)
    output = []
    for value in range(30):
        slot = acquire(planner)
        assert planner._available.pop() == slot
        host[slot].fill_(value)
        device.copy_(host[slot], non_blocking=True)
        events[slot].event.record()
        planner._pending.append(slot)
        output.append(device.clone())
    assert all(torch.all(result == i).item() for i, result in enumerate(output))
    waits = sum(event.waits for event in events)
    assert waits > 0, "The test did not pressure both staging slots."
    print(f"PASS: 30 ordered H2D copies through two slots, {waits} real GPU waits, data exact")


if __name__ == "__main__":
    acquire = production_acquire(Path(sys.argv[1]))
    fake_cases(acquire)
    if "--gpu" in sys.argv[2:]:
        gpu_case(acquire)
