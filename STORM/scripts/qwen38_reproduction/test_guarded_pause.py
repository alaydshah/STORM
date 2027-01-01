"""Verify asynchronous pause acceptance, real drain, and stale-request fencing."""

import ast
import asyncio
from enum import Enum
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4


class ExecutionStatus(Enum):
    RUNNING = "running"
    PAUSED = "paused"


path = Path(sys.argv[1])
tree = ast.parse(path.read_text())
event_service = next(node for node in tree.body if getattr(node, "name", None) == "EventService")
methods = {"run", "request_guarded_pause", "run_in_progress"}
event_service.body = [node for node in event_service.body if getattr(node, "name", None) in methods]
event_service.decorator_list = []
namespace = dict(asyncio=asyncio, UUID=UUID, uuid4=uuid4,
                 ConversationExecutionStatus=ExecutionStatus)
exec(compile(ast.Module(body=[event_service], type_ignores=[]), str(path), "exec"), namespace)


async def check():
    service = namespace["EventService"]()
    first_exit = Event()
    second_exit = Event()
    tasks = iter((first_exit, second_exit))
    pause_release = asyncio.Event()
    phases = []
    paused_runs = []

    async def pause():
        paused_runs.append(service.run_id)
        await pause_release.wait()
        first_exit.set()

    async def status():
        return ExecutionStatus.PAUSED

    async def publish():
        pass

    service._run_lock = asyncio.Lock()
    service._run_task = None
    service._guarded_pause_task = None
    service._callback_wrapper = None
    service._conversation = SimpleNamespace(run=lambda: next(tasks).wait(5))
    service.stored = SimpleNamespace(max_iterations=8)
    service._get_execution_status = status
    service._publish_state_update = publish
    service._log_run_phase = lambda phase, run_id: phases.append((phase, run_id))
    service.pause = pause

    await service.run()
    first = service.run_id
    assert await asyncio.wait_for(service.request_guarded_pause(first), timeout=1) == "accepted"
    assert service.run_in_progress
    try:
        await service.run()
    except ValueError as error:
        assert str(error) == "conversation_already_running"
    else:
        raise AssertionError("Started a new run before the prior pause drained")
    assert await service.request_guarded_pause(first) == "accepted"
    pause_release.set()
    await asyncio.wait_for(asyncio.gather(service._run_task, service._guarded_pause_task), timeout=2)
    assert not service.run_in_progress
    assert ("execution_exited", first) in phases
    assert ("final_state_published", first) in phases

    await service.run()
    second = service.run_id
    assert second != first
    assert await service.request_guarded_pause(first) == "stale"
    assert service.run_in_progress
    assert paused_runs == [first]
    assert ("stale_pause_ignored", first) in phases
    second_exit.set()
    await asyncio.wait_for(service._run_task, timeout=2)
    assert not service.run_in_progress
    assert ("final_state_published", second) in phases


asyncio.run(check())
print("Guarded pause: acknowledgement, old-run drain, and stale pause rejection passed")
