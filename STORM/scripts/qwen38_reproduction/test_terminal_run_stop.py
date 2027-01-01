"""Exercise the staged OpenHands pause and real tmux terminal on Linux."""

import ast
import asyncio
from enum import Enum
from pathlib import Path
from threading import Event, Thread
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

from openhands.sdk.conversation.paperbench_run_stop import RunStop, process_info
from openhands.tools.terminal.definition import TerminalAction
from openhands.tools.terminal.terminal.terminal_session import TerminalSession
from openhands.tools.terminal.terminal.tmux_terminal import TmuxTerminal


class Status(Enum):
    RUNNING = "running"
    PAUSED = "paused"


async def verify_run_id():
    from openhands.agent_server import event_service

    path = Path(event_service.__file__)
    tree = ast.parse(path.read_text())
    event_service_node = next(x for x in tree.body if getattr(x, "name", None) == "EventService")
    request = next(x for x in event_service_node.body
                   if getattr(x, "name", None) == "request_guarded_pause")
    namespace = {"UUID": UUID, "asyncio": asyncio}
    exec(compile(ast.Module(body=[request], type_ignores=[]), str(path), "exec"), namespace)
    ctrl = RunStop()
    task = asyncio.create_task(asyncio.sleep(30))
    log = []
    server = SimpleNamespace(_run_lock=asyncio.Lock(), run_id=uuid4(),
                             _run_task=task, _guarded_pause_task=None,
                             _conversation=SimpleNamespace(paperbench_run_stop=ctrl),
                             _log_run_phase=lambda phase, run: log.append(phase),
                             pause=lambda: asyncio.sleep(0))
    stop = namespace["request_guarded_pause"]
    assert await stop(server, uuid4()) == "stale"
    assert not ctrl.requested.is_set()
    assert await stop(server, server.run_id) == "accepted"
    assert ctrl.requested.is_set()
    await server._guarded_pause_task
    old_run = server.run_id
    server.run_id = uuid4()
    server._conversation.paperbench_run_stop = RunStop()
    assert await stop(server, old_run) == "stale"
    assert not server._conversation.paperbench_run_stop.requested.is_set()
    task.cancel()


def verify_terminal(work, mode):
    import shlex

    ctrl = RunStop()
    terminal = TmuxTerminal(str(work))
    session = TerminalSession(terminal)
    session.initialize()
    ready = work / f"{mode}.pid"
    marker = work / f"{mode}.marker"
    snippet = (
        "import os,signal,sys,time; "
        "signal.signal(signal.SIGTERM,signal.SIG_IGN); signal.signal(signal.SIGINT,signal.SIG_IGN); "
        "open(sys.argv[1],'w').write(str(os.getpid())); "
        "time.sleep(4); open(sys.argv[2],'w').write('unexpected')"
    )
    command = "python3 -c " + " ".join(map(shlex.quote, (snippet, str(ready), str(marker))))
    if mode == "noisy":
        snippet = (
            "import os,signal,sys,time; "
            "signal.signal(signal.SIGTERM,signal.SIG_IGN); signal.signal(signal.SIGINT,signal.SIG_IGN); "
            "open(sys.argv[1],'w').write(str(os.getpid())); "
            "[(print('progress',flush=True),time.sleep(.05)) for _ in range(80)]; "
            "open(sys.argv[2],'w').write('unexpected')"
        )
        command = "python3 -c " + " ".join(map(shlex.quote, (snippet, str(ready), str(marker))))
    result = []
    def execute():
        try:
            result.append(session.execute(TerminalAction(command=command, timeout=20), run_stop=ctrl))
        except Exception as error:
            result.append(error)

    thread = Thread(target=execute, daemon=True)
    try:
        thread.start()
        deadline = time.monotonic() + 5
        while not ready.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.is_file(), result
        pid = int(ready.read_text())
        start = time.monotonic()
        ctrl.requested.set()
        thread.join(4)
        ctrl.cleanup()
        elapsed = time.monotonic() - start
        assert not thread.is_alive() and result and not isinstance(result[0], Exception), result
        assert "interrupted" in result[0].text.lower()
        assert ctrl.cleanup_error is None, ctrl.cleanup_error
        proc = process_info(pid)
        assert proc is None or proc.state in {"Z", "X"}, proc
        assert not marker.exists()
        assert "next-command" in session.execute(TerminalAction(command="echo next-command")).text
        missed = session.execute(TerminalAction(command="echo MUST-NOT-RUN"), run_stop=ctrl)
        assert "interrupted" in missed.text.lower()
        print(f"PASS: {mode} tmux command stopped in {elapsed:.3f}s and terminal reused", flush=True)
    finally:
        session.close()


def verify_background(work):
    import shlex

    terminal = TmuxTerminal(str(work))
    session = TerminalSession(terminal)
    ctrl = RunStop()
    session.initialize()
    marker = work / "background.pid"
    snippet = "import os,sys,time;open(sys.argv[1],'w').write(str(os.getpid()));time.sleep(30)"
    command = "python3 -c " + " ".join(map(shlex.quote, (snippet, str(marker)))) + " &"
    try:
        session.execute(TerminalAction(command=command, timeout=10), run_stop=ctrl)
        deadline = time.monotonic() + 3
        while not marker.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.is_file()
        pid = int(marker.read_text())
        assert process_info(pid) is not None
        ctrl.requested.set()
        ctrl.cleanup()
        proc = process_info(pid)
        assert ctrl.cleanup_error is None and (proc is None or proc.state in {"Z", "X"})
        print("PASS: background terminal process stopped after its tool returned", flush=True)
    finally:
        session.close()


if __name__ == "__main__":
    from tempfile import TemporaryDirectory

    asyncio.run(verify_run_id())
    print("PASS: run-scoped pause accepted, stale run ID fenced", flush=True)
    with TemporaryDirectory(prefix="storm-pause-check-") as path:
        for mode in ("silent", "noisy"):
            verify_terminal(Path(path), mode)
        verify_background(Path(path))
